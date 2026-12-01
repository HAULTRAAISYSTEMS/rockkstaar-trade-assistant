# M.C.F.F. 2.0 (Project Apex, phase 4)

The four-gate rule is unchanged: **any failed pillar is DO NOT BUY**. Phase 4 adds:

| Piece | Rule |
|---|---|
| INSUFFICIENT EVIDENCE status | Nothing failed, but a gate is unscored, or a judged gate (Moat, CEO, Future) passes with no evidence written and no sources. Replaces the old "DO NOT BUY · research incomplete". |
| Score history | One snapshot per change of status or score (`user_settings` key `mcff.history.<T>`, last 60). Saved when you save, and when a view finds the filings-based Financials score or the status moved. AI-draft scores are not recorded as scores. |
| Quarterly reassessment | A judged gate is due 92 days after its "last verified" date, or as soon as a fiscal year newer than that date is filed. |
| Thesis checks | Your tripwires on the latest filed year: revenue growth, gross / operating / net / FCF margin, ROIC, stock comp ÷ revenue — "at least" or "at most" a percent. Saved on their own (`POST /api/wealth/mcff/<T>/thesis-checks`). |
| Alerts | Since the last different snapshot: a gate that went pass → fail, a score down ≥1 point, a status downgrade; plus broken thesis checks and due reviews. Shown on the M.C.F.F. tab ("Thesis watch") and the M.C.F.F. list ("Watch"). |
| Competitors | Not built: a peer list plus fundamentals per peer would use much of the free FMP plan's 250 calls/day. |

Quality only: nothing here reads fair value, price targets or cost basis.
