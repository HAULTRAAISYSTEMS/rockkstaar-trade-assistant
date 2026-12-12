"""Conservative extraction of dated eligibility and offering terms from SEC filings."""
from datetime import datetime, timedelta
from decimal import Decimal
import re
from urllib.parse import urlsplit

from html.parser import HTMLParser

MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
DATE = rf"{MONTH}\s+\d{{1,2}},\s+20\d{{2}}"
NUMBER = r"(\d[\d,]*(?:\.\d+)?)\s*(billion|million|thousand)?"
PERIODS = {"FY26": "2026-12-31", "Q1": "2027-03-31", "Q2": "2027-06-30", "Q3": "2027-09-30"}



class ProspectusHTML(HTMLParser):
    """Collect text and the cells of SEC prospectus tables."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.words = []
        self.tables = []
        self.stack = []
        self.skip = None

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in ("script", "style", "ix:header"):
            self.skip = tag
        elif tag == "table":
            table = []
            self.tables.append(table)
            self.stack.append(table)
        elif self.stack and tag == "tr":
            self.stack[-1].append([])
        elif self.stack and self.stack[-1] and tag in ("td", "th"):
            self.stack[-1][-1].append([])

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.skip = None
        elif tag == "table" and self.stack:
            self.stack.pop()

    def handle_data(self, data):
        if self.skip:
            return
        self.words.append(data)
        if self.stack and self.stack[-1] and self.stack[-1][-1]:
            self.stack[-1][-1][-1].append(data)

def clean(text):
    return " ".join(text.split())


def dates(text):
    return [datetime.strptime(clean(m[0]), "%B %d, %Y").date() for m in re.finditer(DATE, text, re.I)]


def quantity(match, offset=0):
    units = {None: 1, "thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}
    digits = match[1 + offset].replace(",", "")
    if len(digits) > 20:
        return None
    total = Decimal(digits) * units[(match[2 + offset] or "").lower() or None]
    return round(total) if 0 < total <= 1e15 else None


def holders(text):
    groups = []
    for label, pattern in (
        ("Employees and consultants", r"employees|consultants"),
        ("Directors and officers", r"directors|officers"),
        ("Founders", r"co-founders|\bfounders"),
        ("Institutional holders", r"institutional"),
        ("Other selling stockholders", r"selling stockholders|certain stockholders"),
    ):
        if re.search(pattern, text, re.I):
            groups.append(label)
    return groups


def sec_url(url):
    p = urlsplit(url or "")
    return p.scheme == "https" and p.netloc == "www.sec.gov" and p.path.startswith("/Archives/edgar/data/")


def filing_url(cik, accession, document):
    if (not re.fullmatch(r"\d{1,10}", str(cik)) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession or "")
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+\.htm[l]?", document or "")):
        return None
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"


def extract(html, filing):
    if not sec_url(filing["url"]):
        return []
    document = ProspectusHTML()
    document.feed(html)
    text = clean(" ".join(document.words))
    header = text[:18000]
    is_ipo = bool(re.search(r"this is (?:our|the|an) initial public offering", header, re.I))
    is_anthropic = str(filing["cik"]).lstrip("0") == "2130357" and filing["ticker"] == "ANT" and filing["form"] == "424B4"
    dated = re.search(rf"prospectus dated ({DATE})", header, re.I)
    prospectus_day = dates(dated[0])[0] if dated else None
    if prospectus_day is None:
        cover_date = re.search(rf"the date of this prospectus is\s+({DATE})", header, re.I)
        prospectus_day = dates(cover_date[0])[0] if cover_date else None
    events = []

    def add(kind, key, status, evidence, **fields):
        events.append({**filing, "kind": kind, "key": key, "status": status, "evidence": evidence, **fields})

    unlocked_days = set()
    for table in document.tables:
        rows = [[clean(" ".join(cell)) for cell in row] for row in table]
        headings = " ".join(cell for row in rows[:5] for cell in row)[:700].lower()
        if "available for sale" not in headings or "shares" not in headings:
            continue
        for row in rows:
            cells = [cell for cell in row if cell and cell != "—"]
            if len(cells) < 2:
                continue
            rule, cap_text = cells[0], cells[-1]
            count = re.search(rf"\b{NUMBER}\s+shares\b", cap_text, re.I)
            explicit = dates(rule)
            if not count:
                continue
            day = explicit[0].isoformat() if len(explicit) == 1 and "financial results" not in rule.lower() else None
            timing, conditional = None, None
            if is_anthropic:
                fixed = re.match(r"(27|48|62|76)\s*(?:th|nd) day after the date of this prospectus", rule, re.I)
                if fixed and day:
                    pair = "27 and 48" if fixed[1] in ("27", "48") else "62 and 76"
                    if re.search(rf"6:00 AM Eastern Time on each of the dates that are {pair}", text, re.I):
                        timing = "06:00"
                if not day:
                    trigger = re.search(r"\b(FY26|Q[123]) Earnings Release Date\b", rule)
                    if not trigger:
                        continue
                    offset = re.match(r"(\d+)\s*(?:st|nd|rd|th) day after", rule)
                    backstop = re.search(r"(180|365)\s*th day after the date of this prospectus", rule)
                    conditional = {"period": PERIODS[trigger[1]], "days": int(offset[1]) if offset else 2,
                                   "basis": "calendar" if offset else "trading",
                                   "backstop": ((prospectus_day + timedelta(days=int(backstop[1]))).isoformat()
                                                if backstop and prospectus_day else None)}
                    timing = "06:00"
            if not day and not conditional:
                continue
            # A footnote or pro forma balance date is not an eligibility date.
            if day and not (is_anthropic or re.fullmatch(rf"{DATE}", rule, re.I)):
                continue
            if day in unlocked_days:
                continue
            if day:
                unlocked_days.add(day)
            key = day or f"{conditional['period']}:{conditional['basis']}:{conditional['days']}"
            add("unlock", key, ("confirmed" if filing["form"] == "424B4" else "estimated") if day else "conditional",
                f"{rule} · {cap_text}", day=day, timing=timing, shares=quantity(count),
                share_basis="up to" if "up to" in cap_text.lower() else "reported",
                groups=holders(cap_text) or (["Multiple holder groups"] if is_anthropic else []), rule=conditional)

    if filing["form"] in ("424B4", "424B5") and not is_anthropic:
        # Only an explicit date on the operative lock-up clause counts.
        clause = re.search(rf"(?:lock[- ]up|market standoff) (?:period|restrictions?)\s+(?:will\s+)?"
                           rf"(?:expire|end|lapse)s?\s+(?:on|as of)\s+({DATE})", text, re.I)
        if clause:
            day = dates(clause[0])[0].isoformat()
            if day not in unlocked_days:
                add("unlock", "standard_expiry", "confirmed", clause[0], day=day, groups=[])
        elif is_ipo and prospectus_day and not unlocked_days:
            relative = re.search(r"for (?:a period of )?(90|120|180|365) days after the date of this prospectus", text, re.I)
            if relative and re.search(r"(?:lock[- ]up|market standoff)", text[max(relative.start() - 350, 0):relative.end()], re.I):
                nominal = prospectus_day + timedelta(days=int(relative[1]))
                add("unlock", "standard_expiry", "estimated", relative[0],
                    day=nominal.isoformat(), groups=[], date_note="Calendar-day estimate. Verify the contract and exchange schedule.")

    if is_anthropic and "2026-11-19" in unlocked_days:
        add("ipo", "listing", "confirmed", "Class A common stock approved for Nasdaq as ANT. First trading day is identified in the prospectus’s eligibility table.",
            day="2026-11-19", groups=[])
    elif is_ipo or (filing["form"] in ("S-1", "S-1/A", "F-1", "F-1/A") and
                    re.search(r"initial public offering of (?:our|the) (?:class [a-z] )?(?:common|ordinary) shares?", header, re.I)):
        start = re.search(rf"(?:begin|commence) trading[^.;]{{0,160}}?(?:on|about)\s+({DATE})", header, re.I)
        if start or filing["form"] in ("S-1", "S-1/A", "F-1", "F-1/A", "424B4"):
            add("ipo", "listing", "estimated" if start else "conditional",
                start[0] if start else "IPO registration filed. A trading date has not been verified.",
                day=dates(start[0])[0].isoformat() if start else None, groups=[])

    if filing["form"] in ("424B4", "424B5") and not is_ipo:
        # Shelf capacity and resale registration are not an executed sale.
        seller = re.search(rf"selling stockholders[^.]{{0,120}}?\b(?:are offering|are selling|have agreed to sell)"
                           rf"\s+(?:up to\s+)?{NUMBER}\s+shares", header, re.I)
        issuer = re.search(rf"\bwe (?:are offering|are selling|have agreed to sell)\s+(?:up to\s+)?{NUMBER}\s+shares", header, re.I)
        split_sale = re.search(rf"relates to the sale of \(i\) {NUMBER} shares.{{0,350}}?"
                               rf"selling stockholders[^.]{{0,45}}?and \(ii\) {NUMBER} shares[^.]{{0,100}}?\bby us", header, re.I)
        sale_evidence = [m[0] for m in (seller, issuer, split_sale) if m]
        if sale_evidence:
            seller_count = quantity(seller) if seller else quantity(split_sale) if split_sale else None
            issuer_count = quantity(issuer) if issuer else None
            if split_sale:
                issuer_count = quantity(split_sale, offset=2)
            elif not issuer and re.search(r"we are not selling any (?:class [a-z] )?(?:common stock|shares)", header, re.I):
                issuer_count = 0
            public_sale = re.search(rf"(?:available )?for sale to the general public (?:will be|is) {NUMBER}\b", header, re.I)
            no_increase = re.search(r"(?:conversion|offering) will not increase the aggregate number of outstanding shares[^.]*", header, re.I)
            cancellation = re.search(r"cancel a corresponding number of shares of Class [A-Z] common stock", header, re.I)
            dilution_note = (no_increase[0] if no_increase else
                             "The prospectus describes cancellation of a corresponding share class. Review net issuance."
                             if cancellation else None)
            delivery = re.search(rf"(?:deliver(?:y)?|closing)[^.]{{0,130}}?(?:on or about|on)\s+({DATE})", header, re.I)
            add("offering", filing["accession"], "estimated" if delivery else "disclosed",
                " · ".join(sale_evidence), day=dates(delivery[0])[0].isoformat() if delivery else filing["filed"],
                shares=seller_count, new_shares=issuer_count, share_basis="offered",
                public_shares=quantity(public_sale) if public_sale else None, dilution_note=dilution_note,
                groups=["Selling stockholders"] if seller_count else [])
    return events
