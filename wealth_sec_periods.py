"""Common as-of selection for EDGAR dashboards and comparisons."""
from datetime import date, timedelta
from mcff_policy import day, number
from wealth_financial_contract import BALANCE_METRICS

ANNUAL = {"10-K", "20-F", "40-F"}


def duration(row):
    end, start = day(row.get("period_end")), day(row.get("start"))
    return (end - start).days + 1 if end and start else None


def kind(metric, row):
    if metric in BALANCE_METRICS:
        return "instant"
    days = duration(row) or 0
    if 330 <= days <= 400:
        return "FY"
    if 75 <= days <= 105:
        return "quarter"
    if 160 <= days <= 205 or 245 <= days <= 295:
        return "YTD"
    return "unknown"


def basis(row):
    return tuple(row.get(k) for k in ("tag", "unit", "accounting_basis", "cik",
                                      "share_basis", "split_basis", "security"))


def select_rows(metric, entries, today=None):
    """Keep latest amendments known at the cutoff. Prefer FY on annual filings,
    discrete quarters on interim filings. Never infer quarterly EPS by subtraction.
    """
    cutoff = today or date.today()
    unique = {}
    for r in entries or []:
        end, filed = day(r.get("period_end")), day(r.get("filed"))
        if not end or not filed or not end <= filed <= cutoff or number(r.get("value")) is None:
            continue
        if r.get("start") and (duration(r) or 0) <= 0:
            continue
        key = (basis(r), r.get("start"), r["period_end"])
        rank = (filed, str(r.get("accession") or ""))
        if key not in unique or rank > unique[key][0]:
            unique[key] = rank, dict(r, period_kind=kind(metric, r))
    rows = [item for _, item in unique.values()]
    if metric in {"operating_cash_flow", "capital_expenditures"}:
        for r in list(rows):
            if r["period_kind"] != "YTD":
                continue
            prior = next((p for p in rows if p["period_kind"] in ("YTD", "quarter")
                          and p["start"] == r["start"] and basis(p) == basis(r)
                          and p.get("accession") and r.get("accession") and p["filed"] <= r["filed"]
                          and 75 <= (day(r["period_end"]) - day(p["period_end"])).days <= 105), None)
            if prior:
                rows.append(dict(r, start=(day(prior["period_end"]) + timedelta(days=1)).isoformat(),
                                 value=r["value"] - prior["value"], period_kind="quarter",
                                 transformation="YTD minus preceding YTD", inputs=[r, prior]))

    def rank(r):
        annual = str(r.get("form")).split("/")[0] in ANNUAL
        preferred = "FY" if annual else "quarter"
        return (r["period_end"], r["period_kind"] == preferred, r["period_kind"] != "unknown",
                not r.get("transformation"), r["filed"], -r.get("tag_priority", 0),
                str(r.get("accession")), str(r.get("tag")))
    return sorted(rows, key=rank, reverse=True)


def previous_row(metric, rows):
    if not rows:
        return None
    cur = rows[0]
    for r in rows[1:]:
        if (r["period_end"] == cur["period_end"] or not cur.get("tag") or basis(r) != basis(cur)
                or r["period_kind"] != cur["period_kind"] or r["period_kind"] == "unknown"):
            continue
        if metric == "diluted_eps" and not (cur.get("share_basis") and cur.get("split_basis")):
            continue
        if metric not in BALANCE_METRICS and abs(duration(r) - duration(cur)) > 7:
            continue
        return r
    return None
