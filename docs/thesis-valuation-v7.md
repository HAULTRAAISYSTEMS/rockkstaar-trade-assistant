# Thesis valuation v7

The headline uses the saved intrinsic model when a projection is available. The alternative is the median of applicable intrinsic methods, labelled on the card. The cents paid per dollar on the headline uses that same basis. The range and method median remain visible for comparison.

## Model selection

- Operating companies and payment networks use enterprise discounted cash flow.
- Banks, insurers, credit businesses and industrials with captive financing use residual income. A captive lender funds customer loans, so treating all funding as factory debt can distort value.
- REITs use the dividend model with a separate FFO comparison when available.
- ETFs use holdings coverage in the methods table. A corporate forecast cannot substitute for missing fund holdings.

With four to seven consecutive fiscal years of comparable revenue, operating income and cash flow, bear, base and bull target margins use the 25th, 50th and 75th percentiles of annual margins. Each gets 75% weight and the trailing margin gets 25%, subject to a 45% ceiling. With incomplete annual evidence the previous rolling-margin estimates remain. These are modeling choices. Rerun with alternate assumptions to measure sensitivity. Existing snapshots stay in history. The next model build uses version 7.

## Reading the comparisons

| Figure | Calculation | Limit |
|---|---|---|
| Probability-weighted value | 25% bear + 50% base + 25% bull | Editable weights are temporary assumptions. A missing or unordered case suppresses the estimate. |
| Historical P/E value | Filed trailing EPS × historical median P/E | Suppressed for abnormal earnings and missing evidence. The window preference is five, three, then ten years. |
| Forward earnings value | Forecast EPS × the same multiple ÷ (1 + cost of equity) | Assumes a one-year horizon. The provider may use adjusted earnings. The seven-day check uses retrieval date, so it cannot guarantee analyst freshness. |
| Sum of the parts | Segment sales × user multiples, summed and adjusted for net debt, divided by shares | All segment multiples must be entered for the comparison. Optional ventures stay separate to avoid double counting. |

The scenario comparison and relative prices do not set entry prices. The 20% return requirement is separate from the model discount rate. Low-confidence or stale decisions withhold entry prices and reachability on the Thesis card. The projection endpoint remains available for simulations.

## Checks

Run `python -m pytest -q` and `node --test tests/js/*.test.cjs`. The saved filing tests exercise model behavior on a fixed date. They do not certify live data or predict returns.
