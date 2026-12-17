# M.C.F.F. 2.0 (Project Apex, phase 4)

The four-gate rule is unchanged: **any failed pillar is DO NOT BUY**. Phase 4 adds:

| Piece | Rule |
|---|---|
| INSUFFICIENT EVIDENCE status | Nothing failed, but a gate is unscored, or a judged gate (Moat, CEO, Future) lacks a current confirmation and supporting document. Replaces the old "DO NOT BUY · research incomplete". |
| Score history | One snapshot per change of status or score (`user_settings` key `mcff.history.<T>`, last 60). Saved when you save, and when a view finds the filings-based Financials score or the status moved. AI-draft scores are not recorded as scores. |
| Quarterly reassessment | A judged gate is due 92 days after its "last verified" date, or as soon as a fiscal year newer than that date is filed. |
| Thesis checks | Your tripwires on the latest filed year: revenue growth, gross / operating / net / FCF margin, ROIC, stock comp ÷ revenue — "at least" or "at most" a percent. Saved on their own (`POST /api/wealth/mcff/<T>/thesis-checks`). |
| Alerts | Since the last different snapshot: a gate that went pass → fail, a score down ≥1 point, a status downgrade; plus broken thesis checks and due reviews. Shown on the M.C.F.F. tab ("Thesis watch") and the M.C.F.F. list ("Watch"). |
| Competitors | Not built: a peer list plus fundamentals per peer would use much of the free FMP plan's 250 calls/day. |

## Phase 1 decision safety

1. Save a score, supporting explanation, document URL and the date you checked it. Settings changes and ordinary saves cannot approve drafts. Use the separate confirmation button for each saved gate. The server checks the draft identifier against the user, ticker, gate, content and current financial context. A changed version returns HTTP 409. A malformed or unsupported submission returns HTTP 400.
2. A confirmation counts for up to 92 days. A changed scorecard, newer period or verified earnings event (including corrections) requires a new review. Historical entries remain available. Older records have no explicit approval digest and require reconfirmation. The app checks the format of citations and ties them to the reviewed text. The reviewer is responsible for checking the underlying claims.
3. Financials requires dated evidence. A known active blocker fails the gate even when coverage is insufficient. Saved quality is rechecked against the current investor record, cached fundamentals, earnings events and the latest history revision.
4. The preliminary evaluation may hold or block a purchase. Only the final M.C.F.F. decision can issue BUY ZONE. It requires a current qualifying intrinsic model, a current quote, and a price within both the personal and model limits. Set a personal maximum first. A price below the optional floor requires review. No orders are placed.

Run the decision and API regressions with `python -m pytest test_mcff_safety.py`. The optional browser test in `test_mcff_panel_browser.py` uses Playwright, a local Chromium executable and an isolated Flask test database.
