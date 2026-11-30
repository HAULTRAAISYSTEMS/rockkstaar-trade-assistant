# Valuation Intelligence Engine (Project Apex, phase 3)

Page: **Research → My Research → Valuation** (`/wealth/valuation?ticker=KLAC`).
API: `GET /api/wealth/valuation/<TICKER>?growth=&discount=&terminal=&years=` (percent values; all optional).

## What it computes

| Piece | How |
|---|---|
| Base fair value | Median of PEG, own-history multiple and DCF (`fair_price`), with the user's growth / DCF assumptions. Defaults reproduce the M.C.F.F. Fair Price exactly. |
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
