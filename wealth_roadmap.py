"""Millionaire Roadmap: plan, forecast and milestones.

Pure calculations, no I/O. The route feeds in the user's saved plan and the
verified numbers the Performance engine already produces (portfolio value,
daily value series, net contributions per year, annual time-weighted
returns), and this module turns them into:

* the **baseline** — the plan exactly as saved, projected year by year until
  the goal is reached (kept as a historical record when the plan changes);
* the **forecasts** — today's verified balance rolled forward at the plan's
  return, at the user's own measured pace, and at a market-average 10%;
* **actuals by year** — start/end balance, contributions, investment profit
  (end − start − net contributions, so deposits are never counted as profit)
  and the year's time-weighted return;
* **milestones** — achieved dates read from the verified value history,
  estimated dates from the plan forecast;
* the **simulator** — any start, contribution schedule, raise and return.

Compounding: the annual return is an effective rate, applied per period as
(1 + r)^(1/n) − 1, and each contribution lands at the end of its period
(the conservative convention: new money doesn't earn in the period it
arrives). Hypothetical projections are always labelled as such by the page;
nothing here promises a return.
"""
from __future__ import annotations

from datetime import date, timedelta
import calendar as _cal

PRESETS = [
    ("conservative", "Conservative", 5.0),
    ("moderate", "Moderate", 8.0),
    ("market", "Market growth", 10.0),
    ("growth", "Growth", 12.0),
    ("aggressive", "Aggressive", 15.0),
    ("exceptional", "Exceptional", 20.0),
    ("high", "High-growth", 25.0),
]
MILESTONES = [10_000, 25_000, 50_000, 100_000, 250_000, 500_000, 750_000,
              1_000_000, 2_000_000, 5_000_000, 10_000_000]
FREQUENCIES = {"weekly": 52, "biweekly": 26, "monthly": 12, "annual": 1}
MARKET_AVERAGE_PCT = 10.0
MAX_YEARS = 60
PACE_MIN_DAYS = 365          # a pace from less than a year of history is noise

# What a brand-new user starts from: nothing assumed about their money.
DEFAULT_PLAN = {
    "start_balance": None, "start_year": None, "annual_contribution": None,
    "frequency": "monthly", "contribution_increase_pct": 0.0, "return_pct": 10.0,
    "goal": 1_000_000.0, "core_count": 6, "preferred_cost": None,
}

# The app owner's own plan, filled in the first time the owner (the admin
# account) opens the Roadmap. Every other user starts from DEFAULT_PLAN and
# sets their own numbers.
OWNER_PLAN = {
    "start_balance": 7800.0, "start_year": 2027, "annual_contribution": 30000.0,
    "frequency": "monthly", "contribution_increase_pct": 0.0, "return_pct": 20.0,
    "goal": 1_000_000.0, "core_count": 6, "preferred_cost": 150.0,
}


def _f(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and out not in (float("inf"), float("-inf")) else None


def clean_plan(data: dict, today: date) -> dict:
    """Validate a plan the user submitted. Raises ValueError with a readable message."""
    if not isinstance(data, dict):
        raise ValueError("Send the plan as an object.")
    start = _f(data.get("start_balance"))
    if start is None or not 0 <= start <= 1e10:
        raise ValueError("Enter a starting balance of $0 or more.")
    try:
        year = int(data.get("start_year"))
    except (TypeError, ValueError):
        raise ValueError("Choose the year the plan starts.") from None
    if not 1990 <= year <= today.year + 10:
        raise ValueError(f"Choose a start year between 1990 and {today.year + 10}.")
    contrib = _f(data.get("annual_contribution"))
    if contrib is None or not 0 <= contrib <= 1e9:
        raise ValueError("Enter a yearly contribution of $0 or more.")
    freq = data.get("frequency") or "monthly"
    if freq not in FREQUENCIES:
        raise ValueError("Choose weekly, biweekly, monthly or annual contributions.")
    raise_pct = _f(data.get("contribution_increase_pct")) or 0.0
    if not 0 <= raise_pct <= 100:
        raise ValueError("Keep the yearly contribution raise between 0% and 100%.")
    ret = _f(data.get("return_pct"))
    if ret is None or not -50 <= ret <= 100:
        raise ValueError("Enter a target return between −50% and 100% a year.")
    goal = _f(data.get("goal"))
    if goal is None or not 1_000 <= goal <= 1e11:
        raise ValueError("Enter a wealth goal of at least $1,000.")
    if goal <= start:
        raise ValueError("Set a goal above the starting balance.")
    try:
        core = int(data.get("core_count") or 0)
    except (TypeError, ValueError):
        core = 0
    if not 0 <= core <= 50:
        raise ValueError("Choose between 0 and 50 core holdings.")
    pref = _f(data.get("preferred_cost"))
    if pref is not None and not 0 < pref <= 1e6:
        raise ValueError("Leave the preferred cost blank or enter a positive price.")
    return {"start_balance": round(start, 2), "start_year": year, "annual_contribution": round(contrib, 2),
            "frequency": freq, "contribution_increase_pct": round(raise_pct, 4), "return_pct": round(ret, 4),
            "goal": round(goal, 2), "core_count": core, "preferred_cost": round(pref, 2) if pref else None}


def _add_months(day: date, months: int) -> date:
    m = day.month - 1 + months
    y = day.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(day.day, _cal.monthrange(y, m)[1]))


def _next(day: date, frequency: str) -> date:
    if frequency == "weekly":
        return day + timedelta(days=7)
    if frequency == "biweekly":
        return day + timedelta(days=14)
    if frequency == "annual":
        return _add_months(day, 12)
    return _add_months(day, 1)


def simulate(start_balance: float, annual_contribution: float, return_pct: float, *,
             start: date, frequency: str = "monthly", increase_pct: float = 0.0,
             contribution_start: date | None = None, years: int | None = None,
             target: float | None = None) -> dict:
    """Compound period by period from `start`.

    `annual_contribution` is the first year's total, split evenly across the
    periods; it rises by `increase_pct` on each anniversary of the first
    contribution. Runs `years` years, or until `target` is reached (capped at
    MAX_YEARS). Returns the monthly path, calendar-year rows and the goal date.
    """
    n = FREQUENCIES.get(frequency, 12)
    r = (1 + max(return_pct, -99.0) / 100) ** (1 / n) - 1
    per = (annual_contribution or 0.0) / n
    first_pay = contribution_start or start
    end = _add_months(start, 12 * (years if years else MAX_YEARS))
    bal, contributed = float(start_balance or 0.0), 0.0
    day = start
    goal_date = None if target is None or bal < target else start
    years_out: dict[int, dict] = {}
    path = [(start, bal, contributed)]
    last_month = (start.year, start.month)

    def row(y):
        return years_out.setdefault(y, {"year": y, "start": None, "contributions": 0.0, "growth": 0.0, "end": None})

    row(start.year)["start"] = bal
    raises = 0
    while True:
        nxt = _next(day, frequency)
        if nxt > end:
            break  # only whole periods
        # A period's growth and contribution belong to the year it covers:
        # the Dec 1 → Jan 1 month is December's.
        y = (nxt - timedelta(days=1)).year
        if years is None and goal_date is not None and y > goal_date.year:
            break  # finished the calendar year the goal lands in
        rec = row(y)
        if rec["start"] is None:
            rec["start"] = bal
        growth = bal * r
        bal += growth
        rec["growth"] += growth
        if nxt >= first_pay:
            # yearly raise on each anniversary of the first contribution
            while increase_pct and _add_months(first_pay, 12 * (raises + 1)) < nxt:
                raises += 1
            pay = per * (1 + increase_pct / 100) ** raises
            bal += pay
            contributed += pay
            rec["contributions"] += pay
        rec["end"] = bal
        if goal_date is None and target is not None and bal >= target:
            goal_date = nxt - timedelta(days=1)  # the last day of the period it's reached in
        if (nxt.year, nxt.month) != last_month:
            path.append((nxt, bal, contributed))
            last_month = (nxt.year, nxt.month)
        day = nxt
    rows = []
    for y in sorted(years_out):
        rec = years_out[y]
        if rec["end"] is None:
            continue
        rec["profit"] = rec["end"] - rec["start"] - rec["contributions"]
        rec["return_pct"] = return_pct
        rec["goal_pct"] = (rec["end"] / target * 100) if target else None
        rows.append({k: (round(v, 2) if isinstance(v, float) else v) for k, v in rec.items()})
    return {"path": [(d.isoformat(), round(b, 2), round(c, 2)) for d, b, c in path], "years": rows,
            "goal_date": goal_date.isoformat() if goal_date else None,
            "reached": goal_date is not None, "end_balance": round(bal, 2),
            "total_contributions": round(contributed, 2),
            "growth": round(bal - (start_balance or 0.0) - contributed, 2)}


def baseline(plan: dict) -> dict:
    """The plan as saved: Jan 1 of the start year until the goal is reached."""
    start = date(int(plan["start_year"]), 1, 1)
    out = simulate(plan["start_balance"], plan["annual_contribution"], plan["return_pct"], start=start,
                   frequency=plan.get("frequency", "monthly"), increase_pct=plan.get("contribution_increase_pct") or 0,
                   target=plan["goal"])
    return out


def value_on(path: list, day: date) -> float | None:
    """A projected path's value on `day` (the last point on or before it)."""
    best = None
    for iso, bal, _ in path:
        if iso <= day.isoformat():
            best = bal
        else:
            break
    return best


def forecast(plan: dict, value: float, today: date, return_pct: float) -> dict:
    """Today's verified balance rolled forward with the plan's contributions."""
    start_year = int(plan["start_year"])
    first_pay = max(today, date(start_year, 1, 1))
    # Contributions already made this plan year don't repeat: the schedule
    # picks up from today at the plan's pace.
    raises = max(0, today.year - start_year) if today.year >= start_year else 0
    contrib = (plan["annual_contribution"] or 0) * (1 + (plan.get("contribution_increase_pct") or 0) / 100) ** raises
    return simulate(value, contrib, return_pct, start=today, frequency=plan.get("frequency", "monthly"),
                    increase_pct=plan.get("contribution_increase_pct") or 0, contribution_start=first_pay,
                    target=plan["goal"])


def _year_end_values(chart: dict | None) -> tuple[dict[int, float], dict[int, float], list]:
    """Last value of each calendar year and the first value seen, from the verified daily series."""
    if not chart or not chart.get("days"):
        return {}, {}, []
    ends, firsts, pts = {}, {}, []
    for iso, val in zip(chart["days"], chart["value"]):
        if val is None:
            continue
        y = int(iso[:4])
        ends[y] = val
        firsts.setdefault(y, val)
        pts.append((iso, val))
    return ends, firsts, pts


def actual_years(plan: dict, chart: dict | None, returns: dict, net_by_year: dict[int, float | None],
                 value_now: float | None, today: date) -> dict[int, dict]:
    """Verified results per calendar year, from the plan's start year to now.

    `chart` is the daily value series (verified ledger history, or the app's
    own daily value log when that's all there is); `returns` the annual
    time-weighted returns, only from verified history."""
    out = {}
    ends, firsts, _ = _year_end_values(chart)
    returns = returns or {}
    for y in range(int(plan["start_year"]), today.year + 1):
        start = ends.get(y - 1, firsts.get(y))
        end = value_now if y == today.year and value_now is not None else ends.get(y)
        net = net_by_year.get(y)
        profit = (end - start - net) if None not in (start, end, net) else None
        ret = returns.get(y) if returns.get(y) is not None else returns.get(str(y))
        out[y] = {"start": start, "end": end, "contributions": net, "profit": profit,
                  "return_pct": ret, "complete": y < today.year}
    return out


def milestones(goal: float, value_now: float | None, chart: dict | None, forecast_path: list,
               recorded: dict | None, today: date) -> list[dict]:
    """Every milestone up to (and one past) the goal, with achieved / estimated dates."""
    amounts = [m for m in MILESTONES if m <= goal]
    if goal not in amounts:
        amounts.append(goal)
    bigger = [m for m in MILESTONES if m > goal]
    amounts += bigger[:1]
    _, _, pts = _year_end_values(chart)
    rec = recorded or {}
    out = []
    for amount in sorted(set(amounts)):
        achieved = next((iso for iso, v in pts if v >= amount), None)
        source = "history" if achieved else None
        if not achieved and str(int(amount)) in rec:
            achieved, source = rec[str(int(amount))], "recorded"
        if not achieved and value_now is not None and value_now >= amount:
            achieved, source = today.isoformat(), "today"
        est = None
        if not achieved:
            est = next((iso for iso, bal, _ in forecast_path if bal >= amount), None)
        progress = min(100.0, (value_now or 0) / amount * 100) if value_now is not None else None
        out.append({"amount": amount, "is_goal": amount == goal, "achieved": achieved, "source": source,
                    "estimate": est, "progress_pct": round(progress, 2) if progress is not None else None,
                    "remaining": round(max(0.0, amount - (value_now or 0)), 2) if value_now is not None else None})
    return out


def scenarios(start_balance: float, annual_contribution: float, *, start: date, years: int,
              frequency: str, increase_pct: float, target: float, contribution_start: date | None = None,
              returns: list[float] | None = None) -> list[dict]:
    """The preset return scenarios (or the given returns) side by side."""
    picks = [(key, label, pct) for key, label, pct in PRESETS] if returns is None else \
            [(f"r{pct:g}", f"{pct:g}%", pct) for pct in returns]
    out = []
    for key, label, pct in picks:
        sim = simulate(start_balance, annual_contribution, pct, start=start, frequency=frequency,
                       increase_pct=increase_pct, contribution_start=contribution_start, years=years, target=target)
        out.append({"key": key, "label": label, "return_pct": pct, "goal_date": sim["goal_date"],
                    "end_balance": sim["end_balance"], "total_contributions": sim["total_contributions"],
                    "growth": sim["growth"],
                    "yearly": [(r["year"], r["end"]) for r in sim["years"]]})
    return out


def years_between(a: date, b_iso: str | None) -> float | None:
    if not b_iso:
        return None
    b = date.fromisoformat(b_iso)
    return round((b - a).days / 365.25, 2)


def build(plan: dict, *, today: date, value_now: float | None, value_source: str,
          history: dict | None, net_by_year: dict[int, float | None], year_targets: dict[int, dict],
          saved_baseline: dict | None, recorded_milestones: dict | None,
          value_log: list[dict] | None = None) -> dict:
    """Everything the Roadmap page shows, from the plan and verified data."""
    base = saved_baseline or baseline(plan)
    rows_by_year = {r["year"]: r for r in base["years"]}
    hist_ok = bool(history and history.get("ok"))
    if hist_ok:
        chart, chart_source = history.get("chart"), "ledger"
    elif value_log:
        chart = {"days": [r["day"] for r in value_log], "value": [r["value"] for r in value_log]}
        chart_source = "snapshots"
    else:
        chart, chart_source = None, None
    returns = (history.get("years") or {}) if hist_ok else {}
    actual = actual_years(plan, chart, returns, net_by_year, value_now, today)
    goal = plan["goal"]
    plan_start = date(int(plan["start_year"]), 1, 1)
    started = today >= plan_start

    span = (history or {}).get("days") or 0
    pace_pct = (history or {}).get("twr_annual_pct") if hist_ok and span >= PACE_MIN_DAYS else None

    have_value = value_now is not None
    fc_plan = forecast(plan, value_now, today, plan["return_pct"]) if have_value else None
    fc_pace = forecast(plan, value_now, today, pace_pct) if have_value and pace_pct is not None else None
    fc_market = forecast(plan, value_now, today, MARKET_AVERAGE_PCT) if have_value else None

    # Where the saved plan says the portfolio should be today.
    expected_now = value_on(base["path"], today) if started else plan["start_balance"]
    variance = (value_now - expected_now) if have_value and expected_now is not None else None

    y = today.year
    target = year_targets.get(y) or {}
    contrib_target = target.get("contribution")
    if contrib_target is None:
        contrib_target = rows_by_year.get(y, {}).get("contributions") if started else None
    return_target = target.get("return_pct", plan["return_pct"])
    this_year = dict(actual.get(y) or {})
    if not this_year:
        # Before the plan starts: still show this year's verified numbers.
        ends, firsts, _ = _year_end_values(chart)
        start_v = ends.get(y - 1, firsts.get(y))
        net = net_by_year.get(y)
        ret = returns.get(y) if returns.get(y) is not None else returns.get(str(y))
        this_year = {"start": start_v, "contributions": net, "return_pct": ret,
                     "profit": (value_now - start_v - net) if None not in (value_now, start_v, net) else None}
    plan_row = rows_by_year.get(y)

    table = []
    last_year = max([*rows_by_year, *(actual or {y: 0})])
    for year in range(int(plan["start_year"]), last_year + 1):
        b = rows_by_year.get(year) or {}
        a = actual.get(year) or {}
        fc_end = None
        if fc_plan and year >= y:
            fc_end = next((r["end"] for r in fc_plan["years"] if r["year"] == year), None)
        table.append({
            "year": year, "start": b.get("start"), "planned_contributions": b.get("contributions"),
            "actual_contributions": a.get("contributions"), "required_profit": b.get("profit"),
            "actual_profit": a.get("profit"), "target_return_pct": b.get("return_pct"),
            "actual_return_pct": a.get("return_pct"), "projected_end": b.get("end"),
            "forecast_end": fc_end, "actual_end": a.get("end"), "actual_start": a.get("start"),
            "variance": (a["end"] - b["end"]) if a.get("end") is not None and b.get("end") is not None
                        and a.get("complete") else None,
            "goal_pct": b.get("goal_pct"), "complete": bool(a.get("complete")), "current": year == y,
        })

    return {
        "plan": plan, "today": today.isoformat(), "started": started, "value": value_now,
        "value_source": value_source, "goal": goal,
        "goal_pct": round(value_now / goal * 100, 2) if have_value else None,
        "remaining": round(max(0.0, goal - value_now), 2) if have_value else None,
        "expected_now": round(expected_now, 2) if expected_now is not None else None,
        "variance": round(variance, 2) if variance is not None else None,
        "status": None if variance is None else ("ahead" if variance >= 0 else "behind"),
        "baseline": {"goal_date": base["goal_date"], "years": base["years"], "path": base["path"],
                     "saved_at": (saved_baseline or {}).get("saved_at")},
        "forecasts": {
            "plan": _fc(fc_plan, today, plan["return_pct"], "Plan return"),
            "pace": _fc(fc_pace, today, pace_pct, "Your measured pace") if fc_pace else
                    {"label": "Your measured pace", "return_pct": None,
                     "reason": "Needs a year of verified history." if hist_ok else "Needs verified account history."},
            "market": _fc(fc_market, today, MARKET_AVERAGE_PCT, "Market average"),
        },
        "this_year": {
            "year": y, "contribution_target": contrib_target, "contributions": this_year.get("contributions"),
            "contribution_pct": (this_year["contributions"] / contrib_target * 100)
                                if this_year.get("contributions") is not None and contrib_target else None,
            "return_target_pct": return_target, "return_pct": this_year.get("return_pct"),
            "required_profit": plan_row.get("profit") if plan_row else None,
            "actual_profit": this_year.get("profit"), "target_end": plan_row.get("end") if plan_row else None,
            "start": this_year.get("start"),
        },
        "table": table,
        "milestones": milestones(goal, value_now, chart, (fc_plan or base)["path"], recorded_milestones, today),
        "actual_path": _monthly(chart), "actual_source": chart_source,
        "mwr_pct": (history or {}).get("mwr_annual_pct") if hist_ok else None,
        "twr_pct": (history or {}).get("twr_annual_pct") if hist_ok else None,
        "history_days": span if hist_ok else 0,
    }


def _monthly(chart: dict | None) -> list:
    """The verified value series thinned to month-ends, for the progression chart."""
    if not chart or not chart.get("days"):
        return []
    out = {}
    for iso, val in zip(chart["days"], chart["value"]):
        if val is not None:
            out[iso[:7]] = (iso, round(val, 2))
    return list(out.values())


def _fc(sim: dict | None, today: date, pct, label) -> dict:
    if not sim:
        return {"label": label, "return_pct": pct, "goal_date": None}
    return {"label": label, "return_pct": pct, "goal_date": sim["goal_date"], "reached": sim["reached"],
            "years_left": years_between(today, sim["goal_date"]), "path": sim["path"],
            "total_contributions": sim["total_contributions"], "growth": sim["growth"]}
