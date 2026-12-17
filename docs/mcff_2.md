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

## Phase 6 — Release validation and supervised rollout

**Do not interpret passing tests as validation of investment performance.**
The new fixtures are synthetic, not historical returns for the named companies.
No live feeds, paid research, migration, deployment or automatic trade is
required by this validation code.

### Offline replay

`python mcff_validation.py cohort.json` evaluates an archived end-of-day cohort
(or a chronologically ordered JSON array of cohorts). Each cohort has:

- `as_of`: ISO date; `universe`: the original membership list as of that date,
  including delisted/acquired securities and missing snapshots; use stable
  listing identifiers and independently check membership (ticker reuse needs
  manual mapping before replay).
- `outcome_dates`: shared increasing dates, starting on the decision date.
  `benchmark`: observations with `date` and a dividend/split-adjusted
  `total_return_index` on those dates, in comparable currency.
- `cases`: mapping of original securities to archived `snapshot`
  (`captured_at`, `fetched_at`, `fund` scorecard including reconciliation,
  `research` as saved then, `point` including versioned valuation contract,
  optional `event` as known then); independent review label
  `review_eligible` (true/false/omitted) and `outcome` total-return index
  observations. Include actual delisting proceeds/total loss, never remove
  failed companies. Unknown paths must be omitted, not set to zero.

The evaluator refuses future/unknown evidence dates, cross-security snapshots
and future reviews. It does not reconstruct historic valuations from today’s
restated company facts or today's investor approvals. Date resolution is
end-of-day only (not an intraday simulator). An archive and independently
verified review labels are still required — the program cannot prove external
data authenticity or that the input universe is complete. The strict policy,
not a legacy buy signal, determines the replay. Only evaluate archived
scorecards from the compatible schema/model revision.

Output tracks evaluated and missing counts, status counts, reviewed buy
denominator and false-favorable rate (disagreement with manual eligibility,
not a losing trade), and equal-weight entry-date, buy-and-hold total return
and maximum drawdown versus the specified benchmark. This is a hypothetical
cohort, not executed fills or time-series portfolio backtest; fees, taxes,
execution timing and overlapping-cohort aggregation are not simulated.
An unknown selected outcome or incomplete benchmark withholds returns rather
than dropping the security. Series mode reports changes only on comparable
evaluated members and preserves each cohort's denominator. Nothing projects or
guarantees a 20% return.

### Shadow and release controls

- Set `MCFF_VALIDATION_SHADOW=1` to show the current financial/entry result versus
  strict evidence requirements on the same loaded snapshot. No writes,
  calls to outside services or change to current permissions from the shadow
  result. Default off; set back to 0 to hide it. Existing
  `MCFF_EVIDENCE_MODE` controls financial evidence behavior separately.
- Recheck authorization dates at every shared consumption point (portfolio and
  watchlist valuation badges, Next Dollar, deployment ranking, alerts). An old
  permission cannot be promoted by a cached result. No change to personal
  price limits or to explicit review requirements.
- Before enabling strict evidence mode permanently: collect versioned
  historical snapshots across the full planned industry universe; independently
  compare actual figures and classifications against dated 10-K/10-Q/20-F,
  6-K, proxy and earnings releases. Include IFRS/ADRs, share splits, forks in
  ticker identity and delistings. Investigate every false favorable decision,
  missing metric, stale snapshot and material disagreement; compare the current
  and strict shadow view with the owner. Record coverage and source-specific
  limitations, not only scores.
- Run full CI and browser smoke tests (login, Fundamentals, MCFF, valuation,
  portfolio, Next Dollar, alerts) on staging. Retain owner approval before
  switching live policy. No schema migration is needed for these changes;
  existing score history remains intact. Do not backfill old confirmations
  or fabricated filing/quote dates. Cache refresh/re-review is the safe path.
- Rollback: disable shadow display; if strict mode has been enabled after
  approval, revert only the evidence display/policy setting to the previously
  approved safe policy. Never bypass confirmation, freshness, personal zones,
  or canonical valuation authorization. If evidence is unavailable, withhold
  buy decisions. Preserve all historic snapshots. Independent QA, actual
  archived-data replay, staging smoke tests and deployment sign-off remain
  required before production certification.
