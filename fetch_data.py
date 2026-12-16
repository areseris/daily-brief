"""Collects the fixed numbers for Rui's Daily Brief and writes data/latest.json.

Sources (all free, no API keys):
- Yahoo Finance via yfinance: index closes, futures, EUR/USD, watchlist stocks/ETFs
- CoinGecko: BTC, ETH, SOL price and 24h change
- Open-Meteo: Torres Vedras forecast (exact coordinates)
- IPMA open data: weather warnings for Lisboa district (area LSB)

Each source is independent: if one fails, its block carries an "error" and the
rest of the file is still written.
"""

from __future__ import annotations

import json
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import yfinance as yf
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from news import collect_section, mover_news, upcoming_dividends, upcoming_earnings
from render import CSS, markets_html, movers_html, weather_html

LISBON = ZoneInfo("Europe/Lisbon")
OUT_DIR = Path(__file__).parent / "data"
TIMEOUT = 20
UA = {"User-Agent": "daily-brief-fetcher/1.0"}

HTTP = requests.Session()
HTTP.headers.update(UA)
HTTP.mount("https://", HTTPAdapter(max_retries=Retry(
    total=4, connect=4, read=4, backoff_factor=3,
    status_forcelist=(429, 500, 502, 503, 504), allowed_methods=("GET",),
)))

MOVE_THRESHOLD = 4.0

INDICES = {
    "S&P 500": "^GSPC",
    "Nasdaq Composite": "^IXIC",
    "Dow Jones": "^DJI",
}
FUTURES = {
    "S&P 500 futures": "ES=F",
    "Nasdaq 100 futures": "NQ=F",
    "Dow futures": "YM=F",
}
FX = {"EUR/USD": "EURUSD=X"}

WATCHLIST = """
AAPL ABBV AFL AMZN ANET APO ARQQ ASML AVGO AXP BE BKR BMNR BRK.B BROS BX CAT
CAVA CCJ CEG COP COST CRWD DDOG DHI DOCN ETHA ETN FANG FAST FICO FTNT GEMI GEV
GOOGL GS HOOD HUBB IBIT KLAC LIN LLY LRN MCK MDB MELI META MS MSFT MU NET NFLX
NVDA NVR ORLY PANW PGR QBTS RDDT RGTI RKLB SCCO SHOP STLD SYM TTE UBER UNH UNM
VDE VGT VRT XOM ZS CNQ CTAS E EQNR MPC NRG ORCL PWR QTUM SHEL SPCX TDG
""".split()

CRYPTO = {"BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana"}
CRYPTO_NAMES = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana"}

TORRES_VEDRAS = (39.0911, -9.2586)
IPMA_AREA = "LSB"

WMO_CODES = {
    0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Freezing fog", 51: "Light drizzle", 53: "Drizzle",
    55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain",
    67: "Freezing rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow",
    77: "Snow grains", 80: "Light showers", 81: "Showers", 82: "Heavy showers",
    85: "Snow showers", 86: "Snow showers", 95: "Thunderstorms",
    96: "Thunderstorms with hail", 99: "Thunderstorms with hail",
}


def yahoo_symbol(ticker: str) -> str:
    return ticker.replace(".", "-")


def pct(new: float, old: float) -> float:
    return round((new - old) / old * 100, 2)


NEW_YORK = ZoneInfo("America/New_York")


def completed_closes(closes):
    """Drop today's daily bar while the US session is still open (or just closed),
    so a late-running job never reports a half-finished day as a close."""
    now = datetime.now(NEW_YORK)
    if len(closes) and closes.index[-1].date() == now.date() and now.hour * 60 + now.minute < 16 * 60 + 15:
        return closes.iloc[:-1]
    return closes


def expected_session(now: datetime | None = None) -> str:
    """Most recent US weekday session whose close (plus 15 min) has passed, in New York.
    Ignores exchange holidays, so on a holiday it expects one session too many."""
    now = (now or datetime.now(timezone.utc)).astimezone(NEW_YORK)
    day = now.date()
    if now.hour * 60 + now.minute < 16 * 60 + 15:
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day.isoformat()


def _close_row(closes) -> dict:
    closes = completed_closes(closes.dropna())
    if len(closes) < 2:
        return {"error": "not enough data"}
    prev, last = float(closes.iloc[-2]), float(closes.iloc[-1])
    return {
        "close": round(last, 4),
        "prev_close": round(prev, 4),
        "change_pct": pct(last, prev),
        "session_date": closes.index[-1].date().isoformat(),
        "prev_session_date": closes.index[-2].date().isoformat(),
    }


def _single_history(sym: str) -> dict:
    try:
        return _close_row(yf.Ticker(sym).history(period="10d", interval="1d", auto_adjust=False)["Close"])
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def last_two_closes(symbols: list[str], want: str | None = None, retries: int = 2) -> dict[str, dict]:
    """Close-to-close change for the most recent completed daily bar.

    Yahoo's bulk download sometimes leaves the newest bar off some or all symbols
    (on 16 Dec 2026 every index came back a session behind). Symbols that fail or
    end before `want` are fetched again one at a time, keeping the newer answer."""
    want = want or expected_session()
    frame = yf.download(
        symbols, period="10d", interval="1d", auto_adjust=False,
        group_by="ticker", progress=False, threads=False,
    )
    out: dict[str, dict] = {}
    for sym in symbols:
        try:
            out[sym] = _close_row(frame[sym]["Close"] if len(symbols) > 1 else frame["Close"])
        except Exception as exc:  # noqa: BLE001
            out[sym] = {"error": f"{type(exc).__name__}: {exc}"}

    def behind(row: dict) -> bool:
        return "error" in row or row["session_date"] < want

    for attempt in range(retries):
        lagging = [s for s in symbols if behind(out[s])]
        if not lagging:
            break
        time.sleep(2 * (attempt + 1))
        for sym in lagging:
            row = _single_history(sym)
            if "error" not in row and ("error" in out[sym] or row["session_date"] > out[sym]["session_date"]):
                out[sym] = row
    return out


def latest_quote(symbol: str, digits: int = 2) -> dict:
    """Latest price vs the previous daily close, for instruments that trade
    around the clock (futures, FX). The last daily bar is the session in progress."""
    closes = yf.Ticker(symbol).history(period="10d", interval="1d", auto_adjust=False)["Close"].dropna()
    if len(closes) < 2:
        raise ValueError("not enough data")
    last, prev = float(closes.iloc[-1]), float(closes.iloc[-2])
    return {
        "last": round(last, digits),
        "prev_close": round(prev, digits),
        "change_pct": pct(last, prev),
        "prev_close_date": closes.index[-2].date().isoformat(),
    }


def fetch_markets() -> dict:
    want = expected_session()
    closes = last_two_closes(list(INDICES.values()), want)
    indices = {name: closes[sym] | {"symbol": sym} for name, sym in INDICES.items()}
    sessions = [d["session_date"] for d in indices.values() if "error" not in d]

    def quotes(table: dict, digits: int) -> dict:
        out = {}
        for name, sym in table.items():
            try:
                out[name] = latest_quote(sym, digits) | {"symbol": sym}
            except Exception as exc:  # noqa: BLE001
                out[name] = {"symbol": sym, "error": f"{type(exc).__name__}: {exc}"}
        return out

    return {
        "indices": indices, "futures": quotes(FUTURES, 2), "fx": quotes(FX, 4),
        "expected_session": want,
        "stale": not sessions or max(sessions) < want,
    }


def fetch_watchlist() -> dict:
    symbols = [yahoo_symbol(t) for t in WATCHLIST]
    want = expected_session()
    closes = last_two_closes(symbols, want)
    rows, failed = [], []
    for ticker, sym in zip(WATCHLIST, symbols):
        row = closes.get(sym, {"error": "missing"})
        if "error" in row:
            failed.append({"ticker": ticker, "error": row["error"]})
        else:
            rows.append({"ticker": ticker, **row})
    latest = max((r["session_date"] for r in rows), default=None)
    stale = [r["ticker"] for r in rows if r["session_date"] != latest]
    movers = sorted(
        (r for r in rows if r["session_date"] == latest and abs(r["change_pct"]) > MOVE_THRESHOLD),
        key=lambda r: abs(r["change_pct"]), reverse=True,
    )
    return {
        "threshold_pct": MOVE_THRESHOLD,
        "session_date": latest,
        "expected_session": want,
        "session_stale": latest is None or latest < want,
        "stale": stale,
        "movers": movers,
        "all": rows,
        "failed": failed,
    }


def fetch_crypto() -> dict:
    resp = HTTP.get(
        "https://api.coingecko.com/api/v3/simple/price",
        params={
            "ids": ",".join(CRYPTO.values()),
            "vs_currencies": "usd",
            "include_24hr_change": "true",
            "include_last_updated_at": "true",
        },
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    rows = []
    for ticker, cg_id in CRYPTO.items():
        d = data[cg_id]
        rows.append({
            "ticker": ticker,
            "price_usd": round(d["usd"], 2),
            "change_24h_pct": round(d["usd_24h_change"], 2),
            "as_of_utc": datetime.fromtimestamp(d["last_updated_at"], timezone.utc).isoformat(),
        })
    return {
        "threshold_pct": MOVE_THRESHOLD,
        "movers": [r for r in rows if abs(r["change_24h_pct"]) > MOVE_THRESHOLD],
        "all": rows,
        "source": "CoinGecko",
    }


def fetch_weather() -> dict:
    lat, lon = TORRES_VEDRAS
    resp = HTTP.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat, "longitude": lon, "timezone": "Europe/Lisbon",
            "forecast_days": 2, "wind_speed_unit": "kmh",
            "daily": ",".join([
                "weather_code", "temperature_2m_max", "temperature_2m_min",
                "precipitation_probability_max", "precipitation_sum",
                "wind_speed_10m_max", "wind_gusts_10m_max",
                "wind_direction_10m_dominant", "sunrise", "sunset",
            ]),
        },
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    d = resp.json()["daily"]
    days = []
    for i, day in enumerate(d["time"]):
        code = d["weather_code"][i]
        days.append({
            "date": day,
            "summary": WMO_CODES.get(code, f"WMO code {code}"),
            "temp_max_c": d["temperature_2m_max"][i],
            "temp_min_c": d["temperature_2m_min"][i],
            "rain_chance_pct": d["precipitation_probability_max"][i],
            "rain_mm": d["precipitation_sum"][i],
            "wind_max_kmh": d["wind_speed_10m_max"][i],
            "gusts_max_kmh": d["wind_gusts_10m_max"][i],
            "wind_from_deg": d["wind_direction_10m_dominant"][i],
            "sunrise": d["sunrise"][i][-5:],
            "sunset": d["sunset"][i][-5:],
        })
    return {"place": "Torres Vedras", "source": "Open-Meteo", "today": days[0], "tomorrow": days[1]}


def fetch_ipma_warnings() -> dict:
    resp = HTTP.get(
        "https://api.ipma.pt/open-data/forecast/warnings/warnings_www.json",
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    now = datetime.now(timezone.utc)
    active = []
    for w in resp.json():
        if w.get("idAreaAviso") != IPMA_AREA:
            continue
        level = (w.get("awarenessLevelID") or "").lower()
        if level in ("", "green"):
            continue
        try:
            end = datetime.fromisoformat(w["endTime"]).replace(tzinfo=LISBON)
            if end < now:
                continue
        except (KeyError, ValueError):
            pass
        active.append({
            "level": level,
            "type": w.get("awarenessTypeName"),
            "start": w.get("startTime"),
            "end": w.get("endTime"),
            "text": (w.get("text") or "").strip(),
        })
    return {
        "area": "Lisboa district",
        "source": "IPMA",
        "url": "https://www.ipma.pt/pt/otempo/prev-sam/",
        "active": active,
    }


def run(block: str, fn) -> dict:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return {"error": f"{type(exc).__name__}: {exc}"}


def build_brief(payload: dict, now_utc: datetime) -> dict:
    """Compact file the Daily Brief reads: prebuilt HTML blocks, today's headlines,
    and which sections to include on this weekday."""
    now_lisbon = now_utc.astimezone(LISBON)
    weekday = now_lisbon.weekday()  # Mon=0
    monday = weekday == 0
    since = now_utc - timedelta(hours=84 if monday else 36)
    since_releases = now_utc - timedelta(hours=96 if monday else 48)
    sections_today = {
        "pt_news": True,
        "housing": weekday in (0, 3),
        "immigration_tax": weekday in (0, 3),
        "ai": True,
        "labs": True,
        "software": weekday < 5,
    }
    news = {}
    for key, on in sections_today.items():
        if not on:
            news[key] = {"skipped": True}
            continue
        news[key] = run(key, lambda k=key: collect_section(
            HTTP, k, since_releases if k == "software" else since))

    wl, crypto = payload["watchlist"], payload["crypto"]
    stock_movers = [] if "error" in wl else wl["movers"]
    crypto_movers = [] if "error" in crypto else crypto["movers"]
    mover_headlines: dict[str, list] = {}
    for r in stock_movers:
        mover_headlines[r["ticker"]] = mover_news(HTTP, r["ticker"], yahoo_symbol(r["ticker"]), since)
    for r in crypto_movers:
        mover_headlines[r["ticker"]] = mover_news(HTTP, r["ticker"], "", since, crypto_name=CRYPTO_NAMES[r["ticker"]])

    earnings = run("earnings", lambda: {"next_7_days": upcoming_earnings(WATCHLIST, yahoo_symbol)})
    dividends = run("dividends", lambda: {"next_14_days": upcoming_dividends(WATCHLIST, yahoo_symbol)})

    failed = [k for k in ("markets", "watchlist", "crypto", "weather", "ipma_warnings") if "error" in payload[k]]
    # A block that came back a session behind is as good as failed for the brief:
    # listing it sends the brief to its web-search fallback instead of printing old closes.
    if "markets" not in failed and payload["markets"].get("stale"):
        failed.append("markets")
    if "watchlist" not in failed and payload["watchlist"].get("session_stale"):
        failed.append("watchlist")
    return {
        "brief_date": payload["brief_date"],
        "weekday": now_lisbon.strftime("%A"),
        "generated_at_lisbon": payload["generated_at_lisbon"],
        "blocks_failed": failed,
        "sections_today": sections_today,
        "css": CSS,
        "html": {
            "markets": "" if "markets" in failed else markets_html(payload["markets"]),
            "weather": "" if "weather" in failed else weather_html(payload["weather"], payload["ipma_warnings"] if "ipma_warnings" not in failed else {"error": "x"}),
            "movers": movers_html([] if "watchlist" in failed else stock_movers, crypto_movers, mover_headlines),
        },
        "watchlist": {
            "session_date": None if "watchlist" in failed else wl["session_date"],
            "threshold_pct": MOVE_THRESHOLD,
            "no_movers": not stock_movers and not crypto_movers and not {"watchlist", "crypto"} & set(failed),
            "mover_headlines": mover_headlines,
        },
        "earnings_next_7_days": earnings.get("next_7_days", []),
        "dividends_next_14_days": dividends.get("next_14_days", []),
        "news": news,
    }


def main() -> int:
    now_utc = datetime.now(timezone.utc)
    payload = {
        "generated_at_utc": now_utc.isoformat(timespec="seconds"),
        "generated_at_lisbon": now_utc.astimezone(LISBON).isoformat(timespec="seconds"),
        "brief_date": now_utc.astimezone(LISBON).date().isoformat(),
        "markets": run("markets", fetch_markets),
        "watchlist": run("watchlist", fetch_watchlist),
        "crypto": run("crypto", fetch_crypto),
        "weather": run("weather", fetch_weather),
        "ipma_warnings": run("ipma_warnings", fetch_ipma_warnings),
    }
    payload["errors"] = [k for k, v in payload.items() if isinstance(v, dict) and "error" in v]

    OUT_DIR.mkdir(exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    (OUT_DIR / "latest.json").write_text(text, encoding="utf-8")
    (OUT_DIR / f"{payload['brief_date']}.json").write_text(text, encoding="utf-8")
    try:
        brief = build_brief(payload, now_utc)
        (OUT_DIR / "brief.json").write_text(json.dumps(brief, indent=1, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        print("brief.json failed; latest.json still written")
    print(f"wrote data/latest.json; failed blocks: {payload['errors'] or 'none'}")
    return 1 if len(payload["errors"]) == 5 else 0


if __name__ == "__main__":
    sys.exit(main())
