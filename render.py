"""Pre-rendered HTML fragments for the fixed blocks of the brief.

Fragments use only these classes: up, down, muted, tbl, mv. The brief adds the
matching CSS from brief.json["css"] once and pastes fragments in verbatim.
"""

from __future__ import annotations

from html import escape

CSS = (
    ".up{color:#137333}.down{color:#C5221F}.muted{opacity:.7}"
    ".tbl{width:100%;border-collapse:collapse}.tbl td,.tbl th{padding:4px 8px;text-align:left}"
    ".tbl td.n,.tbl th.n{text-align:right;font-variant-numeric:tabular-nums}"
    ".mv{margin:6px 0}"
    "@media (prefers-color-scheme:dark){.up{color:#81C995}.down{color:#F28B82}}"
)

COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def _chg(value: float) -> str:
    cls = "up" if value > 0 else "down" if value < 0 else "muted"
    return f'<span class="{cls}">{value:+.2f}%</span>'


def _num(value: float, digits: int = 2) -> str:
    return f"{value:,.{digits}f}"


def markets_html(markets: dict) -> str:
    if "error" in markets:
        return ""
    rows = []
    session = ""
    for name, d in markets["indices"].items():
        if "error" in d:
            rows.append(f'<tr><td>{escape(name)}</td><td class="n muted" colspan="2">unavailable</td></tr>')
            continue
        session = d["session_date"]
        rows.append(f'<tr><td>{escape(name)}</td><td class="n">{_num(d["close"])}</td><td class="n">{_chg(d["change_pct"])}</td></tr>')
    for name, d in markets["futures"].items():
        if "error" in d:
            continue
        rows.append(f'<tr><td>{escape(name)}</td><td class="n">{_num(d["last"])}</td><td class="n">{_chg(d["change_pct"])}</td></tr>')
    for name, d in markets["fx"].items():
        if "error" in d:
            continue
        rows.append(f'<tr><td>{escape(name)}</td><td class="n">{_num(d["last"], 4)}</td><td class="n">{_chg(d["change_pct"])}</td></tr>')
    note = f'<div class="muted">Index closes are for the {escape(session)} session; futures and FX vs previous close.</div>' if session else ""
    return f'<table class="tbl">{"".join(rows)}</table>{note}'


def weather_html(weather: dict, ipma: dict) -> str:
    parts = []
    if "error" not in weather:
        for label, d in (("Today", weather["today"]), ("Tomorrow", weather["tomorrow"])):
            wind = f'{d["wind_max_kmh"]:.0f} km/h {COMPASS[round(d["wind_from_deg"] / 45) % 8]} (gusts {d["gusts_max_kmh"]:.0f})'
            parts.append(
                f'<div class="mv"><b>{label}</b>: {escape(d["summary"])}, '
                f'{d["temp_min_c"]:.0f}–{d["temp_max_c"]:.0f}°C, rain {d["rain_chance_pct"]}%'
                f'{f" ({d["rain_mm"]} mm)" if d["rain_mm"] else ""}, wind {wind}. '
                f'Sun {d["sunrise"]}–{d["sunset"]}.</div>'
            )
    if "error" not in ipma:
        if ipma["active"]:
            for w in ipma["active"]:
                parts.append(
                    f'<div class="mv"><b>IPMA {escape(str(w["level"]).title())}: {escape(str(w["type"]))}</b> '
                    f'({escape(str(w["start"]))} to {escape(str(w["end"]))}) {escape(w["text"])}</div>'
                )
        else:
            parts.append('<div class="mv muted">No active IPMA warnings for Lisboa district.</div>')
    return "".join(parts)


def movers_html(stock_movers: list[dict], crypto_movers: list[dict], news: dict[str, list[dict]]) -> str:
    """One <div class="mv"> per mover. The brief replaces <!--CAUSE:TICKER--> with a one-line cause."""
    out = []
    for r in stock_movers:
        out.append(_mover_line(r["ticker"], r["change_pct"], f'${_num(r["close"])}', news.get(r["ticker"], [])))
    for r in crypto_movers:
        out.append(_mover_line(r["ticker"], r["change_24h_pct"], f'${_num(r["price_usd"])}', news.get(r["ticker"], [])))
    return "".join(out)


def _mover_line(ticker: str, change: float, price: str, items: list[dict]) -> str:
    link = ""
    if items:
        first = items[0]
        link = f' <a href="{escape(first["link"], quote=True)}">{escape(first["source"])}</a>'
    return (
        f'<div class="mv"><b>{escape(ticker)}</b> {_chg(change)} {price} — '
        f'<!--CAUSE:{escape(ticker)}-->{link}</div>'
    )
