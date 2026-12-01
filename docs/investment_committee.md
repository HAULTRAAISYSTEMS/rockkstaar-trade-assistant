# Investment Committee (Project Apex, phase 5)

Page: **Research → My Research → Investment Committee** (`/wealth/committee?ticker=`). Also linked from the Valuation page.

- **One data pull (the dossier):** M.C.F.F. status, gates, evidence, risks, thesis, thesis checks and alerts; the Valuation engine (zone, fair value, methods, bear/base/bull, reverse DCF, multiples); your position weight, largest holdings and cash; the Millionaire Roadmap goal and contributions. Each fact gets an id (F1, F2…). **Cost basis is left out.**
- **Seven analysts:** Quality, Financials, Growth, Valuation, Risk manager, Skeptic, Wealth planner. One Anthropic call, no web search, answers through a forced tool call so the JSON is always readable.
- **Shown, not averaged:** each analyst gives a stance (buy / accumulate / hold / avoid / not enough evidence), conviction 1–5, points citing fact ids, and what would change their mind. The committee shows the split (for / wait / against), the sharpest clashes and the open questions. There is no blended score.
- **Hard rule:** if M.C.F.F. says DO NOT BUY or INSUFFICIENT EVIDENCE, buy/accumulate votes are overruled to hold (and marked), whatever the model wrote.
- **Citations checked:** ids that aren't in the dossier are dropped from the record and shown struck-through in the text.
- **Cost:** about $0.01 (Quick, Haiku) or $0.08 (Deep, Sonnet) per meeting, estimated before you run it; the actual cost is shown after. It counts against the same daily AI limit as M.C.F.F. research (default $1.00).
- **History:** the last 6 meetings per ticker (`user_settings` `committee.<T>`).

Fix included: AI job rows were deleted after 1 hour, so the daily spend limit only saw the last hour and the 7-day M.C.F.F. research cache never hit. They're now kept 8 days.
