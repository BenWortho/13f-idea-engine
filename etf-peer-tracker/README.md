# Global Equity ETF Peer Tracker

A daily league table of every actively managed **global equity** fund quoted on
the ASX or Cboe Australia, plus **impact / ethical / sustainable** funds, ranked on
total return after fees against the ASX 200, the S&P 500 (in AUD) and MSCI World
ex-Australia. Periods: 1D, 1W, 1M, 3M, 6M, YTD, 1Y, 3Y, 5Y, 10Y and since
inception, plus 1Y volatility and 3Y max drawdown. Click any column to rank best
to worst.

Costs nothing to run: Yahoo Finance public prices, GitHub Actions, GitHub Pages.

```
universe.json        the funds + benchmarks (edit this to add/remove a fund)
scripts/build.py     Yahoo closes + distributions -> total-return index -> metrics -> index.html
scripts/template.html the page (data is inlined at build time; no server, no network)
scripts/discover.py  scans Cboe's monthly funds report for funds not yet in universe.json
data/status.json     per-fund fetch result: ok / no_data / name_mismatch, data-gap flags
data/discovery.json  candidate new funds to review
```

**Adding a fund:** add a line to `universe.json` with its ASX/Cboe code, name,
manager, groups (`active_global` and/or `impact`) and `kw`: a lowercase word that
must appear in Yahoo's name for the code, so a mistyped or recycled code is
rejected instead of silently charted.

**Method:** total return = daily close plus cash distributions reinvested on the
ex-date. Exchange closes, not NAVs. Not investment advice.
