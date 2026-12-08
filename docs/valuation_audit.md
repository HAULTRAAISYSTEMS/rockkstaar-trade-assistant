# Institutional valuation audit

Baseline pulled from main at `53e71c1`. Filing review dated December 8, 2026.

## Tesla reconciliation

| Screenshot figure | What the application calculated |
|---|---|
| Historical base $130.17 and historical bull $309.97 | Relative earnings/cash-flow and market-multiple estimates from the legacy path. They stay in historical research. |
| DCF base $11.85 and DCF bull $56.72 | Intrinsic enterprise FCFF scenarios under the assumptions and evidence used at the time. The screenshot did not capture a reproducible signed revision. |
| Research entry $117.15 | $130.17 × 90%. |
| New strong-buy threshold $97.63 | $130.17 × 75%. |
| Earlier strong-buy threshold $45.86 | A separate thesis-ladder cutoff. That path used historical cheap multiples and could use a model/blended fallback. The original input snapshot is required to identify the branch used. |
| Intraday move $104.54 → $130.17 | $25.63, or 24.5%. Legacy values could be rebuilt when the cash-flow/earnings basis, historical multiples, financials or provider cache changed. Neither stored snapshot identifies both same-day input revisions, so the exact driver remains unverified. |

The current entry policy uses one base intrinsic estimate times the account's configured margin-of-safety factors. The default maximum entry is 80% of base and the strong accumulation cutoff is 65%. The quote, model revision and filing period accompany the result. Low confidence, stale data, and unqualified M.C.F.F. block the entry. Historical and industry methods remain separate with their own formulas.

### Independently checked trailing inputs

Amounts below are USD billions except per-share data and shares. The trailing bridge uses FY 2025 plus nine months 2026 less nine months 2025. Match the income line to net income attributable to common stockholders. A DEF 14A fact on the same annual tag previously supplied consolidated net income and was able to supersede the 10-K observation.

| Input | Reconstruction |
|---|---:|
| Revenue | 94.827 + 78.669 − 69.926 = 103.570 |
| Common net income | 3.794 + 2.378 − 2.954 = 3.218 |
| Operating cash flow | 14.747 + 14.897 − 10.934 = 18.710 |
| Capital spending | 8.527 + 13.014 − 6.134 = 15.407 |
| Cash flow after CapEx | 3.303 |
| Stock-based compensation | 2.825 + 3.346 − 1.871 = 4.300 |
| Cash and short-term investments, Sep. 30 | 17.853 + 27.594 = 45.447 |
| Borrowings and finance leases, Sep. 30 | 9.267 + 0.256 = 9.523 |
| Noncontrolling interests, Sep. 30 | 0.546 + 0.054 = 0.600 |
| Common shares outstanding, Oct. 15 | 3,952,757,946 |
| Approximate trailing diluted EPS | $0.91 from period-weighted diluted shares. The cover count is used for intrinsic price per share. |

The revised model starts with approximately negative $2.09B of owner FCFF after stock pay and after-tax interest adjustments. Short-term investments enter the equity bridge once investment interest is removed from forecast operating cash flow. The reported finance-lease balances are included for Tesla. Preferred claims and issuer-specific financing treatment need further checks where present.

[2025 10-K](https://www.sec.gov/Archives/edgar/data/1318605/000162828026003952/tsla-20251231.htm) · [September 2026 10-Q](https://www.sec.gov/Archives/edgar/data/1318605/000162828026066775/tsla-20260930.htm)

### Controlled before-and-after comparison

Same latest public facts, no management guidance or annual margin calibration, fixed 1.9 beta and 4.25% Treasury assumptions, and fixture quote of $356.45. This reproduces the code paths under documented inputs. The screenshot used a different evidence revision.

| Engine | Bear | Base | Bull | Entry |
|---|---:|---:|---:|---|
| Version 2 from main | $2.57 | $2.85 | $11.66 | Legacy paths could surface unrelated relative thresholds |
| Version 3 | $7.98 | $8.11 | $13.56 | Withheld for low confidence |

The larger net non-operating asset bridge and the change from quote-weighted to target-weight discounting raised the result in this controlled run. Including investment income adjustments reduced operating cash flow. At 12.5% discount, 2.5% terminal growth, 8% starting growth, and 8% target owner margin, a separate 10-year Decimal calculation gives about $25.65 per share. This is a formula check under stated assumptions.

## Issuer review

Original filings and SEC extracted facts were checked for identity and representative fields. This does not certify every field or a default buy target for all 14 names.

| Ticker | Primary source | Coverage and outstanding issues |
|---|---|---|
| TSLA | [10-Q · 2026-09-30](https://www.sec.gov/Archives/edgar/data/1318605/000162828026066775/tsla-20260930.htm) | SEC quarterly source, owner cash flow and equity bridge independently checked. Negative starting owner cash flow keeps default scenarios at low confidence. |
| NVDA | [10-Q · 2026-07-26](https://www.sec.gov/Archives/edgar/data/1045810/000104581026000075/nvda-20260726.htm) | FCFF and split-adjusted share basis. SEC comparison file ends July 26. Subsequent earnings require a matching financial revision. |
| KLAC | [10-Q · 2026-09-30](https://www.sec.gov/Archives/edgar/data/319201/000031920126000034/klac-20260930.htm) | FCFF with historical scenario calibration and filed products/services mix where available. Separate absolute and historical P/FCF comparisons. |
| SPCX | [10-Q · 2026-09-30](https://www.sec.gov/Archives/edgar/data/1181412/000162828026066880/spcx-20260930.htm) | Space Exploration Technologies Corp. Recent listing, multi-class denominator and gaps in comparable cash-flow quarters. Entry withheld. |
| SKHY | [IPO prospectus · July 2026](https://www.sec.gov/Archives/edgar/data/2120882/000119312526299963/d32785d424b4.htm) | SK hynix Inc. ADS. Prospectus specifies 1 ADS = 0.1 common share. A verified KRW financial snapshot, FX policy and listing bridge are required together. USD DCF withheld. |
| GOOG | [10-Q · 2026-09-30](https://www.sec.gov/Archives/edgar/data/1652044/000165204426000084/goog-20260930.htm) | Alphabet Class C. Class A/B/C equivalent denominator needed on the quote basis. Single-class companyfacts cover counts are ambiguous. |
| CRWD | [10-Q · 2026-10-31](https://www.sec.gov/Archives/edgar/data/1535527/000153552726000038/crwd-20261031.htm) | Cybersecurity. SBC materially changes free cash flow to owners. Historical SaaS metrics are comparisons. |
| V | [10-K · 2026-09-30](https://www.sec.gov/Archives/edgar/data/1403161/000140316126000134/v-20260930.htm) | Visa Class A. Common class-conversion economics require a verified equivalent denominator. Settlement balances are not operating surplus cash. |
| ADSK | [10-Q · 2026-10-31](https://www.sec.gov/Archives/edgar/data/769397/000076939726000071/adsk-20261031.htm) | Subscriptions and SBC. Missing comparable financing-interest facts limit verification. |
| ANET | [10-Q · 2026-09-30](https://www.sec.gov/Archives/edgar/data/1596532/000159653226000254/anet-20260930.htm) | Arista Networks. Historical share basis is split-sensitive and coverage gaps remain in CapEx and debt. |
| MSFT | [10-Q · 2026-09-30](https://www.sec.gov/Archives/edgar/data/789019/000119312526436133/msft-20260930.htm) | FCFF. Unclassified financial investments and data-center financing require a consistent cash and lease bridge. |
| AMZN | [10-Q · 2026-09-30](https://www.sec.gov/Archives/edgar/data/1018724/000101872426000040/amzn-20260930.htm) | Diversified FCFF. Negative trailing reported free cash flow requires normalization and recovery assumptions. Independent AWS and retail cash flows are not available for an automatic SOTP. |
| JPM | [10-Q · 2026-09-30](https://www.sec.gov/Archives/edgar/data/19617/000162828026069523/jpm-20260930.htm) | Residual income and book-value cross-check. Bank operating cash flow and deposits do not support industrial FCFF. Comparable quarters and normalized ROE require review. |
| EQIX | [10-Q · 2026-09-30](https://www.sec.gov/Archives/edgar/data/1101239/000110123926000180/eqix-20260930.htm) | REIT dividend discount and research AFFO cross-check. Maintenance CapEx, distributions and NAV require separate reconciliation. |


## Release checks and remaining work

- Quote invariance is tested with distinct market prices. Quote-weighted WACC is diagnostic. The default model uses a 10% target debt weight for borrowers, zero for explicit no-debt cases, and inspectable scenario discount rates. The target mix remains an assumption. Issuer-level capital structures need calibration.
- The FCFF projection uses operating cash flow net of working-capital changes, then forecasts an owner margin. It does not forecast receivables, inventories and payables separately. A reconciled FCFE estimate requires net borrowing and claim-level financing details and is withheld.
- Research alternatives remain visible for semiconductors, cyclical memory, software and cybersecurity, banking, REITs, utilities, diversified technology and emerging issuers. A valid sector comparison does not authorize an entry. Tesla's SOTP labels the reported businesses and shows individual probability-weighted options. Standalone charging and FSD cash flow, probabilities for Robotaxi and Optimus, and overlap between them remain unverified, so they stay out of totals and targets.
- Existing databases and credentials suffice. The valuation version and quarter payload schema change in the existing snapshot store. The existing bounded refresh queue updates on demand and on normal schedule. Older saved observations are historical evidence and cannot authorize entries. Deployment does not trigger a global rebuild.
- The consolidated PR is held for review. Release depends on resolving the flagged critical inputs and confirming complete original-filing reconciliation for all requested issuers. Live brokerage smoke tests and the production data path were outside the isolated audit environment.
