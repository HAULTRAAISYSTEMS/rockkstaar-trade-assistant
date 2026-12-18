"""Period-aware research context and source-matched, non-authoritative AI criteria.

No external fetching or trading: a located document is not proof of a claim.
Only the existing investor review policy can authorize a qualitative gate.
"""
from datetime import date
from urllib.parse import urlsplit
import re

from mcff_policy import day, number, source_url
from research_monitor import _sec_url

VERSION = "2.1.7"
CRITERIA = {
    "moat": {
        "pricing": "Pricing power and switching costs",
        "advantage": "Network, scale, IP or distribution advantage",
        "durability": "Competitive durability and customer concentration",
        "economics": "Evidence of sustainable returns versus peers",
    },
    "ceo": {
        "execution": "Named CEO, tenure, execution against stated commitments",
        "ownership": "Documented ownership, incentives and shareholder alignment",
        "allocation": "Capital allocation outcomes: investment, M&A, buybacks and debt",
        "governance": "Governance, succession and accountability",
    },
    "future": {
        "demand": "Structural end-market demand and customer need over 10–20 years",
        "position": "Competitive position, adoption and product relevance",
        "economics": "Ability to monetize demand sustainably",
        "resilience": "Base, upside and downside scenarios; disruption and concentration",
    },
}
MARGINS = ("gross_margin", "operating_margin", "net_margin")
ANNUAL = {"10-K", "20-F", "40-F"}
FORMS = ANNUAL | {"10-Q", "6-K", "8-K", "DEF 14A", "DEFA14A"}


def documents(fund, today=None):
    """Issuer-matched filing index entries, not claims that the documents were read."""
    today = today or date.today()
    index = fund.get("filing_signals") or {}
    identity = index.get("issuer_profile") or {}
    cik = identity.get("cik")
    expected = (fund.get("reconciliation") or {}).get("cik") or (fund.get("issuer_profile") or {}).get("cik")
    if identity.get("source") != "SEC submissions" or not str(cik).isdigit():
        return []
    if expected and (not str(expected).isdigit() or int(expected) != int(cik)):
        return []
    rows = [*(index.get("annual_reports") or []), *(index.get("recent_filings") or []),
            *(index.get("governance_reports") or []), index.get("latest_financial_report") or {}]
    docs = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        filed, form = day(r.get("filed")), str(r.get("form") or "").removesuffix("/A")
        url = r.get("url")
        if not filed or not 0 <= (today - filed).days <= 550 or form not in FORMS or not _sec_url(url, cik):
            continue
        end = day(r.get("period_end"))
        if end and end > filed:
            continue
        docs[url] = {"label": f"{r['form']} filed {filed.isoformat()}", "url": url,
                     "form": form, "filed": filed.isoformat(),
                     "period_end": end.isoformat() if end else None, "status": "issuer_filing_index"}
    # Keep a proxy and an annual report, even when many recent 8-Ks exist.
    return sorted(docs.values(), key=lambda d: (d["form"] in ANNUAL | {"DEF 14A"}, d["filed"]), reverse=True)[:10]


def metric_context(fund):
    """Compare explicitly dated FY ratios with the separately labeled scorecard.
    A different end date or measurement basis is not a numerical conflict.
    """
    import mcff_periods
    history = mcff_periods.annual_rows(fund)
    latest = history[0] if history else {}
    rows = {r.get("key"): r for s in fund.get("sections") or [] for r in s.get("rows") or []}
    out = []
    vendor = fund.get("ttm_margins") or {}
    for key in MARGINS:
        row = rows.get(key) or {}
        meta = row.get("metadata") or {}
        annual = number(latest.get(key + "_num")) if not latest.get("margins_are_ttm") else None
        annual_end = latest.get("period_end") if day(latest.get("period_end")) else None
        score_end = meta.get("period_end") if day(meta.get("period_end")) else None
        text = row.get("value")
        val = number(text[:-1]) if isinstance(text, str) and text.endswith("%") else None
        if annual is None or val is None:
            continue
        annual_pct = round(annual * 100, 2)
        kind = meta.get("period_kind")
        if not annual_end or not score_end or kind not in ("FY", "TTM", "quarter"):
            relation = "period_unresolved"
        elif kind != "FY" or annual_end != score_end:
            relation = "different_periods"
        elif abs(annual_pct - val) <= .11:
            relation = "consistent_display"
        else:
            relation = "same_period_difference_review"
        supplemental = vendor.get(key)
        vendor_note = ({"value": supplemental, "period_end": vendor.get("period_end"),
                        "used_in_scorecard": key.removesuffix("_margin") in (vendor.get("used_in_scorecard") or [])}
                       if isinstance(supplemental, str) and supplemental.endswith("%") else None)
        out.append({"metric": key, "annual_pct": annual_pct, "annual_end": annual_end,
                    "vendor_ttm": vendor_note,
                    "scorecard_pct": val, "scorecard_end": score_end, "scorecard_kind": kind,
                    "scorecard_status": meta.get("evidence_status") or "unknown",
                    "scorecard_provider": meta.get("provider") or meta.get("source_endpoint"),
                    "relation": relation})
    return out


def context(fund, today=None):
    docs = documents(fund, today=today)
    cik = (fund.get("reconciliation") or {}).get("cik") or (fund.get("issuer_profile") or {}).get("cik")
    if not cik and docs:
        cik = urlsplit(docs[0]["url"]).path.split("/")[4]
    return {"version": VERSION, "criterion_contract": 3, "issuer_symbol": fund.get("ticker"),
            "industry_kind": (fund.get("industry_rubric") or {}).get("kind"),
            "annual_statement": fund.get("annual_statement"),
            "issuer_profile": fund.get("issuer_profile"),
            "issuer_cik": str(cik) if str(cik).isdigit() else None,
            "period_comparisons": metric_context(fund), "documents": docs,
            "review_documents": {g: suggested(g, {"documents": docs}) for g in CRITERIA}}


def suggested(gate, ctx):
    d = (ctx or {}).get("documents") or []
    forms = {"ceo": {"DEF 14A", "DEFA14A", "8-K"}, "moat": ANNUAL, "future": ANNUAL | {"10-Q", "6-K"}}[gate]
    return sorted(d, key=lambda x: (2 if gate == "ceo" and x.get("form") == "DEF 14A" else int(x.get("form") in forms), x.get("filed") or ""), reverse=True)[:4]


def research_score(gate, raw, retrieved, ctx=None):
    """Require gate-specific exact URLs from actual search results. Never label
    a model assertion verified merely because its URL exists. Four equally
    weighted criteria, each scored 0–2.5; missing criteria are not zeros.
    """
    spec = CRITERIA[gate]
    ctx = ctx or {}
    cik = ctx.get("issuer_cik")
    def allowed(s):
        if not source_url(s.get("url")):
            return False
        u = urlsplit(s["url"])
        if u.hostname in ("sec.gov", "www.sec.gov", "data.sec.gov") and cik:
            # An SEC document about another issuer cannot support this issuer's grade.
            match = re.match(r"/Archives/edgar/data/([0-9]+)/", u.path, re.I)
            if match and int(match[1]) != int(cik):
                return False
        return True
    found = {s["url"]: s for s in retrieved if allowed(s)}
    all_found = {s["url"]: s for s in retrieved if source_url(s.get("url"))}
    current_contract = ctx.get("criterion_contract") in (2, 3)
    computed_contract = ctx.get("criterion_contract") == 3
    from mcff_claim_requirements import peer_comparison, ceo_identity
    indexed = {d["url"]: d for d in ctx.get("documents") or [] if isinstance(d, dict) and d.get("url")}
    supplied = raw.get("criteria")
    supplied = supplied if isinstance(supplied, list) else []
    groups = {}
    for item in supplied:
        if isinstance(item, dict) and item.get("key") in spec:
            groups.setdefault(item["key"], []).append(item)
    criteria, selected = [], {}
    for key, label in spec.items():
        matches = groups.get(key, [])
        r = matches[0] if len(matches) == 1 else {}
        claim = r.get("claim")
        claim = claim.strip()[:700] if isinstance(claim, str) else ""
        urls = r.get("source_urls")
        urls = list(dict.fromkeys(u for u in urls if isinstance(u, str) and u in found))[:3] if isinstance(urls, list) else []
        detail = None
        gap = None
        computed = None
        if computed_contract and gate == "moat" and key == "economics":
            computed = ctx.get("peer_financials") or {}
            if computed.get("available") and not computed.get("context_only"):
                subject = computed["subject"]
                primary = [subject, *computed["peers"]]
                sources = [*primary, *(s for p in primary for s in p.get("additional_sources", []))]
                urls = [p["url"] for p in sources]
                for p in sources:
                    all_found[p["url"]] = {"url": p["url"], "label": p["label"]}
                claim = (f"Computed three-year {computed['metric'].replace('_', ' ')}: "
                         f"{subject['average_pct']}% versus named peer sample median "
                         f"{computed['sample_median_pct']}% ({computed['spread_pp']:+} percentage points).")
                r = {**r, "source_date": subject["filed"]}
            else:
                gap = computed.get("reason") or "Independent annual peer research is required."
                if computed.get("context_only"):
                    claim = ""
        elif current_contract and gate == "moat" and key == "economics":
            detail = peer_comparison(r, ctx.get("issuer_symbol"), all_found, found)
            if (detail and detail["issuer_url"] in urls
                    and isinstance(r.get("source_urls"), list) and detail["peer_url"] in r["source_urls"]):
                urls = [detail["issuer_url"], detail["peer_url"]]
            else:
                detail = None
                gap = "Comparable multi-year issuer and peer returns, with two retrieved source URLs, needed."
        if current_contract and gate == "ceo" and key == "execution" and not ceo_identity(r, claim):
            gap = "CEO name and dated tenure must appear in the execution evidence."
        points = number(r.get("points"))
        dated = day(r.get("source_date"))
        indexed_date = (indexed.get(urls[0]) or {}).get("filed") if urls else None
        date_status = ("matches_issuer_filing_date" if indexed_date and dated and indexed_date == dated.isoformat()
                       else "date_mismatch" if indexed_date else "model_reported_date")
        valid = bool(not gap and claim and len(claim.split()) >= 4 and urls and dated and dated <= date.today()
                     and date_status != "date_mismatch" and points is not None and 0 <= points <= 2.5
                     and (points * 2).is_integer())
        if computed and computed.get("available") and not computed.get("context_only"):
            date_status = "computed_filing_dates"
        if valid:
            for u in urls:
                selected[u] = all_found[u]
        criteria.append({"key": key, "label": label, "claim": claim, "points": points if valid else None,
                         "sources": [all_found[u] for u in urls] if valid else [],
                         **({"peer_comparison": detail} if valid and detail else {}),
                         **({"computed_peer": computed} if computed else {}),
                         **({"evidence_gap": gap} if gap else {}),
                         "source_date": dated.isoformat() if dated else None, "date_status": date_status,
                         "status": "source_matched_not_verified" if valid else "insufficient_evidence"})
    covered = sum(c["points"] is not None for c in criteria)
    return {"research_version": VERSION, "criteria": criteria, "criteria_covered": covered,
            "criteria_score": round(sum(c["points"] for c in criteria), 2) if covered == len(spec) else None,
            "sources": list(selected.values()), "review_documents": suggested(gate, ctx),
            "source_status": "source_matched" if covered else "unverified_draft"}


def attach(gate, draft, raw, retrieved, ctx=None):
    detail = research_score(gate, raw, retrieved, ctx)
    result = {**draft, **detail}
    if detail["criteria_score"] is not None:
        # Keep the UI half-point granularity and do not exceed medium.
        result["score"] = round(detail["criteria_score"] * 2) / 2
    result["confidence"] = "medium" if detail["criteria_score"] is not None and draft.get("confidence") in ("medium", "high") else "low"
    return result
