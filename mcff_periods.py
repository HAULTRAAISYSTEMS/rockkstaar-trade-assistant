"""Fiscal-year joins for annual scorecard history (newest first)."""
from mcff_policy import day, number


def annual_rows(fund):
    rows = [r for r in (fund or {}).get("history") or [] if isinstance(r, dict)]
    if not rows:
        return []
    if any("year_offset" in r for r in rows):
        offsets = [number(r.get("year_offset")) for r in rows]
        if any(x is None or not x.is_integer() or x < 0 for x in offsets):
            return []
        if min(offsets) != 0 or len(set(offsets)) != len(rows):
            return []
        rows.sort(key=lambda r: number(r["year_offset"]))
    elif all(day(r.get("period_end")) for r in rows):
        rows.sort(key=lambda r: r["period_end"], reverse=True)
    dated = [r["period_end"] for r in rows if r.get("period_end")]
    if len(dated) != len(set(dated)):
        return []
    if any(r.get("period_type", "FY") not in ("FY", "annual") for r in rows):
        return []
    return rows


def years_between(new, old):
    if new.get("period_end") or old.get("period_end"):
        a, b = day(new.get("period_end")), day(old.get("period_end"))
        if not a or not b:
            return None
        days = (a - b).days
        years = round(days / 365.25)
        return years if years > 0 and abs(days - 365.25 * years) <= 21 else None
    a, b = number(new.get("year_offset")), number(old.get("year_offset"))
    return int(b - a) if a is not None and b is not None and b > a else None


def consecutive(fund, key):
    rows = annual_rows(fund)
    values = []
    for i, row in enumerate(rows):
        if i and years_between(rows[i - 1], row) != 1:
            break
        if row.get("margins_are_ttm") and key.endswith("_margin_num"):
            break
        value = number(row.get(key))
        if value is None:
            break
        values.append(value)
    return values


def score_ratio(fund, key):
    """Engine scalars are percentage points, annual history columns are ratios."""
    value = number((fund or {}).get(key))
    unit = ((fund or {}).get("metric_units") or {}).get(key, "percentage_points")
    if value is None or unit not in ("percentage_points", "ratio"):
        return None
    return value / 100 if unit == "percentage_points" else value
