"""Read dated debt and share disclosures missing from SEC company facts."""
from datetime import date
from html.parser import HTMLParser
import re

_MAX_DOCUMENT = 6 * 1024 * 1024


class _FilingText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def zero_debt_disclosure(content, period_end):
    end = date.fromisoformat(period_end)
    filed_date = rf"{end:%B}\s+0?{end.day},\s+{end.year}"
    parser = _FilingText()
    parser.feed(content)
    text = re.sub(r"\s+", " ", " ".join(parser.parts))
    # A statement limited to a named facility does not establish total debt.
    match = re.search(
        rf"\bAs of {filed_date}, (?:we|the Company) had no (?:outstanding (?:borrowings|debt(?: balances)?)"
        r"|(?:debt|borrowings) outstanding)"
        r"(?=\s*\.|\s+and (?:additional )?(?:available,? )?undrawn\b)[^.]{0,180}\.",
        text, re.IGNORECASE,
    )
    return match[0] if match else None


def main_document_url(directory: str, *, get, headers, end: str, ticker: str) -> str | None:
    """The filing's primary 10-Q / 10-K document, read from the filing's own index.

    The index names the document, so filers whose file names do not follow
    the ticker-and-date pattern are still found. Falls back to that pattern."""
    try:
        with get(directory + "index.json", headers=headers, timeout=4, allow_redirects=False) as response:
            if response.status_code == 200:
                items = (response.json().get("directory") or {}).get("item") or []
                for item in items:
                    name = str(item.get("name") or "")
                    if str(item.get("type") or "").upper() in ("10-Q", "10-K") and re.fullmatch(r"[\w.\-]+\.html?", name):
                        return directory + name
    except (OSError, ValueError, AttributeError):
        pass
    return f"{directory}{ticker.lower()}-{end.replace('-', '')}.htm"


def fetch_zero_debt(ticker, row, *, get, headers):
    directory, end = row.get("url") or "", row.get("period_end")
    if (not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/", directory)
            or not re.fullmatch(r"[A-Z]{1,8}", ticker) or not end):
        return None
    # The company-facts headers pin Host to data.sec.gov. A www.sec.gov
    # archive request must not carry that, or SEC does not serve the document.
    headers = {k: v for k, v in headers.items() if k.lower() != "host"}
    url = main_document_url(directory, get=get, headers=headers, end=end, ticker=ticker)
    try:
        content = archive_document(url, get=get, headers=headers)
        disclosure = zero_debt_disclosure(content.decode("utf-8", errors="replace"), end)
        if disclosure:
            return {"url": url, "period_end": end, "text": disclosure}
    except (OSError, ValueError):
        return None
    return None


def visa_converted_shares(content, end):
    """Visa Note 15, issuer-wide Class A equivalents. Never add raw classes."""
    from xml.etree import ElementTree as ET
    if b"<!DOCTYPE" in content.upper():
        return None
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return None
    contexts = {
        c.get("id") for c in root.iterfind(".//{*}context")
        if c.get("id") and c.findtext("{*}entity/{*}identifier") == "0001403161"
        and c.findtext("{*}period/{*}instant") == end
        and c.find("{*}entity/{*}segment") is None and c.find("{*}scenario") is None
    }
    totals = set()
    for f in root.iterfind(".//{*}nonFraction"):
        if f.get("name") != "v:SharesOutstandingAsConvertedBasis" or f.get("contextRef") not in contexts:
            continue
        raw = (f.text or "").strip()
        if (f.get("unitRef") != "shares" or f.get("sign") or f.get("scale", "0") not in ("0", "3", "6")
                or not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)", raw)):
            return None
        totals.add(int(raw.replace(",", "")) * 10 ** int(f.get("scale", "0")))
    return totals.pop() if len(totals) == 1 else None


def fetch_visa_shares(row, *, get, headers):
    directory, end = row.get("url") or "", row.get("period_end") or ""
    if (not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/1403161/\d{18}/", directory)
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end)):
        return None
    url = directory + "v-" + end.replace("-", "") + ".htm"
    try:
        content = archive_document(url, get=get, headers=headers)
        total = visa_converted_shares(content, end)
        if total and total > 0:
            return {"value": total, "as_of": end, "filed": row.get("filed"), "url": url,
                    "basis": "v:SharesOutstandingAsConvertedBasis"}
    except (OSError, ValueError):
        pass
    return None


def archive_document(url, *, get, headers, limit=_MAX_DOCUMENT):
    if not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[\w.-]+\.html?", url):
        raise ValueError("Invalid SEC archive URL")
    headers = {k: v for k, v in headers.items() if k.lower() != "host"}
    with get(url, headers=headers, timeout=6, stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("SEC filing unavailable")
        content = bytearray()
        for chunk in response.iter_content(65536):
            content.extend(chunk)
            if len(content) > limit:
                raise ValueError("SEC filing too large")
    return bytes(content)


def restricted_cash_disclosure(content, period_end, combined):
    """Reconcile a dated liquidity statement to the consolidated USD balance.

    A rounded amount is evidence for a research scenario only. Never infer the
    restricted amount from another quarter or an unrelated liquidity number.
    """
    from decimal import Decimal
    end = date.fromisoformat(period_end)
    parser = _FilingText()
    parser.feed(content)
    text = re.sub(r"\s+", " ", " ".join(parser.parts))
    amount = r"\$\s*(\d+(?:\.\d+)?) (million|billion)"
    pattern = (rf"\bAs of {end:%B} 0?{end.day}, {end.year}\s*, (?:our )?cash, cash equivalents, "
               rf"and restricted cash was {amount}\s*, {amount} of which was restricted (?:use )?cash\b")
    matches = list(re.finditer(pattern, text, re.I))
    if len(matches) != 1:
        return None
    total, unit, restricted, restricted_unit = matches[0].groups()
    factors = {"million": 10**6, "billion": 10**9}
    scale = factors[unit.lower()]
    tolerance = Decimal(10) ** Decimal(total).as_tuple().exponent * scale / 2
    if abs(Decimal(total) * scale - Decimal(str(combined))) > tolerance:
        return None
    value = Decimal(restricted) * factors[restricted_unit.lower()]
    if not 0 < value < combined or value != int(value):
        return None
    return dict(period_end=period_end, combined=combined, restricted=int(value),
                rounded=True, text=matches[0][0])


def fetch_restricted_cash(ticker, row, *, get, headers):
    directory, end = row.get("url") or "", row.get("period_end")
    fact = (row.get("fact_sources") or {}).get("cash") or {}
    accession = (fact.get("accn") or "").replace("-", "")
    if (not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/", directory)
            or row.get("cash") is None or not accession or not directory.endswith("/" + accession + "/")
            or not re.fullmatch(r"[A-Z]{1,8}", ticker) or not end):
        return None
    headers = {k: v for k, v in headers.items() if k.lower() != "host"}
    try:
        url = main_document_url(directory, get=get, headers=headers, end=end, ticker=ticker)
        content = archive_document(url, get=get, headers=headers)
        disclosure = restricted_cash_disclosure(content.decode("utf-8", errors="replace"), end, row["cash"])
        if disclosure:
            return dict(disclosure, url=url)
    except (OSError, ValueError):
        return None
