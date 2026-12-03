"""Business evidence using the existing issuer profile, scorecard and investor notes."""
import re

from intrinsic_value import day, number, ratio


def profile_summary(profile):
    description = " ".join(((profile or {}).get("description") or "").split())
    if not description:
        return None
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", description, maxsplit=2)
    if len(sentences) > 1 and sentences[0].endswith(("Inc.", "Corp.", "Ltd.", "Co.")):
        summary = " ".join(sentences[:2])
    else:
        summary = sentences[0]
    return summary if len(summary) <= 360 else summary[:357].rsplit(" ", 1)[0] + "…"


def annual(fund):
    fund = fund or {}
    rows = fund.get("business_history") or []
    source = "SEC EDGAR annual filings" if rows else "Annual Fundamentals scorecard"
    result = []
    for row in rows:
        cfo, capex = number(row["cfo"]), number(row["capex"])
        fcf = cfo - abs(capex) if cfo is not None and capex is not None else None
        revenue = number(row["revenue"])
        result.append({"date": row["period_end"], "revenue": revenue, "margin": ratio(fcf, revenue),
                       "per_share": ratio(fcf, row["diluted_shares"])})
    if not rows:
        # Old scorecard caches can mix share bases and capex may be a proxy.
        # Show available fiscal-year totals while the long SEC series refreshes.
        for row in fund.get("history") or []:
            revenue, fcf = number(row.get("revenue_num")), number(row.get("fcf_num"))
            result.append({"date": row.get("period_end"), "revenue": revenue, "margin": ratio(fcf, revenue),
                           "per_share": None})
    result = [r for r in result if day(r["date"])]
    for current, prior in zip(result, result[1:]):
        if 330 <= (day(current["date"]) - day(prior["date"])).days <= 400:
            current["change"] = {key: current[key] - prior[key] if current[key] is not None and prior[key] is not None else None
                                 for key in ("revenue", "margin", "per_share")}
    return {"rows": result, "source": source, "currency": fund.get("currency")}


def notes(research, drafts=None):
    research = research or {}
    out = {}
    for key in ("moat", "future"):
        gate = research.get(key) or {}
        out[key] = {field: gate.get(field) if gate.get("origin") == "investor" else None
                    for field in ("evidence", "risks")}
        draft = (drafts or {}).get(key) or {}
        out[key]["observations"] = [signal["text"] for signal in draft.get("signals", [])[:2]]
    return out
