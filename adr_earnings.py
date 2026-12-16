"""TSMC reports diluted USD earnings per ADR in the earnings exhibits of its 6-Ks.

Keep this display-only comparison separate from intrinsic models and targets.
"""
from datetime import date, datetime, timezone
import logging
import re

import intel_hub as hub
import intrinsic_value as iv
from valuation_filing import _FilingText, archive_document

logger = logging.getLogger(__name__)
SUBMISSIONS = "https://data.sec.gov/submissions/CIK0001046179.json"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/1046179/"
QUARTERS = ("first", "second", "third", "fourth")
ENDINGS = ("03-31", "06-30", "09-30", "12-31")
KEY = "adr:TSM"


def extract(content, end):
    parser = _FilingText()
    parser.feed(content.decode("utf-8", errors="replace"))
    text = " ".join(" ".join(parser.parts).split())
    if "NYSE: TSM)" not in text:
        return None
    quarter = QUARTERS[end.month // 3 - 1]
    values = re.findall(
        r"diluted earnings per share of NT\$[\d,.]+\s*\(US\$(\d+\.\d+) per ADR unit\)"
        rf" for the {quarter} quarter ended {end:%B %d, %Y}\.", text, re.I)
    return iv.positive(values[0]) if len(values) == 1 else None


def load_reports(*, get, headers, today):
    with get(SUBMISSIONS, headers=headers, timeout=6, allow_redirects=False) as response:
        if response.status_code != 200:
            return []
        recent = response.json()["filings"]["recent"]
    reports = []
    for form, acc, doc, filed in zip(*(recent[k] for k in
                                       ("form", "accessionNumber", "primaryDocument", "filingDate"))):
        if (form != "6-K" or not re.fullmatch(r"0001046179-\d{2}-\d{6}", acc)
                or not re.fullmatch(r"tsm-\d{8}x6k\.htm", doc) or not iv.recent(filed, today, 510)):
            continue
        base = ARCHIVE + acc.replace("-", "") + "/"
        primary = archive_document(base + doc, get=get, headers=headers)
        links = set(re.findall(r'href="(a[1-4]q\d\de[\w-]*\.htm)"', primary.decode("utf-8", "replace"), re.I))
        if len(links) != 1:
            return []
        link = links.pop()
        end = date.fromisoformat("20" + link[3:5] + "-" + ENDINGS[int(link[1])-1])
        if not iv.recent(end, iv.day(filed), 90):
            return []
        eps = extract(archive_document(base + link, get=get, headers=headers), end)
        if not eps:
            return []
        reports.append(dict(period_end=end.isoformat(), filed=filed, eps=eps, url=base + link))
        if len(reports) == 4:
            break
    return reports


def comparison(rows, today, bars=None):
    ends = [iv.day(r.get("period_end")) for r in rows]
    amounts = [iv.positive(r.get("eps")) for r in rows]
    if (len(rows) != 4 or not all(ends) or not all(amounts) or not iv.recent(ends[0], today, 135)
            or not all(89 <= (a-b).days <= 92 for a, b in zip(ends, ends[1:]))):
        return None
    for event in (bars or {}).get("splits") or []:
        ts = iv.positive(event.get("date"))
        if not ts or ts > 4_000_000_000 or datetime.fromtimestamp(ts, timezone.utc).date() >= ends[-1]:
            return None
    eps = round(sum(amounts), 4)
    return {"eps": eps, "period_end": rows[0]["period_end"], "reports": rows,
            "cases": [{"multiple": pe, "value": round(eps * pe, 2)} for pe in (15, 20, 25)]}


def refresh():
    import fundamentals_engine as fe
    today = hub._now().date()
    try:
        rows = load_reports(get=fe._req_module.get, headers=fe._EDGAR_HEADERS, today=today)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.info("TSM earnings unavailable (%s)", type(exc).__name__)
        rows = []
    conn, _ = hub._conn()
    try:
        valid = comparison(rows, today)
        if not valid:
            last = hub.get_snapshot(conn, "TSM", "adr_eps", "latest")
            rows = last["data"]["reports"] if last else []
        hub.put_snapshot(conn, "TSM", "adr_eps", "latest", {"reports": rows, "failed": not valid},
                         sources=[{"name": "TSMC 6-K", "url": r["url"]} for r in rows],
                         as_of=rows[0]["period_end"] if rows else None, confidence="low")
    finally:
        conn.close()


def lookup(bars=None, *, retry=False):
    conn, _ = hub._conn()
    try:
        snap = hub.get_snapshot(conn, "TSM", "adr_eps", "latest")
    finally:
        conn.close()
    now = hub._now()
    data = snap["data"] if snap else {}
    age = now.timestamp() - snap["created_ts"] if snap else float("inf")
    pending = retry or age >= (900 if data.get("failed") else hub.QUARTERS_TTL)
    if pending:
        hub._spawn(KEY)
    result = comparison(data.get("reports", []), now.date(), bars)
    if not result:
        from tsm_statements import ARCHIVED
        rows = ARCHIVED["reports"]
        if rows and all(iv.recent(r["filed"], now.date(), 510) for r in rows):
            result = comparison(rows, now.date(), bars)
    if result:
        result["refresh_failed"] = bool(data.get("failed"))
    return result, pending or KEY in hub._BUILDING
