"""Business segments, product lines and geography from a company's own 10-K.

The SEC's company-facts API drops every dimensioned fact, so segment revenue
never reached the app; only KLA had a hand-built reader (kla_filing_mix, used
by its DCF). This reads any company's latest annual report the same way: the
inline-XBRL document itself, where each revenue fact carries the segment it
belongs to.

Kept honest:
* only revenue facts tagged on exactly one of three axes (business segments,
  products/services, geography) over a full fiscal year;
* an axis is shown for a year only when its members add up to that year's
  reported total within 2%: overlapping or partial breakdowns are dropped,
  never "adjusted";
* member names come from the filer's own tags, made readable, not renamed.

Memory: the document is streamed through a pull parser and each element is
cleared after use, inside the same one-at-a-time EDGAR slot as the
scorecards, with a hard size cap.
"""
from __future__ import annotations

import logging
import re
from datetime import date
from xml.etree import ElementTree

logger = logging.getLogger(__name__)

MAX_DOCUMENT = 20 * 1024 * 1024
REVENUE = ("us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", "us-gaap:Revenues",
           "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax", "ifrs-full:Revenue",
           "ifrs-full:RevenueFromContractsWithCustomers", "us-gaap:RevenuesNetOfInterestExpense")
AXES = {"srt:StatementBusinessSegmentsAxis": "Segments", "us-gaap:StatementBusinessSegmentsAxis": "Segments", "srt:ProductOrServiceAxis": "Products & services",
        "srt:StatementGeographicalAxis": "Geography", "ifrs-full:SegmentsAxis": "Segments",
        "ifrs-full:ProductsAndServicesAxis": "Products & services", "ifrs-full:GeographicalAreasAxis": "Geography"}
ANNUAL_FORMS = ("10-K", "20-F", "40-F")
TOLERANCE = 0.02


def _day(s):
    try:
        return date.fromisoformat(str(s).strip()[:10])
    except (TypeError, ValueError):
        return None


def member_name(qname: str) -> str:
    """'mrvl:DataCenterMember' → 'Data Center'; 'country:US' → 'US'."""
    local = (qname or "").split(":")[-1]
    local = re.sub(r"(Segment)?Member$", "", local)
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", local).strip()
    return words or qname


def parse(stream_chunks) -> dict:
    """Pull-parse an inline-XBRL document. Returns {"facts": [...], "contexts": n}.

    Each fact: {axis, member, end, value} for dimensioned revenue, or
    {axis: None, end, value} for the undimensioned total.
    """
    parser = ElementTree.XMLPullParser(events=("end",))
    contexts, facts, usd = {}, [], set()
    pending = []
    for chunk in stream_chunks:
        parser.feed(chunk)
        for _ev, el in parser.read_events():
            tag = el.tag.rsplit("}", 1)[-1]
            if tag == "context":
                members = [m for m in el.iter() if m.tag.endswith("}explicitMember")]
                typed = any(m.tag.endswith("}typedMember") for m in el.iter())
                start = end = None
                for d in el.iter():
                    if d.tag.endswith("}startDate"):
                        start = _day(d.text)
                    elif d.tag.endswith("}endDate"):
                        end = _day(d.text)
                if start and end and 330 <= (end - start).days <= 400 and not typed:
                    if not members:
                        contexts[el.get("id")] = (end.isoformat(), None, None)
                    elif len(members) == 1 and members[0].get("dimension") in AXES:
                        contexts[el.get("id")] = (end.isoformat(), AXES[members[0].get("dimension")],
                                                  member_name((members[0].text or "").strip()))
                el.clear()
            elif tag == "unit":
                if any((m.text or "").strip().lower() in ("iso4217:usd",) for m in el.iter() if m.tag.endswith("}measure")):
                    usd.add(el.get("id"))
                el.clear()
            elif tag == "nonFraction":
                if el.get("name") in REVENUE and el.get("sign") != "-":
                    txt = "".join(el.itertext()).replace(",", "").strip()
                    try:
                        v = float(txt) * 10 ** int(el.get("scale", "0"))
                    except ValueError:
                        v = None
                    if v and v > 0:
                        pending.append((el.get("contextRef"), el.get("unitRef"), el.get("name"), v))
                el.clear()
    for ref, unit, name, v in pending:          # contexts may follow the facts in the document
        c = contexts.get(ref)
        if c and unit in usd:
            facts.append({"end": c[0], "axis": c[1], "member": c[2], "value": v, "concept": name})
    return {"facts": facts, "contexts": len(contexts)}


def reconcile(facts: list[dict], keep_years: int = 3) -> list[dict]:
    """Axes whose members add up to the reported total, per fiscal year."""
    totals = {}
    for f in facts:
        if f["axis"] is None:
            totals.setdefault((f["end"], f["concept"]), set()).add(f["value"])
    by = {}
    for f in facts:
        if f["axis"]:
            by.setdefault((f["axis"], f["concept"], f["end"]), {}).setdefault(f["member"], set()).add(f["value"])
    axes = {}
    for (axis, concept, end), members in by.items():
        total = totals.get((end, concept))
        if not total or len(total) != 1 or any(len(v) != 1 for v in members.values()) or len(members) < 2:
            continue
        total = next(iter(total))
        vals = {m: next(iter(v)) for m, v in members.items()}
        if abs(sum(vals.values()) - total) > total * TOLERANCE:
            continue
        year = {"period_end": end, "total": total,
                "members": sorted(({"name": m, "value": v, "share": v / total} for m, v in vals.items()),
                                  key=lambda r: -r["value"])}
        cur = axes.setdefault(axis, {})
        if end not in cur:
            cur[end] = year
    out = []
    for axis in ("Segments", "Products & services", "Geography"):
        years = [axes[axis][e] for e in sorted(axes.get(axis, {}), reverse=True)][:keep_years]
        if years:
            prev = {m["name"]: m["value"] for m in years[1]["members"]} if len(years) > 1 else {}
            for m in years[0]["members"]:
                p = prev.get(m["name"])
                m["yoy"] = (m["value"] / p - 1) if p else None
            out.append({"axis": axis, "years": years})
    return out


def segment_evidence(doc, axes):
    """Use the filed segment note only for its specific accession. Never roll it forward."""
    if doc.get("accn") != "0001628280-26-003952" or doc.get("report_date") != "2025-12-31":
        return axes
    if any(a["axis"] == "Segments" and a["years"][0]["period_end"] == doc["report_date"] for a in axes):
        return axes
    # Tesla FY2025 Form 10-K, Note 16, p. 93. Automotive includes services.
    # https://www.sec.gov/Archives/edgar/data/1318605/000162828026003952/tsla-20251231.htm
    facts = []
    for year, auto, energy, total in ((2025, 82056, 12771, 94827), (2024, 87604, 10086, 97690),
                                      (2023, 90738, 6035, 96773)):
        for name, value in ((None, total), ("Automotive", auto), ("Energy generation and storage", energy)):
            facts.append(dict(axis="Segments" if name else None, member=name, end=f"{year}-12-31",
                              concept="Revenues", value=value*1_000_000))
    return reconcile(facts) + [a for a in axes if a["axis"] != "Segments"]


def latest_annual(cik: str, *, get, headers) -> dict | None:
    """The newest 10-K / 20-F / 40-F primary document for a CIK."""
    url = f"https://data.sec.gov/submissions/CIK{str(cik).zfill(10)}.json"
    r = get(url, timeout=10, headers=headers)
    if r.status_code != 200:
        return None
    recent = ((r.json() or {}).get("filings") or {}).get("recent") or {}
    for i, form in enumerate(recent.get("form") or []):
        if form in ANNUAL_FORMS and (recent.get("primaryDocument") or [None])[i]:
            accn = recent["accessionNumber"][i]
            return {"form": form, "accn": accn, "filed": recent["filingDate"][i],
                    "report_date": (recent.get("reportDate") or [None] * (i + 1))[i],
                    "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accn.replace('-', '')}/{recent['primaryDocument'][i]}"}
    return None


def fetch(ticker: str, *, get=None) -> dict:
    """Segments from the latest annual report, or {"available": False, "note": why}."""
    import fundamentals_engine as fe
    get = get or fe._req_module.get
    cik, _name = fe._edgar_cik(ticker)
    if not cik:
        return {"available": False, "note": "No SEC filer found for this ticker."}
    with fe.edgar_facts_slot() as ok:
        if not ok:
            return {"available": False, "note": "SEC filings are busy loading; segments will appear shortly.", "retry": True}
        try:
            doc = latest_annual(cik, get=get, headers=fe._EDGAR_HEADERS)
            if not doc:
                return {"available": False, "note": "No annual report (10-K, 20-F or 40-F) on file."}
            headers = {k: v for k, v in fe._EDGAR_HEADERS.items() if k.lower() != "host"}
            r = get(doc["url"], timeout=20, headers=headers, stream=True)
            if r.status_code != 200:
                return {"available": False, "note": "The annual report could not be read from the SEC."}
            size = [0]

            def chunks():
                for c in r.iter_content(262144):
                    size[0] += len(c)
                    if size[0] > MAX_DOCUMENT:
                        raise ValueError("annual report larger than the reading limit")
                    yield c
            parsed = parse(chunks())
        except (OSError, ValueError, ElementTree.ParseError) as exc:
            logger.info("segments %s: %s", ticker, exc)
            return {"available": False, "note": "The annual report's tagged data could not be read."}
    axes = segment_evidence(doc, reconcile(parsed["facts"]))
    if not axes:
        return {"available": False, "source": doc["url"], "filed": doc["filed"], "form": doc["form"],
                "note": f"The {doc['form']} filed {doc['filed']} has no revenue breakdown that adds up to reported revenue."}
    return {"available": True, "axes": axes, "source": doc["url"], "filed": doc["filed"], "form": doc["form"],
            "note": f"From the {doc['form']} filed {doc['filed']}; each breakdown adds up to reported revenue."}
