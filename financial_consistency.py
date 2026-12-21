"""Shared same-period financial evidence checks. No external data or guessed inputs."""
from datetime import date
from math import isfinite

VERSION = 1
TOLERANCE = .02
FIELDS = {
    "revenue": ("revenue_num", "revenue"),
    "net_income": ("net_income_num", "net_income"),
    "operating_cash_flow": ("cfo_num", "cfo"),
    "capital_expenditures": ("capex_num", "capex"),
    "operating_income": (None, "operating_income"),
    "gross_profit": (None, "gross_profit"),
}
QUARTER_FIELDS = {"revenue": "revenue", "net_income": "net_income",
                  "operating_cash_flow": "cfo", "capital_expenditures": "capex",
                  "operating_income": "operating_income"}


def num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x) else None


def day(x):
    try:
        return date.fromisoformat(x)
    except (TypeError, ValueError):
        return None


def differs(a, b):
    return abs(a-b) > TOLERANCE * max(abs(a), abs(b))


def _value(value, key):
    n = num(value)
    return abs(n) if n is not None and key == "capital_expenditures" else n


def _rows(rows):
    return {r["period_end"]: r for r in rows or [] if isinstance(r, dict) and day(r.get("period_end"))}


def _usable(check, fund, key, end):
    """Historical stale annual facts are still valid historical comparisons."""
    s = check.get("selected") or {}
    report = fund.get("reconciliation") or {}
    if (check.get("status") not in ("VERIFIED", "DERIVED", "STALE")
            or s.get("security") != fund.get("ticker")
            or s.get("metric") != key or s.get("period_end") != end
            or s.get("period_kind") != "FY" or s.get("reporting_currency") != fund.get("currency")
            or s.get("statement_symbol") != report.get("statement_symbol")
            or not report.get("cik") or s.get("cik") != report.get("cik")
            or s.get("unit") != fund.get("currency")
            or s.get("accounting_basis") not in ("US-GAAP", "IFRS") or s.get("adjustment") != "reported"
            or not s.get("accession") or not day(s.get("period_start"))):
        return None
    if not 330 <= (day(end) - day(s["period_start"])).days <= 400:
        return None
    return _value(s.get("value"), key)


def audit(fund, tail=None):
    """Compare the scorecard, extended FY history and an exactly matching FY-ending
    SEC trailing window. A different end date is not a discrepancy.
    """
    fund = fund or {}
    report = fund.get("reconciliation") or {}
    result = {"version": VERSION, "status": "not_assessed", "checked": 0, "issues": [], "blocking": []}
    if not report:
        return result
    if report.get("version") != 2 or report.get("security") != fund.get("ticker"):
        result.update(status="review", blocking=["Invalid financial reconciliation identity or version"])
        return result
    short, long = _rows(fund.get("history")), _rows(fund.get("business_history"))
    metrics = report.get("metrics") or {}
    ends = sorted(set(short) | set(long) | {e for e in fund.get("fiscal_period_ends") or [] if day(e)}, reverse=True)
    recent = set(ends[:3])
    def add(key, end, reason, left=None, right=None, chart_start=None):
        item = {"metric":key, "period_end":end, "reason":reason, "left":left, "right":right}
        if chart_start:
            # The quarterly dots are a display-only series built from 10-Q facts. When they do not
            # add up to the filed year, the dots are withheld; the annual figure was checked against
            # the 10-K itself and stays in force, so the grade and valuation are not blocked by it.
            item.update(scope="quarterly_chart", start=chart_start)
            result["issues"].append(item)
            return
        result["issues"].append(item)
        if end in recent:
            result["blocking"].append(f"{key.replace('_', ' ')} · {end}: {reason}")
    for end in ends:
        for key, (sk, lk) in FIELDS.items():
            check = metrics.get(f"{key}@{end}") or {}
            if check.get("status") == "CONFLICTING":
                add(key, end, "Conflicting filing observations")
                continue
            verified = _usable(check, fund, key, end)
            if verified is None:
                continue
            for label, row, field in (("scorecard", short.get(end, {}), sk), ("extended annual history", long.get(end, {}), lk)):
                value = _value(row.get(field), key)
                if value is not None:
                    result["checked"] += 1
                    if differs(value, verified):
                        add(key, end, f"{label} differs from the selected annual filing", value, verified)
            # The SEC-derived Report Card quarterly chart is a separate path.
            if key in ("revenue", "net_income") and fund.get("business_history"):
                quarters = (fund.get("quarterly") or {}).get(key) or []
                start = day(check["selected"]["period_start"])
                window = sorted((r for r in quarters if isinstance(r, dict) and day(r.get("end"))
                                 and start < day(r["end"]) <= day(end)), key=lambda r: r["end"])
                dates = [day(r["end"]) for r in window]
                if (len(dates) == 4 and dates[-1] == day(end)
                        and 70 <= (dates[0]-start).days <= 115
                        and all(70 <= (b-a).days <= 115 for a,b in zip(dates, dates[1:]))):
                    values = [_value(r.get("val"), key) for r in window]
                    if all(v is not None for v in values):
                        result["checked"] += 1
                        if differs(sum(values), verified):
                            add(key, end, "Quarterly chart differs from the same fiscal-year filing", sum(values), verified,
                                chart_start=check["selected"]["period_start"])
            # Compare only a consecutive, filed trailing year ending on this
            # fiscal year; an interim TTM ending later is a different observation.
            if key in QUARTER_FIELDS and tail and len(tail) == 4 and tail[-1].get("period_end") == end:
                dates = [day(r.get("period_end")) for r in tail]
                start = day(check["selected"]["period_start"])
                if (all(dates) and all(70 <= (b-a).days <= 115 for a,b in zip(dates, dates[1:]))
                        and 70 <= (dates[0]-start).days <= 115
                        and all(r.get("source") == "SEC XBRL" and r.get("currency") == fund.get("currency") and r.get("url") for r in tail)):
                    values = [_value(r.get(QUARTER_FIELDS[key]), key) for r in tail]
                    if all(v is not None for v in values):
                        result["checked"] += 1
                        total = sum(values)
                        if differs(total, verified):
                            add(key, end, "Filed trailing quarters differ from the same fiscal-year filing", total, verified)
    result["blocking"] = list(dict.fromkeys(result["blocking"]))
    result["chart_withheld"] = [i for i in result["issues"] if i.get("scope") == "quarterly_chart"]
    firm = [i for i in result["issues"] if i.get("scope") != "quarterly_chart"]
    result["status"] = "review" if firm or result["blocking"] else "consistent" if result["checked"] else "not_assessed"
    return result


def masked(fund, consistency=None):
    """Return a research copy with disputed annual fields withheld, never zero-filled.
    Quarterly dots that do not add up to the filed year are dropped for that year only."""
    fund = fund or {}
    a = consistency if consistency is not None else audit(fund)
    bad = {(r["period_end"], r["metric"]) for r in a["issues"] if r.get("scope") != "quarterly_chart"}
    chart = [r for r in a["issues"] if r.get("scope") == "quarterly_chart"]
    if not bad and not chart:
        return fund
    out = dict(fund)
    if chart and isinstance(fund.get("quarterly"), dict):
        quarterly = {}
        for key, rows in fund["quarterly"].items():
            spans = [(day(r["start"]), day(r["period_end"])) for r in chart if r["metric"] == key]
            quarterly[key] = [q for q in rows if not any(
                lo and hi and day(q.get("end")) and lo < day(q["end"]) <= hi for lo, hi in spans)] if isinstance(rows, list) else rows
        out["quarterly"] = quarterly
    for name, index in (("history", 0), ("business_history", 1)):
        if not bad:
            break
        rows = []
        for row in fund.get(name) or []:
            if not isinstance(row, dict):
                continue
            r = dict(row)
            end = r.get("period_end")
            for key, fields in FIELDS.items():
                if (end, key) not in bad:
                    continue
                field = fields[index]
                if field:
                    r[field] = None
                if index == 0:
                    if key in ("operating_cash_flow", "capital_expenditures"):
                        r["fcf_num"] = None
                    if key in ("revenue", "gross_profit"):
                        r["gross_margin_num"] = None
                    if key in ("revenue", "net_income"):
                        r["net_margin_num"] = None
                    if key in ("revenue", "operating_income"):
                        r["operating_margin_num"] = None
                    if key == "net_income":
                        r["eps_num"] = None
            rows.append(r)
        out[name] = rows
    return out


def note(assessment):
    if assessment.get("blocking"):
        return "Financial reconciliation needs review: " + "; ".join(assessment["blocking"][:4]) + "."
    return None


def chart_note(assessment):
    """Plain-language line for quarterly dots that were hidden (display only)."""
    hidden = (assessment or {}).get("chart_withheld") or []
    if not hidden:
        return None
    parts = [f"{h['metric'].replace('_', ' ')} for the year ended {h['period_end']}" for h in hidden[:3]]
    return ("Quarterly dots hidden for " + "; ".join(parts) + ": the four quarters did not add up to the annual "
            "filing. The annual figures were checked against the filing itself and are unaffected.")
