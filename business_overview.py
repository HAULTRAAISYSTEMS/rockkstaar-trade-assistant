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
                       "per_share": ratio(fcf, row["diluted_shares"]), "shares": number(row.get("diluted_shares"))})
    if not rows:
        # Old scorecard caches can mix share bases and capex may be a proxy.
        # Show available fiscal-year totals while the long SEC series refreshes.
        for row in fund.get("history") or []:
            revenue, fcf = number(row.get("revenue_num")), number(row.get("fcf_num"))
            result.append({"date": row.get("period_end"), "revenue": revenue, "margin": ratio(fcf, revenue),
                           "per_share": None, "shares": None})
    result = [r for r in result if day(r["date"])]
    ttm = fund.get("business_ttm") if rows else None
    for current, prior in zip(result, result[1:]):
        if 330 <= (day(current["date"]) - day(prior["date"])).days <= 400:
            current["change"] = {key: current.get(key) - prior.get(key) if current.get(key) is not None and prior.get(key) is not None else None
                                 for key in ("revenue", "margin", "per_share", "shares")}
    earliest = result[-1]["date"][:4] if result else None
    if ttm and result and day(ttm.get("period_end")) and day(ttm["period_end"]) > day(result[0]["date"]):
        cfo, capex = number(ttm.get("cfo")), number(ttm.get("capex"))
        fcf = cfo - abs(capex) if cfo is not None and capex is not None else None
        revenue = number(ttm.get("revenue"))
        end = day(ttm["period_end"])
        result.insert(0, {"date": ttm["period_end"], "ttm": True,
                          "label": f"TTM · {end.strftime('%b %Y')}",
                          "note": (f"Trailing twelve months to {end.strftime('%b %d, %Y')} from the latest 10-Q — "
                                   "this fiscal year isn't over, so it has no 10-K yet."),
                          "revenue": revenue, "margin": ratio(fcf, revenue),
                          "per_share": ratio(fcf, number(ttm.get("diluted_shares"))),
                          "shares": number(ttm.get("diluted_shares"))})
    return {"rows": result, "source": source, "currency": fund.get("currency"), "earliest": earliest}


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
