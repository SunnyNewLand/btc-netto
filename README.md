# BTC Netto

Bitcoin net of noise: live price, price without noise, average purchase price (realized price), entry zones, next-quarter outlook and an event calendar with the expected move. Available in English, Italiano, Español, Français and Deutsch.

The app is a static web page (`docs/`). A Python updater (`pipeline/update.py`) recomputes the data twice a day with GitHub Actions. The live price refreshes in the browser every minute and with the **Refresh now** button.

## How it runs

- **GitHub Pages** serves `docs/` as the public site.
- **GitHub Actions** (`.github/workflows/update.yml`) runs the updater every morning and evening, and on demand from the Actions tab ("Run workflow"). It commits the new `docs/data.js` and the cached data in `data/`.

## ETF flows (important)

Farside, the ETF flow source, often blocks automated requests. To keep flows up to date, create a free key at [firecrawl.dev](https://www.firecrawl.dev) and add it in **Settings → Secrets and variables → Actions** as `FIRECRAWL_API_KEY`. Without it the app still works, but ETF flows stay at the last saved data and the page shows a warning.

## What it calculates

- **Price without noise**: current price minus the part of the move explained by stocks and gold and by leverage on CME futures over the last 13, 26 or 52 weeks. Weights are re-estimated weekly on the previous 104 weeks. ETF flows count as real demand and stay in the price.
- **Realized price and MVRV**: the average price at which every bitcoin last moved, and the ratio of price to that number.
- **Entry zones**: levels relative to the realized price where cycle bottoms formed historically, plus confirmation from ETF flows.
- **Next-quarter outlook**: 13-week change in the US dollar and real yields, with how BTC behaved over the following 13 weeks in similar cases since 2018.
- **Calendar**: official Fed (FOMC), CPI, PCE and jobs report dates and options expiries, with BTC's average move on those days since 2022. You can add your own events (saved in your browser).

## Updating the calendar

Future dates live in `pipeline/calendar_upcoming.json`. When the Fed or BLS publish new dates, add them in the same format. Valid types: `FOMC`, `CPI`, `NFP`, `PCE` (`ref` = month the data refers to). Options expiries are computed automatically.

## Adding a language

Translations are in `docs/i18n.js`: copy the `en` block, translate the values and add the option to the language menu in `docs/index.html`.

## Run locally

```
pip install -r pipeline/requirements.txt
python pipeline/update.py
```

Then open `docs/index.html` in a browser.

## Sources

FRED (BTC Coinbase, S&P 500, dollar, real yields), Yahoo Finance (gold), CFTC (CME Bitcoin futures), Farside Investors (ETF flows), BGeometrics (realized price), Hyperliquid (funding), Alternative.me (Fear & Greed), DefiLlama (stablecoins), Coinbase and CoinGecko (live price), Federal Reserve and BLS (calendar).

Not financial advice. Past data does not guarantee future results.
