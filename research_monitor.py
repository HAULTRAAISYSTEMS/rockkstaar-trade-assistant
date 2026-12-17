"""Review triggers from already fetched SEC submissions. No paid AI or network calls."""
from datetime import date
import re
from urllib.parse import urlsplit

from mcff_policy import day, source_url

VERSION = "5.0.0"
PERIODIC = {"10-K", "10-Q", "20-F", "40-F"}
ITEMS = {"5.02": "Leadership or compensation disclosure",
         "4.02": "Non-reliance disclosure", "4.01": "Auditor change disclosure", "2.06": "Material impairment disclosure",
         "1.02": "Material agreement terminated", "2.04": "Financial obligation disclosure"}


def _sec_url(url, cik):
    if not source_url(url) or not cik:
        return None
    parsed = urlsplit(url)
    match = re.fullmatch(r"/Archives/edgar/data/([0-9]+)/([0-9]{18})/[^/]+", parsed.path)
    if parsed.scheme != "https" or parsed.hostname != "www.sec.gov" or parsed.query or parsed.fragment or not match:
        return None
    if not str(cik).isascii() or not str(cik).isdigit() or int(match[1]) != int(cik):
        return None
    return match[2]


def disclosures(fund, *, today=None, days=92):
    """Return issuer-matched filing categories, not inferred executive changes."""
    today = today or date.today()
    fund = fund or {}
    index = fund.get("filing_signals") or {}
    identity = index.get("issuer_profile") or {}
    if identity.get("source") != "SEC submissions":
        return []
    cik = identity.get("cik")
    expected = (fund.get("reconciliation") or {}).get("cik") or (fund.get("issuer_profile") or {}).get("cik")
    if expected and (not str(expected).isdigit() or not str(cik).isdigit() or int(expected) != int(cik)):
        return []
    docs = {}
    rows = list(index.get("recent_filings") or []) + list(index.get("annual_reports") or [])
    if index.get("latest_financial_report"):
        rows.append(index["latest_financial_report"])
    for r in rows:
        if not isinstance(r, dict) or str(r.get("form")).removesuffix("/A") not in PERIODIC:
            continue
        filed, end = day(r.get("filed")), day(r.get("period_end"))
        accession = _sec_url(r.get("url"), cik)
        if accession and filed and end and end <= filed <= today and (today-filed).days <= days:
            docs[(accession, "periodic")] = {"accession": accession, "filed": filed.isoformat(),
                "period_end": end.isoformat(), "form": r["form"], "category": "periodic",
                "label": "Periodic financial filing", "url": r["url"], "source": "SEC submissions"}
    for r in index.get("signals") or []:
        if not isinstance(r, dict) or r.get("item") not in ITEMS or r.get("form") not in ("8-K","8-K/A"):
            continue
        filed, accession = day(r.get("date")), _sec_url(r.get("url"), cik)
        if accession and filed and 0 <= (today-filed).days <= days:
            docs[(accession,r["item"])] = {"accession":accession, "filed":filed.isoformat(), "form":r["form"],
                "category":r["item"], "label":ITEMS[r["item"]], "url":r["url"], "source":"SEC submissions"}
    return sorted(docs.values(), key=lambda r:(r["filed"],r["accession"],r["category"]))


def publish_recent(conn, ticker, fund, *, today=None):
    """Publish each recent source-backed disclosure once, without spending AI budget."""
    import intel_hub
    n = 0
    for event in disclosures(fund, today=today, days=14):
        n += bool(intel_hub.publish(conn, "filing.verified", ticker,
            f"{ticker}|{event['accession']}|{event['category']}", event))
    return n


def draft_basis(fin, depth):
    """A cached draft cannot silently survive material evidence or rubric changes."""
    from mcff_policy import digest
    from mcff_intelligence import VERSION as RESEARCH_VERSION
    return digest([VERSION, RESEARCH_VERSION, fin.get("basis"), (fin.get("industry_rubric") or {}).get("version"), fin.get("research_context"), depth])
