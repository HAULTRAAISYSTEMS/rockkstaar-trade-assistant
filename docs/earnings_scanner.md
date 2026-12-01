# Earnings scanner

Detects results for every watchlist company as soon as they are published, and sends one
notification per report: in-app always, and browser push unless the user is in quiet hours.

## Why it was rebuilt (MRVL, December 1, 2026)

Marvell reported Q3 FY2027 after the close on December 1, 2026 and **filed its 10-Q the same day**.
CRDO and OKTA reached the notification center; MRVL never did. There were five causes:

1. **The 8-K reader ignored same-day 10-Qs.** `earnings_release.pending_release` only reported an
   Item 2.02 8-K filed *strictly after* the latest 10-Q/10-K. With both filed on December 1, MRVL's
   release was suppressed. CRDO and OKTA file their 10-Qs later, so they passed.
2. **Calendar actuals depended on the fallback source.** Yahoo (the primary calendar) gives dates but
   no actual EPS. Finnhub (which has actuals) was only asked about tickers Yahoo missed, and Yahoo
   found MRVL.
3. **Slow checks.** Results were checked every 20–30 minutes through a 6-hour calendar cache, and a
   company drops off the calendar the day after it reports.
4. **Push daily cap.** A cap of 3 could swallow a result. The "already seen" state was saved even
   when nothing was sent, so the result was never retried.
5. **The Command Center strip** needed a calendar actual (see cause 2) and dropped the row once the
   day had passed.

## How it works now (`earnings_scanner.py`, `earnings_parse.py`)

- **Schedule:** watched rows from the calendar are kept in `earnings_events`: date, session, and
  consensus EPS and revenue. The estimates outlive the calendar row.
- **Cadence:** the leader web worker ticks every 60 s. Each ticker is checked:
  - every 60 s inside a release window: before the open 06:00–10:30 ET; after the close 15:50–20:30 ET
    plus 06:00–09:30 the next morning;
  - every 90 s during market hours, every 120 s when the time is TBD (all day);
  - every 15 min within a day before to three days after the date;
  - in a full 10-day sweep (backfill) every 30 min.

  The Render cron runs the same pass every 5 minutes as a backstop.
- **Sources, in order:**
  1. SEC EDGAR 8-K Item 2.02, exhibit 99.1. Official; the 10-Q is never required or waited for.
  2. The company's investor-relations RSS. Official; MRVL is seeded, add others on the admin page.
  3. Finnhub `/stock/earnings`, then FMP `/stable/earnings`. Provider data, used only 25 minutes after
     a window opens with nothing official. FMP is capped at 40 calls a day.

  Each request gets 3 attempts with backoff on timeouts, 429 and 5xx. A circuit breaker rests a source
  for 10 minutes after 5 failures in a row. SEC requests are paced at 0.15 s or more apart.
- **Extraction:** revenue, net income, GAAP diluted EPS and adjusted (non-GAAP) diluted EPS. Tables
  are read first, prose is the fallback. Year-over-year growth comes from the year-ago column.
  Guidance captures revenue and EPS ranges (`$3.900 billion +/- 5%`, `between $645.0 million and
  $655.0 million`, `$0.97 to $0.99`).
- **Fiscal years:** the label comes from the release ("third quarter of fiscal year 2027"), otherwise
  from the SEC `fiscalYearEnd`. This handles 52/53-week quarters that end in the first days of a month.
  The dedupe key is `TICKER|YYYY-MM` (the period-end month), so all sources agree on one key.
- **Beat / meet / miss:** EPS is compared on the consensus basis. Adjusted EPS is used when the
  company reports it, GAAP otherwise. MEET means the same cent. Revenue MEET means within 0.5% of the
  estimate. With no estimate, no verdict is given.
- **Notifications:**
  - Key `earnres|TICKER|YYYY-MM`. The inbox, the push delivery table and the results table all
    reject a second copy.
  - Provider-only results say "not yet confirmed by the company's filing". A later SEC result
    upgrades them silently.
  - Results more than 24 h old are caught up in-app ("Missed earlier: …") without a push.
  - Push is not counted against the daily cap. It honours quiet hours and the "earnings results"
    switch.
- **Duplicates with the old paths:** the calendar push and the inbox cron no longer send results.
  Anyone who already got an old-style "X reported…" item for a report is not notified again.
- **Pages:**
  - The Earnings Center shows "Latest results", with numbers, verdicts, guidance and a source link.
  - The Command Center strip keeps a verified result for two days.
  - Admin → **Earnings scanner** shows the last check, sweep, detection and calendar refresh, each
    source's last success, last error, failures in a row and calls today, the schedule with its
    check interval, detected results, IR feeds and the log. It also has "Run a full sweep now".

## Tests

`test_earnings_scanner.py`: the MRVL regression (same-day 10-Q), CRDO and OKTA, parser fixtures
taken from the filed exhibits (`fixtures/earnings/`), fiscal years, cadence, retries and the circuit
breaker, provider fallback and the verified upgrade, the IR feed, backfill, dedupe across processes,
push rules, the strip and the pages.
