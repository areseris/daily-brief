# daily-brief

Fetches the fixed numbers for the Daily Brief each morning and commits them to `data/latest.json`
(plus a dated copy, kept for 30 days). The Claude scheduled task reads that file at 06:48 Lisbon time
and only uses web search for news and for explaining market moves.

| Block | Source | Notes |
|---|---|---|
| `markets` | Yahoo Finance (yfinance) | S&P 500, Nasdaq, Dow prior-session close; futures (vs previous settle); EUR/USD |
| `watchlist` | Yahoo Finance | Close-to-close change for every ticker; `movers` = moves over 4% |
| `crypto` | CoinGecko | BTC, ETH, SOL price and 24h change |
| `weather` | Open-Meteo | Torres Vedras, today and tomorrow |
| `ipma_warnings` | IPMA open data | Active yellow/orange/red warnings, Lisboa district |

No API keys. A block that fails carries an `error` field; the rest of the file is still written.

Run by hand: Actions → "Fetch daily brief data" → Run workflow. Locally: `pip install -r requirements.txt && python fetch_data.py`.

Change the watchlist or threshold at the top of `fetch_data.py`.
