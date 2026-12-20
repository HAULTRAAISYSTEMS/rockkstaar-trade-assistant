"""Automatic M.C.F.F. AI research: when a stock is due and what the job may spend.

Pure rules, no network. The app wires them to the existing research job
(wealth_routes) and its daily limit. Nothing here confirms a draft: the AI
only writes drafts, and only the investor's own confirmation makes a gate count.

Approved scope (Tim, 2026-12-20): holdings + watchlist only; refresh on a new
10-K/10-Q (or foreign annual) or after 90 days; hard monthly cap, default $10.
"""
from __future__ import annotations

import json
from datetime import date, datetime

PERIODIC_FORMS = {"10-K", "10-Q", "20-F", "40-F"}
REFRESH_DAYS = 90
MAX_PER_SWEEP = 3
DEFAULT_MONTHLY_CAP = 10.0
CAP_RANGE = (1.0, 100.0)
ENABLED_KEY = "mcff_auto_enabled"
CAP_KEY = "mcff_auto_cap"
MONTH_KEY = "mcff_auto_month"
RECORD_PREFIX = "mcff_auto_last:"
GATES = ("moat", "ceo", "future")


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def enabled(raw) -> bool:
    """On by default (approved); only an explicit "0" turns it off."""
    return str(raw if raw is not None else "1").strip() != "0"


def monthly_cap(raw) -> float:
    try:
        cap = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_MONTHLY_CAP
    return cap if CAP_RANGE[0] <= cap <= CAP_RANGE[1] else DEFAULT_MONTHLY_CAP


def latest_periodic_filing(ctx) -> str | None:
    """Filing date of the newest annual or quarterly report in the research context."""
    days = [_day(d.get("filed")) for d in (ctx or {}).get("documents") or []
            if isinstance(d, dict) and d.get("form") in PERIODIC_FORMS]
    days = [d for d in days if d]
    return max(days).isoformat() if days else None


def due(record, filing, today) -> tuple[bool, str]:
    """Is a fresh draft due? A failed attempt waits until tomorrow so a broken
    run cannot spend the month's budget in a loop."""
    today = _day(today) or date.today()
    record = record if isinstance(record, dict) else {}
    if _day(record.get("failed")) == today:
        return False, "retry tomorrow"
    last = _day(record.get("at"))
    if last is None:
        return True, "first run"
    seen, new = _day(record.get("filing")), _day(filing)
    if new and (seen is None or new > seen):
        return True, "new filing"
    if (today - last).days >= REFRESH_DAYS:
        return True, "90 days old"
    return False, "current"


def parse_record(raw):
    try:
        out = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def month_key(now: datetime) -> str:
    return f"{now.year:04d}-{now.month:02d}"


def spent_this_month(raw, now: datetime) -> float:
    data = parse_record(raw)
    if data.get("month") != month_key(now):
        return 0.0
    try:
        return max(0.0, float(data.get("spent") or 0))
    except (TypeError, ValueError):
        return 0.0


def add_spend(raw, now: datetime, amount) -> str:
    try:
        amount = max(0.0, float(amount or 0))
    except (TypeError, ValueError):
        amount = 0.0
    return json.dumps({"month": month_key(now), "spent": round(spent_this_month(raw, now) + amount, 4)})


def room(spent: float, cap: float, estimate: float) -> bool:
    """The run may start only if its estimated cost still fits under the cap."""
    return spent + estimate <= cap + 1e-9


def pick(held, watch, limit=MAX_PER_SWEEP * 10) -> list[str]:
    """Holdings first, then watchlist, no duplicates, valid-looking symbols only."""
    seen, out = set(), []
    for t in list(held or []) + list(watch or []):
        t = str(t or "").upper().strip()
        if t and t not in seen and len(t) <= 6 and t.replace(".", "").replace("-", "").isalnum():
            seen.add(t)
            out.append(t)
    return out[:limit]


def uncounted(gates: dict) -> list[str]:
    """Judged gates the investor has not confirmed yet."""
    return [g for g in GATES if not (gates.get(g) or {}).get("counted")]
