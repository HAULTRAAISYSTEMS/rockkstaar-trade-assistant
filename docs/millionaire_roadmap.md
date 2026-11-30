# Millionaire Roadmap (Portfolio → Plan → Millionaire Roadmap)

`/wealth/roadmap` · API `GET/PUT /api/wealth/roadmap`, `POST /api/wealth/roadmap/simulate`

## What it shows
- **Goal ring + three projected dates**:
  - **Plan return**: the user's target.
  - **Your measured pace**: verified time-weighted return (TWR), used only after a year of verified history.
  - **Market average**: 10%.
- **Wealth progression chart**: the saved plan, a forecast from today's verified balance, the market-average forecast, the measured-pace forecast and the verified balance history.
- **Command-center figures**:
  - Balance, remaining to goal, and where the plan says the balance should be today (ahead or behind)
  - This year's contributions against target, TWR against target, and investment profit against the plan's required profit
  - Target year-end balance and MWR (XIRR)
- **Milestones**, from $10K up to the goal plus one level past it. Reached dates come from the verified value history, then from the recorded first-seen date. Unreached milestones get an estimate from the plan forecast.
- **Year-by-year table**: the saved baseline (start, planned contributions, required profit, target return, plan end) next to the actuals (contributions, profit, TWR, end, variance), with a forecast column for future years.
- **Simulator**: start balance, contribution schedule (weekly, biweekly, monthly or annual), yearly raise, duration, target and contribution start date. It compares the preset returns (5/8/10/12/15/20/25%) plus a custom rate, and is labelled *Hypothetical*.

## Where the numbers come from
Everything verified comes from `performance_payload`, the same engine the Performance page uses:
- **Value**: the Schwab snapshot (live or stored) or the ledger.
- **Contributions**: deposits minus withdrawals per year, with transfers between the user's own accounts paired and excluded.
- **TWR / MWR**: computed from the daily value series.

When ledger history isn't verified, the app's daily value log (`wa_value_log`) supplies year-end values and milestone dates, labelled as snapshots. Nothing is filled in with made-up data. Missing numbers show as "—".

**Investment profit** = end − start − net contributions, so deposits are never counted as gains.

## Math
- The annual return is an effective rate, compounded per period as (1+r)^(1/n) − 1.
- Contributions land at the end of each period.
- A period belongs to the calendar year it covers, so the Dec 1 → Jan 1 month counts as December.
- The yearly raise applies after each full year of contributions.
- Projections run until the goal year ends, capped at 60 years.

## Storage
The plan lives in `user_settings` under the key `wealth.roadmap`, as JSON per user. That table already exists, so no migration is needed. The JSON holds:
- `plan`
- `baselines[]`: every saved version, with its projection, kept up to 12. The latest one is the baseline.
- `milestones{}`: the first-seen date for each milestone.

## Owner seeding
The admin account gets the owner's plan on first visit (`OWNER_PLAN`: $7,800 start in 2027, $30K a year, 20%, $1M goal, six core holdings, $150 preferred cost). Every other user starts from a blank setup screen.

## Goal sync
When the plan is saved with "use as my goals" checked, it writes `wealth.performance.goal.<year>` for this year and next, once the plan has started. The Performance and Contributions pages then track the same targets. A goal saved there for the current year overrides the roadmap's targets for that year.
