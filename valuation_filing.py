"""Read dated, explicit no-debt disclosures when a filing has no debt fact."""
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
        rf"\bAs of {filed_date}, (?:we|the Company) had no outstanding (?:borrowings|debt(?: balances)?)"
        r"(?=\s*\.|\s+and (?:additional )?(?:available,? )?undrawn\b)[^.]{0,180}\.",
        text, re.IGNORECASE,
    )
    return match[0] if match else None


def fetch_zero_debt(ticker, row, *, get, headers):
    directory, end = row.get("url") or "", row.get("period_end")
    if (not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/", directory)
            or not re.fullmatch(r"[A-Z]{1,8}", ticker) or not end):
        return None
    url = f"{directory}{ticker.lower()}-{end.replace('-', '')}.htm"
    try:
        with get(url, headers=headers, timeout=4, stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                return None
            content = bytearray()
            for chunk in response.iter_content(65536):
                content.extend(chunk)
                if len(content) > _MAX_DOCUMENT:
                    return None
        disclosure = zero_debt_disclosure(content.decode("utf-8", errors="replace"), end)
        if disclosure:
            return {"url": url, "period_end": end, "text": disclosure}
    except (OSError, ValueError):
        return None
    return None
