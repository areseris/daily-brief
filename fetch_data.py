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
import traceback
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import yfinance as yf
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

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


def last_two_closes(symbols: list[str]) -> dict[str, dict]:
    """Close-to-close change for the most recent completed daily bar."""
    frame = yf.download(
        symbols, period="10d", interval="1d", auto_adjust=False,
        group_by="ticker", progress=False, threads=True,
    )
    out: dict[str, dict] = {}
    for sym in symbols:
        try:
            closes = frame[sym]["Close"].dropna() if len(symbols) > 1 else frame["Close"].dropna()
            if len(closes) < 2:
                out[sym] = {"error": "not enough data"}
                continue
            prev, last = float(closes.iloc[-2]), float(closes.iloc[-1])
            out[sym] = {
                "close": round(last, 4),
                "prev_close": round(prev, 4),
                "change_pct": pct(last, prev),
                "session_date": closes.index[-1].date().isoformat(),
                "prev_session_date": closes.index[-2].date().isoformat(),
            }
        except Exception as exc:  # noqa: BLE001
            out[sym] = {"error": f"{type(exc).__name__}: {exc}"}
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
    closes = last_two_closes(list(INDICES.values()))
    indices = {name: closes[sym] | {"symbol": sym} for name, sym in INDICES.items()}

    def quotes(table: dict, digits: int) -> dict:
        out = {}
        for name, sym in table.items():
            try:
                out[name] = latest_quote(sym, digits) | {"symbol": sym}
            except Exception as exc:  # noqa: BLE001
                out[name] = {"symbol": sym, "error": f"{type(exc).__name__}: {exc}"}
        return out

    return {"indices": indices, "futures": quotes(FUTURES, 2), "fx": quotes(FX, 4)}


def fetch_watchlist() -> dict:
    symbols = [yahoo_symbol(t) for t in WATCHLIST]
    closes = last_two_closes(symbols)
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
    print(f"wrote data/latest.json; failed blocks: {payload['errors'] or 'none'}")
    return 1 if len(payload["errors"]) == 5 else 0


if __name__ == "__main__":
    sys.exit(main())
