# Valuation Intelligence Engine

Page: **Research → My Research → Valuation** (`/wealth/valuation?ticker=KLAC`).
API: `GET /api/wealth/valuation/<TICKER>?growth=&discount=&terminal=&years=` (percent values; all optional).

## Historical comparison methods

| Piece | How |
|---|---|
| Base fair value | Median of PEG, own-history multiple and DCF (`fair_price`), with the user's growth / DCF assumptions. Research comparison. Excluded from intrinsic values and entry eligibility. |
| DCF | Growth fades in a straight line from the starting rate to the terminal rate over N years, then a Gordon terminal value. Editable: growth (-10–40%), required return (6–16%), terminal (0–4%, always ≥2 pts under the required return), years (5–15). |
| Reverse DCF | Bisection for the starting growth that makes the DCF equal today's price, compared with the growth the company delivered. |
| Bear / base / bull | Growth, required return (±1 pt) and exit P/E (own 5-yr low / median / high) move together. |
| 5-yr annualized return | `(value / price)^(1/5) × (1 + required return) − 1`: the price closes the gap over five years while value compounds at the required return. An estimate, not a forecast. |
| Zones | Deep value ≤ load · Attractive ≤ start buying · Fair value ≤ fair × 1.10 · Expensive ≤ fair × 1.40 · Extremely expensive above. |
| Why the zone changed | Stored per user in `user_settings` (`valuation.zone.<T>`), on default assumptions only. Says whether the price, the fair value, or both moved. |
| Multiples | P/E (vs own history), forward P/E, PEG, P/FCF (vs own history), EV/EBIT, FCF yield, ROIC. Missing values show "—". |

## Industry rules
- Banks, insurers, capital markets: no DCF (FCF does not describe them), confidence capped at low.
- REITs: FFO / NAV are not in the data, so confidence is capped at low.
- Unprofitable companies: earnings multiples don't apply; note points to price / sales.

## Principles
- Quality (investor-scored Moat + CEO) sets the margin of safety only. It never moves fair value.
- Cost basis is never an input.
- Competitor comparison is **not built yet** — it needs a peer list and peer fundamentals. The page says so.

## Intrinsic Value workbench

[Final audit and source register](valuation_audit.md).

The first panel on the same Valuation page is the sourced Intrinsic Value workbench. The existing fair-price comparison remains available on that page and through its existing API. The workbench also links from M.C.F.F., verified Earnings Center results, Wealth Overview holdings and Watchlists. M.C.F.F. qualification continues to reflect Moat, CEO, Financials and Future. A qualifying business can trade above the modeled intrinsic price.

### Sources and calculations

- The existing Intelligence Hub supplies consecutive reported quarters, filing dates, guidance and verifiable earnings release markers. A recent SEC cover-page share count takes priority when the USD listing and its subsequent splits can be verified against the price history. Finnhub supplies the alternate current share count and beta. The Fundamentals Engine supplies annual history. Reported cash flow, CapEx and free cash flow are shown separately from projections.
- Older quarterly snapshots are refreshed through the existing one-company background queue when the DCF page needs the newer fields. The workbench displays the evidence it already has while waiting for the refresh.
- The enterprise DCF estimates FCFF as operating cash flow less capital expenditures plus after-tax financing interest, less stock-based compensation and verified after-tax investment interest where applicable. US-GAAP interest expense is a labeled proxy where cash interest is unavailable. The diagnostic WACC uses market equity and reported debt. Default projections use a disclosed 10% target debt weight for borrowers, with user-editable scenario discount rates. A quote move changes the diagnostic WACC and price comparison. The CAPM estimate uses the cached 10-year US Treasury yield where available, a labeled 4.25% reference otherwise, and a 5% equity risk premium assumption. The debt rate uses trailing interest over reported debt within supported bounds or a labeled 5.5% assumption. The tax rate uses trailing reported effective tax within supported bounds or a labeled 25% assumption.
- The 5-, 10- or 20-year forecast fades revenue growth to the terminal rate and FCFF margin to the scenario target. End-of-year discounting uses the scenario discount rate. Gordon terminal value is based on cash flow in the year after the forecast. Cash less debt bridges enterprise value to equity value. The current share count converts equity value to per-share value. Negative starting cash flow remains negative in the explicit forecast where applicable. Positive terminal cash flow represents an assumed recovery. Historical share changes exclude inferred splits.
- Banks, insurers and supported financial businesses use residual income with clean-surplus book-value and retention assumptions. Equity REITs use a common-dividend discount model when appropriate data is available. These equity models use cost of equity and have no enterprise-value bridge. Reverse DCF uses bisection on the operating or dividend growth assumption. An implied-growth result needs a current quote and a solution inside the supported range.
- Price-zone thresholds and margin of safety use the base intrinsic value. Investors can save their threshold preferences privately. Their forecast edits recalculate the workbench and expire when refreshed. Published snapshots use default forecast assumptions. Capital Deployment keeps its existing M.C.F.F., concentration, data freshness, and cash controls. A current premium valuation is an additional reason to withhold an allocation. The valuation feature neither submits orders nor writes to brokerage accounts.

### Configuration and operations

- The app applies migration `0015_intrinsic_value` with the existing startup migration runner. It adds a lookup index to the existing Intelligence Hub snapshot store and uses the existing earnings, fundamentals, portfolio and user settings tables. No new service, provider subscription or scheduler is required.
- For regular coverage, preserve the app's existing SEC EDGAR user-agent configuration and Finnhub share/metric access. FMP fallbacks require the application's existing FMP configuration. The existing `ANTHROPIC_API_KEY` enables optional investment briefs through the Intelligence Hub budget and cache. Deterministic research remains available without it.
- `GET /api/wealth/intrinsic/<ticker>` returns the default model, sourced earnings comparisons, history and a short-lived session-bound model revision. `POST` to the same URL recalculates with validated overrides. Saving price-zone rules requires `save_zones: true`. `POST /api/wealth/intrinsic/<ticker>/brief` requests the optional budgeted AI brief.

### Coverage and limitations

- Historical valuations begin at first observation. The app does not backdate a model using later filings. Saved capital costs and assumptions stay fixed for the evidence revision while the market comparison uses a fresh quote when available. Verified releases create an immutable observation through the earnings scanner, and the existing quarter queue rechecks pending filings. The full valuation is held or dated when a release only gives partial financial data. Prior valuation changes use comparable stored snapshots. Historical prices follow the chart provider’s current split basis.
- A traditional enterprise value is withheld when USD share basis, cash, debt, cash-flow classification or critical financial inputs cannot be verified. Foreign reporting currencies, ambiguous share classes, funds, and complex finance subsidiaries require separate analysis. REIT valuation uses distributions rather than NAV or AFFO. Enterprise value uses a simplified capital bridge. Preferred claims, incomplete minority and lease data, and future changes in share capital require issuer-specific review. The cash-flow model deducts verified SBC instead of also imposing a modeled dilution charge.
- Analyst consensus appears only where the existing release pipeline provides it on the comparable basis. AI briefs are labeled as generated and do not supply model inputs. Portfolio valuation coverage depends on the snapshots and quotes that are already available.
