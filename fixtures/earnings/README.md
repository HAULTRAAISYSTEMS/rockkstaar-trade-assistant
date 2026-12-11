# Earnings release fixtures

HTML in the shape of SEC 8-K Exhibit 99.1 earnings releases (tables with "$"
in their own cells, dates in header rows, prose headline paragraphs and an
outlook section), used as regression tests for `earnings_parse` and
`earnings_scanner`.

The figures are the ones each company published. They were read from the
filed exhibits listed below. The documents are trimmed: only the rows the
parser reads, plus nearby distractor rows, are kept. Columns that were not
needed (nine/six-month totals) are left out rather than invented.

| File | Company | Filed | Source exhibit |
|---|---|---|---|
| mrvl_q3fy2027_ex991.html | Marvell, Q3 FY2027 (quarter ended Oct 31, 2026) | Dec 1, 2026 | sec.gov/Archives/edgar/data/1835632/000110465926133339/tm2630963d1_ex99-1.htm |
| crdo_q2fy2027_ex991.html | Credo, Q2 FY2027 (quarter ended Oct 31, 2026) | Dec 1, 2026 | sec.gov/Archives/edgar/data/1807794/000162828026076473/credoq22027ex-991.htm |
| okta_q3fy2027_ex991.html | Okta, Q3 FY2027 (quarter ended Oct 31, 2026) | Dec 1, 2026 | sec.gov/Archives/edgar/data/1660134/000166013426000086/okta-10312026_ex991.htm |
| cost_q1fy2027_ex991.html | Costco, Q1 FY2027 (quarter ended Nov 22, 2026) | Dec 10, 2026 | sec.gov/Archives/edgar/data/909832/000090983226000181/costex9918-k121026.htm |

Marvell's prior-year column uses the rounded Q3 FY2026 figures from its
December 2, 2025 release ($2.075 billion revenue, $1.901 billion net income).
