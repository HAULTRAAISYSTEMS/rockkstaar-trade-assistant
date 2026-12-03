"""KLA's consolidated product and service lines from its annual inline XBRL."""
from datetime import date
import re
from xml.etree import ElementTree

from intrinsic_value import day, positive

_REVENUE = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
_MEMBERS = {"us-gaap:ProductMember": "product", "us-gaap:ServiceMember": "services"}
_MAX_DOCUMENT = 6 * 1024 * 1024


def parse(content, totals):
    """Use full fiscal years whose two tagged lines reconcile to SEC revenue."""
    root = ElementTree.fromstring(content)
    contexts = {}
    for ctx in root.iterfind(".//{*}context"):
        members = ctx.findall(".//{*}explicitMember")
        if (len(members) != 1 or ctx.find(".//{*}typedMember") is not None
                or members[0].get("dimension") != "srt:ProductOrServiceAxis"):
            continue
        kind = _MEMBERS.get(members[0].text)
        start = day(ctx.findtext(".//{*}startDate"))
        end = day(ctx.findtext(".//{*}endDate"))
        if kind and start and end and 330 <= (end - start).days <= 400:
            contexts[ctx.get("id")] = (end.isoformat(), kind)
    usd_units = {u.get("id") for u in root.iterfind(".//{*}unit")
                 if u.findtext("{*}measure") == "iso4217:USD"}
    values = {}
    for fact in root.iterfind(".//{*}nonFraction"):
        key = contexts.get(fact.get("contextRef"))
        if (key is None or fact.get("name") != _REVENUE or fact.get("unitRef") not in usd_units
                or fact.get("sign") == "-"):
            continue
        value = positive("".join(fact.itertext()).replace(",", "").strip())
        try:
            scale = int(fact.get("scale", "0"))
        except ValueError:
            continue
        if value and 0 <= scale <= 9:
            values.setdefault(key, set()).add(value * 10**scale)
    result = []
    for end, total in sorted(totals.items(), reverse=True):
        product, services = (values.get((end, key), set()) for key in ("product", "services"))
        if len(product) == len(services) == 1:
            product, services = next(iter(product)), next(iter(services))
            if positive(total) and abs(product + services - total) <= total * .001:
                result.append({"period_end": end, "product": product, "services": services})
    return result


def fetch(facts, revenue, *, get, agent):
    """Read one verified KLA 10-K, bounded and called only on annual refresh."""
    end = next(iter(revenue), None)
    if not end or not day(end):
        return {}
    tag = facts.get("facts", {}).get("us-gaap", {}).get(_REVENUE.split(":")[1], {})
    rows = [r for r in tag.get("units", {}).get("USD", [])
            if r.get("end") == end and r.get("form") == "10-K" and r.get("val") == revenue[end]
            and day(r.get("filed")) and re.fullmatch(r"0000319201-\d{2}-\d{6}", r.get("accn") or "")]
    filing = min(rows, key=lambda r: r["filed"], default=None)
    if not filing:
        return {}
    accession = filing["accn"].replace("-", "")
    url = f"https://www.sec.gov/Archives/edgar/data/319201/{accession}/klac-{date.fromisoformat(end):%Y%m%d}.htm"
    try:
        with get(url, headers={"User-Agent": agent}, timeout=4, stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                return {}
            content = bytearray()
            for chunk in response.iter_content(65536):
                content.extend(chunk)
                if len(content) > _MAX_DOCUMENT:
                    return {}
        history = parse(content, revenue)
    except (OSError, ValueError, ElementTree.ParseError):
        return {}
    if len(history) < 3 or history[0]["period_end"] != end:
        return {}
    return {"source": url, "filed": filing["filed"], "history": history}
