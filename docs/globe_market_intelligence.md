# Globe market intelligence

Command → Globe → **Market** opens the 11 U.S. sector benchmarks, the searchable ETF directory, Live tape and Market Replay. The directory starts with selected benchmark, industry, international, bond and commodity funds. Use **Find more ETFs** for an expanded ETF/ETP search when Finnhub is configured. Add a fund to the existing orbit from its holdings view and choose **Pinned in orbit** to filter the directory.

Tap a sector or ETF, or choose a fund or personal watchlist in the picker. Zooming in without a selection opens the fund closest to the center of the globe. Zoom back out to restore the market overview. **Live tape** retains the original market pins and saved orbit. **My Portfolio** continues to show held positions.

Holdings are ordered by reported fund weight and watchlists retain their saved order. Each page shows up to 40 stocks on the globe and in the list below it. Member coverage includes the full dated snapshot. Missing price moves stay unknown. The globe groups symbols by sector, so a pin's position represents its sector rather than its headquarters.

Live quotes use the shared market quote service and display the provider and available quote time. Sector differences against SPY use quotes from the same session flag and within 15 minutes of each other. Replay uses observed Yahoo Finance daily closes from the previous year, through the prior completed date. Sector and SPY returns share the same baseline and frame dates. The calculations exclude dividends. Replay supports 5 sessions, one month, year to date, SPY's highest closing level in available one-year history, and an exact starting date. A non-session starting date uses the next observed SPY session. Recent verified watchlist earnings are available as date shortcuts when that report date has a completed frame. Missing sector bars stay unavailable. Replay does not reconstruct intraday quotes, individual-stock breadth, or historical portfolio holdings.

## ETF overlap

The comparison uses the current read-only Wealth position snapshot. For each common stock, direct value comes from current positions, and indirect value sums each covered ETF position times its published stock weight. The ETF-to-ETF figure sums the smaller weight of each shared security. Partial coverage means the overlap is based on the known holdings. Weights may differ between issuer dates and are not normalized to 100%. No fund-of-fund recursion is assumed.

State Street supplies daily equity holdings for the 11 sector SPDRs, SPY, DIA, XBI and KRE. The reader checks the issuer workbook name, ticker, column headers and date. HACK uses Amplify's dated public top 10. SOXX and IGV use iShares' dated U.S.-listed equity rows. Coverage in other ETFs depends on the existing `TRADESTAAR_ETF_ISSUER_FEEDS_JSON` or `TRADESTAAR_ETF_HOLDINGS_JSON` configuration. Operator-configured snapshots take precedence. The existing holdings validator limits snapshot age to 35 days.

## Analyst actions

Enable `FMP_API_KEY` on the web service with access to the FMP company grades and price-target news endpoints. The background leader checks a rotating batch of personal watchlist tickers every 30 minutes. The default is 2 tickers per pass, with `TRADESTAAR_ANALYST_BATCH_SIZE` configurable between 1 and 20. Check the plan quota before increasing it. Delivery can lag on long lists, especially if the entire list takes more than the 36-hour alert window to scan.

Watchlists shows provider status and prior alerts. Recognized rating upgrades and downgrades use the firm's action and grades. Target revisions require a previous target or explicit raise/cut wording from the attributed news item. The previous target is shown only when supplied or recoverable from matching headline amounts. Identical actions are deduplicated per user. Browser push follows the user's existing push switch and quiet hours. Alerts during quiet hours remain in the inbox. The scan does not read or submit brokerage orders. Company valuation and buy thresholds remain on the existing valuation service.
