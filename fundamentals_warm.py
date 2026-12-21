"""Keep holdings and watchlist fundamentals fresh so a page opens from cache.

Gentle on purpose: one company at a time, spaced out, only companies already loaded from SEC
filings (so it never spends the Financial Modeling Prep free-plan quota), and it stops when the
SEC download slot is busy or Finnhub is rate limiting. It reloads; it never grades or drafts.
"""
from __future__ import annotations

WARM_AFTER_HOURS = 20          # reload before the 24-hour cache would lapse
MAX_PER_ROUND = 30
GAP_SECONDS = 120


def pick(tickers, lookup, current_version, limit=MAX_PER_ROUND) -> list[str]:
    """Which loaded companies are due. `lookup(t)` returns (data, age_hours) or None."""
    out, seen = [], set()
    for t in tickers or []:
        t = str(t or "").upper().strip()
        if not t or t in seen:
            continue
        seen.add(t)
        aged = lookup(t)
        if not aged:
            continue                                  # never opened: its first visit loads it
        data, age = aged
        if (data or {}).get("data_source_note"):
            continue                                  # FMP/Yahoo-sourced: keep the free-plan calls
        if (data or {}).get("scorecard_version") == current_version and age < WARM_AFTER_HOURS:
            continue
        out.append(t)
        if len(out) >= limit:
            break
    return out


def run(tickers, *, load, busy, sleep, gap=GAP_SECONDS) -> list[str]:
    """Reload each ticker in turn; stop early when `busy()` says the providers are occupied."""
    done = []
    for t in tickers:
        if busy():
            break
        try:
            load(t)
            done.append(t)
        except Exception:
            pass
        sleep(gap)
    return done
