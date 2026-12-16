"""Read omitted classes and issuer-defined preferred amounts from SEC instances."""
import logging
import re
from xml.etree import ElementTree as ET

log = logging.getLogger(__name__)
X = "{http://www.xbrl.org/2003/instance}"
D = "{http://xbrl.org/2006/xbrldi}"
PREFERRED = {"PreferredStockCarryingValue", "PreferredStockValue", "PreferredStockCarryingAmount"}


def instance(body, cik, row):
    """Require the same issuer, fiscal period, form and unit. Never sum mixed dimensions."""
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body or b"\0" in body:
        return {}
    root = ET.fromstring(body)
    if root.tag != X + "xbrl":
        return {}
    contexts, units, cover, classes, balances, preferred = {}, {}, {}, {}, {}, set()
    for u in root.findall(X + "unit"):
        if len(u) == 1:
            units[u.get("id")] = u.findtext(X + "measure", "").split(":")[-1]
    for c in root.findall(X + "context"):
        entity = c.find(X + "entity")
        if entity is None or c.find(X + "scenario") is not None:
            continue
        issuer = entity.findtext(X + "identifier", "")
        if not issuer.isdigit() or int(issuer) != int(cik):
            continue
        segment = entity.find(X + "segment")
        member = None
        if segment is not None:
            if len(segment) != 1 or segment[0].tag != D + "explicitMember":
                continue
            dim = segment[0]
            if dim.get("dimension", "").split(":")[-1] != "StatementClassOfStockAxis":
                continue
            member = (dim.text or "").split(":")[-1]
            if not re.fullmatch("CommonClass[A-Z]Member", member):
                continue
        instant = c.findtext(X + "period/" + X + "instant")
        contexts[c.get("id")] = (member, instant)
    end = row["period_end"]
    for f in root:
        ctx = contexts.get(f.get("contextRef"))
        if not ctx:
            continue
        member, when = ctx
        ns, _, name = f.tag.partition("}")
        value = (f.text or "").strip()
        if not member and "xbrl.sec.gov/dei/" in ns and name in ("DocumentPeriodEndDate", "DocumentType"):
            cover[name] = value
        unit = units.get(f.get("unitRef"))
        if not when or not re.fullmatch(r"\d+(?:\.0+)?", value):
            continue
        amount = int(value.split(".")[0])
        if not member and name in PREFERRED and unit == "USD" and when == end:
            preferred.add(amount)
        if member and unit == "shares":
            if name == "EntityCommonStockSharesOutstanding" and "xbrl.sec.gov/dei/" in ns and end <= when <= row["filed"]:
                classes.setdefault(when, {}).setdefault(member, set()).add(amount)
            if name == "CommonStockSharesOutstanding" and "fasb.org/us-gaap/" in ns and when == end and amount:
                balances.setdefault(member, set()).add(amount)
    if cover.get("DocumentPeriodEndDate") != end or cover.get("DocumentType") != row["form"]:
        return {}
    out = {"preferred": preferred.pop()} if len(preferred) == 1 else {}
    if len(classes) != 1 or len(balances) < 2:
        return out
    day, reported = next(iter(classes.items()))
    if reported.keys() != balances.keys() or any(len(s) != 1 for s in [*reported.values(), *balances.values()]):
        return out
    total = sum(next(iter(s)) for s in reported.values())
    period = sum(next(iter(s)) for s in balances.values())
    avg = row.get("diluted_shares")
    # A corroborated class total supports a scenario only. Unequal economics
    # require separate evidence before it can become an entry signal.
    if total and avg and .95 <= period / total <= 1.05 and .95 <= avg / total <= 1.05:
        out["class_count"] = {"value": total, "filed": row["filed"], "as_of": day,
                              "period_count": period, "classes": sorted(balances)}
    return out


def supplement(ticker, cik, row):
    import filing_signals
    import fundamentals_engine as fe

    need_classes = not row.get("common_shares") and not row.get("cover_shares") and row.get("diluted_shares")
    need_pref = row.get("preferred_dividends") and row.get("preferred") is None
    if not (need_classes or need_pref) or not row.get("url"):
        return
    doc = filing_signals.fetch_filing_signals(ticker).get("latest_financial_report") or {}
    url = doc.get("url", "")
    if not (url.startswith(row["url"]) and doc.get("period_end") == row["period_end"]
            and re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[\w.-]+\.html?", url)):
        return
    xml = "_".join(url.rsplit(".", 1)) + ".xml"
    try:
        with fe.edgar_facts_slot() as ok:
            if not ok:
                return
            with fe._req_module.get(xml, headers={"User-Agent": fe._EDGAR_HEADERS["User-Agent"]},
                                    timeout=10, stream=True, allow_redirects=False) as resp:
                if resp.status_code != 200:
                    return
                body = bytearray()
                for chunk in resp.iter_content(65536):
                    body.extend(chunk)
                    if len(body) > 24 * 1024 * 1024:
                        return
                extra = instance(body, cik, row)
            if need_pref and "preferred" in extra:
                row["preferred"] = extra["preferred"]
            if need_classes and extra.get("class_count"):
                row["class_count"] = extra["class_count"]
            if extra:
                row["supplement_url"] = url
    except Exception as exc:
        log.info("Additional filing evidence for %s unavailable: %s", ticker, exc)
