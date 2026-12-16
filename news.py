"""Headline gathering for the Daily Brief: RSS/Atom feeds, Google News queries,
GitHub release feeds, Yahoo ticker news and the watchlist earnings calendar.

Everything returns plain dicts. Failures are recorded per feed and never raise,
so one dead feed can't break the file.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import yfinance as yf

ATOM = "{http://www.w3.org/2005/Atom}"
DC = "{http://purl.org/dc/elements/1.1/}"
TAG_RE = re.compile(r"<[^>]+>")


def gnews(query: str, lang: str = "en") -> str:
    q = quote_plus(f"{query} when:2d")
    if lang == "pt":
        return f"https://news.google.com/rss/search?q={q}&hl=pt-PT&gl=PT&ceid=PT:pt-150"
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


SECTIONS = {
    "pt_news": {
        "feeds": [
            ("Observador", "https://observador.pt/feed/"),
            ("Público", "https://feeds.feedburner.com/PublicoRSS"),
            ("RTP Notícias", "https://www.rtp.pt/noticias/rss"),
            ("Portugal Resident", "https://www.portugalresident.com/feed/"),
        ],
    },
    "housing": {
        "feeds": [
            ("Google News", gnews("renda OR arrendamento OR habitação OR rendas", "pt")),
            ("Google News (EN)", gnews("Portugal rental market OR housing prices OR rent law")),
        ],
    },
    "immigration_tax": {
        "feeds": [
            ("Google News", gnews("AIMA OR imigração OR \"autorização de residência\" OR IRS OR IFICI", "pt")),
            ("Google News (EN)", gnews("Portugal immigration OR residence permit OR expat tax OR IRS")),
        ],
    },
    "ai": {
        "feeds": [
            ("Hugging Face", "https://huggingface.co/blog/feed.xml"),
            ("The Verge AI", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"),
            ("MIT Tech Review", "https://www.technologyreview.com/topic/artificial-intelligence/feed"),
            ("Ars Technica AI", "https://arstechnica.com/ai/feed/"),
        ],
    },
    "labs": {
        "feeds": [
            ("OpenAI", "https://openai.com/news/rss.xml"),
            ("Google News: Anthropic", gnews("Anthropic OR \"Claude Code\" OR \"Claude Opus\" OR \"Claude Sonnet\"")),
            ("Google News: OpenAI", gnews("OpenAI GPT OR ChatGPT")),
            ("Ollama releases", "https://github.com/ollama/ollama/releases.atom"),
            ("Claude Code releases", "https://github.com/anthropics/claude-code/releases.atom"),
        ],
    },
    "software": {
        "feeds": [
            ("Flutter", "https://github.com/flutter/flutter/releases.atom"),
            ("Dart", "https://github.com/dart-lang/sdk/releases.atom"),
            ("VS Code", "https://github.com/microsoft/vscode/releases.atom"),
            ("Node.js", "https://github.com/nodejs/node/releases.atom"),
            ("Python", "https://github.com/python/cpython/tags.atom"),
            ("Git", "https://github.com/git/git/tags.atom"),
            ("Chrome", "https://chromereleases.googleblog.com/feeds/posts/default?alt=rss"),
            ("Kotlin", "https://github.com/JetBrains/kotlin/releases.atom"),
        ],
    },
}


def _clean(text: str | None, limit: int = 220) -> str:
    text = html.unescape(TAG_RE.sub(" ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_feed(content: bytes) -> list[dict]:
    root = ET.fromstring(content)
    items = []
    for it in root.iter("item"):
        items.append({
            "title": _clean(it.findtext("title"), 200),
            "link": (it.findtext("link") or "").strip(),
            "published": _parse_date(it.findtext("pubDate") or it.findtext(f"{DC}date")),
            "summary": _clean(it.findtext("description")),
            "source_tag": _clean(it.findtext("source"), 60),
        })
    for it in root.iter(f"{ATOM}entry"):
        link = ""
        for ln in it.findall(f"{ATOM}link"):
            if ln.get("rel", "alternate") == "alternate":
                link = ln.get("href", "")
                break
        items.append({
            "title": _clean(it.findtext(f"{ATOM}title"), 200),
            "link": link,
            "published": _parse_date(it.findtext(f"{ATOM}published") or it.findtext(f"{ATOM}updated")),
            "summary": _clean(it.findtext(f"{ATOM}summary") or it.findtext(f"{ATOM}content")),
            "source_tag": "",
        })
    return items


def fetch_feed(http, name: str, url: str) -> tuple[list[dict], str | None]:
    try:
        resp = http.get(url, timeout=20)
        resp.raise_for_status()
        items = parse_feed(resp.content)
    except Exception as exc:  # noqa: BLE001
        return [], f"{name}: {type(exc).__name__}: {exc}"
    for item in items:
        # Google News appends " - Publisher" to every title.
        source = name
        if name.startswith("Google News") and " - " in item["title"]:
            item["title"], _, pub = item["title"].rpartition(" - ")
            source = pub
        item["source"] = source
    return items, None


PRERELEASE_RE = re.compile(r"(?i)\b(dev|nightly|alpha|beta|canary|rc\d*|preview|build-|data_home|roll |incrementing)\b|build-")


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()[:70]


def collect_section(http, key: str, since: datetime, limit: int = 6, per_feed: int = 3) -> dict:
    feeds = SECTIONS[key]["feeds"]
    failed: list[str] = []
    picked: list[dict] = []
    seen: set[str] = set()
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda f: fetch_feed(http, *f), feeds))
    for items, err in results:
        if err:
            failed.append(err)
        fresh = [i for i in items if i["published"] and i["published"] >= since and i["title"]]
        if key == "software":
            fresh = [i for i in fresh if not PRERELEASE_RE.search(i["title"])]
        fresh.sort(key=lambda i: i["published"], reverse=True)
        taken = 0
        for item in fresh:
            sig = _norm(item["title"])
            if sig in seen:
                continue
            seen.add(sig)
            picked.append(item)
            taken += 1
            if taken >= per_feed:
                break
    picked.sort(key=lambda i: i["published"], reverse=True)
    out = []
    for i in picked[:limit]:
        out.append({
            "title": i["title"],
            "source": i["source"],
            "link": i["link"],
            "published": i["published"].isoformat(timespec="minutes"),
            "summary": i["summary"] if not i["source"].startswith("Google") else "",
        })
    return {"items": out, "failed_feeds": failed}


def _yahoo_news(symbol: str, limit: int) -> list[dict]:
    out = []
    for n in (yf.Ticker(symbol).news or [])[:limit]:
        c = n.get("content") or n
        link = ((c.get("canonicalUrl") or {}).get("url")) or c.get("link") or ""
        title = c.get("title") or ""
        if not (title and link):
            continue
        pub = c.get("pubDate") or c.get("providerPublishTime")
        if isinstance(pub, (int, float)):
            published = datetime.fromtimestamp(pub, timezone.utc)
        else:
            published = _parse_date(pub)
        out.append({
            "title": _clean(title, 160),
            "source": ((c.get("provider") or {}).get("displayName")) or c.get("publisher") or "Yahoo Finance",
            "link": link,
            "published": published.isoformat(timespec="minutes") if published else "",
        })
    return out


def mover_news(http, ticker: str, symbol: str, since: datetime, crypto_name: str | None = None) -> list[dict]:
    """Up to 3 recent headlines explaining a big move."""
    items: list[dict] = []
    if not crypto_name:
        try:
            items = _yahoo_news(symbol, 6)
        except Exception:  # noqa: BLE001
            items = []
        items = [i for i in items if not i["published"] or datetime.fromisoformat(i["published"]) >= since]
    if len(items) < 2:
        query = f"{crypto_name} price" if crypto_name else f"{ticker} stock"
        got, _ = fetch_feed(http, "Google News", gnews(query))
        got = [g for g in got if g["published"] and g["published"] >= since]
        got.sort(key=lambda g: g["published"], reverse=True)
        for g in got[: 3 - len(items)]:
            items.append({
                "title": g["title"], "source": g["source"], "link": g["link"],
                "published": g["published"].isoformat(timespec="minutes"),
            })
    return items[:3]


def upcoming_earnings(tickers: list[str], symbol_fn, days: int = 7) -> list[dict]:
    today = date.today()
    end = today + timedelta(days=days)

    def one(ticker: str) -> dict | None:
        try:
            cal = yf.Ticker(symbol_fn(ticker)).calendar or {}
            dates = cal.get("Earnings Date") or []
            for d in dates:
                d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
                if today <= d <= end:
                    return {"ticker": ticker, "date": d.isoformat()}
        except Exception:  # noqa: BLE001
            return None
        return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = [r for r in pool.map(one, tickers) if r]
    return sorted(rows, key=lambda r: (r["date"], r["ticker"]))


def upcoming_dividends(tickers: list[str], symbol_fn, days: int = 14) -> list[dict]:
    """Watchlist dividends whose ex-date or pay date falls in the next `days` days.

    yfinance's calendar gives the next ex-date and pay date but no amount, so the
    amount is the last paid per-share dividend: right for steady payers, a guess
    for special or variable ones (flagged by `amount_is_last`).
    """
    today = date.today()
    end = today + timedelta(days=days)

    def as_date(v) -> date | None:
        if not v:
            return None
        return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])

    def one(ticker: str) -> dict | None:
        try:
            t = yf.Ticker(symbol_fn(ticker))
            cal = t.calendar or {}
            ex, pay = as_date(cal.get("Ex-Dividend Date")), as_date(cal.get("Dividend Date"))
            if not any(d and today <= d <= end for d in (ex, pay)):
                return None
            divs = t.dividends
            amount = round(float(divs.iloc[-1]), 4) if len(divs) else None
            return {
                "ticker": ticker,
                "ex_date": ex.isoformat() if ex else None,
                "pay_date": pay.isoformat() if pay else None,
                "amount": amount,
                "amount_is_last": True,
            }
        except Exception:  # noqa: BLE001
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = [r for r in pool.map(one, tickers) if r]
    return sorted(rows, key=lambda r: (min(d for d in (r["ex_date"], r["pay_date"]) if d), r["ticker"]))
