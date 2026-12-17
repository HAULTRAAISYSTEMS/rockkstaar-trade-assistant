"""Never let a trailing scalar with an unknown/stale date replace a fiscal-year margin."""
from datetime import date
import math


def dated(value):
    if not isinstance(value, str):
        return None
    try:
        day = date.fromisoformat(value)
        return day if day.isoformat() == value else None
    except ValueError:
        return None


def usable_ttm_margin(value, metric_period_end, fiscal_end, *, today=None):
    """Only the vendor metric's own period counts, not the date of a different filing."""
    end, fiscal = dated(metric_period_end), dated(fiscal_end)
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and end is not None
            and end <= (today or date.today()) and (fiscal is None or end > fiscal))
