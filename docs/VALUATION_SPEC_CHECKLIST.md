# Thesis & Valuation: specification checklist

Status key: **Done** = built and covered by tests · **Partial** = built, with a stated limit · **Outstanding** = not built.
Not financial advice. Nothing here was validated against live market data from the build environment (it cannot reach SEC or Yahoo), so confirm figures on the deployed app.

## Ten items the page must show (Thesis & Valuation card)

| # | Item | Status | Where / note |
|---|------|--------|--------------|
| 1 | Current market price | Done | Headline strip; live quote with its as-of date |
| 2 | Intrinsic fair value | Done | One fair value per card: the saved intrinsic model the projection starts from. The median of methods is shown beside it when it differs by more than 2% |
| 3 | Discounted buy price | Done | Fair value × (1 − margin of safety, default 20%, adjustable) |
| 4 | 20% annualized-return entry price | Done | Separate line. Solved from the projection under two strict lenses; never used as a discount rate |
| 5 | Load the boat price | Done | Lower of the 20% entry price and the bear-case value |
| 6 | Expected annualized return at today's price | Done | 5- and 10-year, from the projection (see "Return method") |
| 7 | Buy target reachability | Done | Decline needed, max drawdown, 52-week range, volatility, how often similar falls happened, 12/24/36-month odds as a range. "Insufficient data" when history is thin |
| 8 | Future fair value projections | Done | Interactive 10-year table and chart; adjustable growth, margin, terminal multiple, required return, margin of safety |
| 9 | Reverse valuation | Done | Growth, margin, revenue, market value and EPS needed for 20%; classified against history; analyst compare only when estimates exist |
| 10 | M.C.F.F. investment verdict | Done | A failed gate gives "Thesis compromised" whatever the price |

## Return method (accuracy check you asked for)

Expected return is **not** the gap between price and fair value. It is the IRR of: price paid, dividends (capped at cash flow), per-share growth, dilution, retained cash (earns 0% by default, adjustable) and an exit value at year 5 or 10. Two exit lenses are run and the **lower decides**: (a) the market re-rates to model fair value; (b) no re-rating, today's EV / after-tax operating profit held constant. Intrinsic value, margin of safety and required return are three separate inputs: moving one never moves the others (tested for all ten tickers).

## Specification sections

| Section | Status | Detail |
|---|---|---|
| 1 Dynamic valuation engine | Done | Price, fair value, discounted value, margin of safety, 20% entry, 5/10-year returns, bear/base/bull, confidence |
| 1 Previous vs current quarter, fair value history chart | Done | "Valuation history" section: previous vs current table, chart, change classification |
| 2 Six accumulation zones | Done | Load the boat, Strong buy, Accumulation, Starter, Watchlist, Overvalued. A falling price alone cannot raise a zone; Low confidence can only reach Watchlist or Overvalued |
| 3 Reachability | Done | See item 7. Never raises intrinsic value because a target looks far away |
| 4 Future projections | Done | See item 8 |
| 5 Reverse valuation | Done | See item 9 |
| 6 Sector methods | Partial | Routed by company type: banks and card lenders (residual income), insurers, REITs, utilities, semiconductors, cyclicals, software, early-stage, and a standard enterprise DCF. Healthcare, energy and consumer names fall under cyclical or standard, with no dedicated model |
| 6 Tesla sum of the parts | Partial | Reported segments plus user-entered options (FSD, Robotaxi, Optimus), nothing pre-filled. SpaceX, xAI and TERAFAB are now refused as Tesla value. No semiconductor segment is pre-loaded, because TERAFAB economics are unconfirmed |
| 7 M.C.F.F. integration | Done | Thesis compromised overrides every zone; banner names the failed gates |
| 8 AI thesis monitoring | Partial | Built as deterministic rules, no language model: it explains a change in value from filed results versus changed assumptions, and separates "cheaper" from "better" (value trap, fear-driven fall, better-and-cheaper). No narrative written by a model |
| 9 Quarterly updates and alerts | Partial | Alerts on: entering a better zone, reaching the 20% entry price, going from attractive to overvalued/watch, a 10%+ fair value change on new filings, thesis becoming compromised. Three-day cooldown per kind; Low-confidence results are shown but not sent. No separate earnings-date alert in this change |
| 10 Historical record | Partial | Every new filing saves a snapshot with its inputs and assumptions (existing). Slider experiments are deliberately not saved |
| 11 Data accuracy | Partial | Deterministic code; missing data gives "unavailable" or "insufficient data", never a made-up number; negative earnings, dilution and splits handled in the model. Each section states its basis; per-figure source and timestamp are shown for price and filing date only |
| 12 Design and mobile | Partial | Same accent colour and cards, two-column strip on phones, scrollable tables, 44px tap targets. **Not checked in a browser**: the screenshot check is blocked here |
| Tests for the ten tickers | Partial | TSLA, NVDA, KLAC, GOOG, PLTR run on real SEC filings saved in tests/fixtures. GEV, DE, ADSK, MS, AXP run on clearly labelled **synthetic** inputs (no saved filings): they prove the method works, not those companies' values |

## Fixed while checking accuracy

- The headline fair value was the median of methods while the return started from the saved model's value (up to 26% apart on PLTR). The card now uses one fair value; the median stays as a cross-check.
- The no-re-rating lens silently dropped out when a price sat at or below net cash, which could show a 93% return. It now returns net cash only for the exit.

## Additional data or API needs

- None required to run. Multi-year analyst estimates would improve reverse valuation but need a paid provider (FMP Premium or EODHD). Not purchased, and nothing was enabled.
- To validate GEV, DE, MS, AXP, ADSK: open each on the deployed app after the next deploy and compare the card with the filings.
