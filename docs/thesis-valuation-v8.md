# Thesis and valuation v8

The decision and methods table share a filing snapshot and quote in one response. The primary model remains available alongside the median of applicable methods. The probability-weighted cases come from that model and do not count as independent evidence. A version change prompts a rebuild on the next visit. Older observations are retained.

## Reading the card

- A failed Financials check shows the score, the investor's minimum, individual misses, and separate blocking and advisory flags. A low score still fails. Ordinary leverage warnings cannot veto a passing score. Missing evidence withholds entry signals.
- Two consecutive annual declines require three dated fiscal years. The check cannot infer an undisclosed cause. Negative annual cash flow is identified directly without guessing a break-even date.
- The share check compares outstanding shares on the cover and at quarter end, then identifies the separate EPS denominator. A discrepancy outside the existing diluted-share tolerance still limits confidence. Confirm the treatment of awards and splits before relying on a share count.
- The DCF breakdown expresses the first ten years, terminal value, and net assets and claims per share. The sensitivity table varies target operating margin by three percentage points and discount rate by 1.5 percentage points. These are scenarios, with no probability attached.
- The independent earnings calculator discounts a year-five share price derived from revenue growth, net margin, projected shares and exit P/E. It excludes dividends and does not change the saved model, settings or alerts. The 20% goal is separate from the user's hurdle and the DCF cost of capital.
- The segment editor and segment comparison use the same saved capital adjustments when available. Tesla's [2025 annual report, Note 16](https://www.sec.gov/Archives/edgar/data/1318605/000162828026003952/tsla-20251231.htm) supplies a fallback for that specific accession only. Its automotive total includes services. Any extra autonomy or robotics assumption must be incremental, net of expected costs. Opportunities remain standalone to avoid double counting.

## Forward validation

New eligible snapshots store bear, base and bull price scenarios at years 3, 5 and 10. Prior snapshots cannot establish an out-of-sample v8 record. A missing observation or benchmark does not count as a win or loss.

Run `python valuation_outcomes.py observations.csv --as-of YYYY-MM-DD` against a configured database with saved valuations. The CSV needs columns `ticker,priced,years,end,stock,benchmark`. Supply the original quote date and the last session on or before its anniversary. Both price factors must cover the same period and share basis. Use split-adjusted ending price divided by starting price for the stock and the S&P 500 price index for the benchmark. Include delisted issuers and their actual recovery, including zero for a total loss. Exclude dividends on both sides. Never fill missing returns with zero.

The report separates versions and horizons, excludes overlapping windows per ticker, and shows pending and missing data, sample size, annualized forecast error, scenario coverage, excess price return and the fraction reaching 20% annualized. Figures are decimals. Coverage reflects the tracked universe only. The report cannot verify a market data vendor's coverage or remove selection bias. It does not estimate total returns or certify a model's predictive accuracy.

## Verification

Run `python -m pytest -q` and `node --test tests/js/*.test.cjs`. The tests include filed financial fixtures, threshold overrides, review-only behavior, simultaneous refreshes, dated share counts, a reverse-margin round trip and a total-loss outcome.
