"""Bounded issuer filing retrieval. URLs alone are never treated as evidence."""
from datetime import date
from html.parser import HTMLParser
import logging
import re

from mcff_policy import day
from research_monitor import _sec_url

log = logging.getLogger(__name__)
ANNUAL = {"10-K", "20-F", "40-F"}
MAX_BYTES = 16 * 1024 * 1024
MAX_DOCS = 3
MAX_EXCERPT = 13000
PATTERNS = {
    "moat": (
        r"switching costs|pricing power|pricing pressure|price competition|customer retention",
        r"patent|intellectual property|economies of scale|distribution network|market share",
        r"competitive landscape|competition|customer concentration|significant customer|largest customer",
        r"gross margin|return on (?:invested )?capital|operating margin|cost advantage",
    ),
    "ceo": (
        r"chief executive officer|served as (?:our )?ceo|appointed|years of experience",
        r"beneficial ownership|stock ownership|ownership of securities|executive compensation|incentive",
        r"capital allocation|repurchas|acquisition|capital expenditures|investment strateg",
        r"succession|board independence|independent director|governance|accountability",
    ),
    "future": (
        r"end market|market demand|market opportunity|growth strateg|customer demand",
        r"product portfolio|market position|adoption|competitive|new product|research and development",
        r"segment revenue|revenue growth|operating margin|monetiz|profitability",
        r"risk factors|disrupt|competition|customer concentration|dependence|uncertain",
    ),
}


def choose_documents(ctx, gates, today=None):
    """One annual, one real proxy (if needed), one recent interim. Never use a
    guessed URL or another issuer's filing. Foreign annuals can cover governance."""
    today = today or date.today()
    docs = []
    for d in ctx.get("documents") or []:
        if not isinstance(d, dict):
            continue
        filed = day(d.get("filed"))
        if not filed or not 0 <= (today-filed).days <= 550 or not _sec_url(d.get("url"), ctx.get("issuer_cik")):
            continue
        if not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[\w.-]+\.html?", d["url"]):
            continue
        if d["url"].endswith("-index.htm"):
            continue
        docs.append(d)
    docs.sort(key=lambda d: d["filed"], reverse=True)
    selected = []
    for forms in ([ANNUAL, {"DEF 14A"}, {"10-Q", "6-K"}] if "ceo" in gates else [ANNUAL, {"10-Q", "6-K"}]):
        match = next((d for d in docs if d.get("form") in forms), None)
        if match and match["url"] not in {r["url"] for r in selected}:
            selected.append(match)
    return selected[:MAX_DOCS]


class FilingText(HTMLParser):
    """Keep visible paragraph and table row boundaries, including proxy tables."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0
        self.current = []

    def flush(self):
        t = " ".join(" ".join(self.current).split())
        self.current = []
        if t:
            self.parts.append(t)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "ix:header", "ix:hidden"):
            self.hidden += 1
        if not self.hidden and tag in ("p", "div", "tr", "br", "li", "h1", "h2", "h3", "h4"):
            self.flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "ix:header", "ix:hidden"):
            self.hidden = max(0, self.hidden-1)
        if not self.hidden and tag in ("p", "div", "tr", "li", "h1", "h2", "h3", "h4"):
            self.flush()

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.current.append(data)


def excerpts(body, gates):
    """Select verbatim, contextual windows. Equal per-gate budget prevents one
    common keyword from crowding out leadership or forward-looking evidence."""
    parser = FilingText()
    parser.feed(body.decode("utf-8", "replace"))
    parser.flush()
    # Join small fragments and retain the surrounding paragraph/row.
    blocks = parser.parts
    if not blocks:
        return ""
    chosen = []
    budget = MAX_EXCERPT // max(1, len(gates)) // 4
    for gate in gates:
        used = set()
        for pattern in PATTERNS[gate]:
            rx = re.compile(pattern, re.I)
            ranked = []
            for i, block in enumerate(blocks):
                hits = list(rx.finditer(block))
                if hits and i not in used:
                    ranked.append((len({m.group(0).lower() for m in hits}), min(len(block), 1000), i, hits[0].start()))
            for _, _, i, pos in sorted(ranked, reverse=True):
                # Center a long paragraph around the matching words; keep nearby
                # rows for names, ownership quantities and contextual dates.
                prefix = blocks[i-1][-200:] if i > 0 else ""
                suffix = blocks[i+1][:250] if i+1 < len(blocks) else ""
                start = max(0, pos - 250)
                passage = blocks[i][start:start + max(300, budget - 455)]
                window = "\n".join((prefix, passage, suffix)).strip()[:budget]
                if len(window) >= 80:
                    chosen.append(window)
                    used.add(i)
                    break
    return "\n\n".join(dict.fromkeys(chosen))[:MAX_EXCERPT]


def collect(ctx, gates, *, download=None):
    docs = choose_documents(ctx, gates)
    if not docs:
        return []
    if download is None:
        import fundamentals_engine as fe
        from valuation_filing import archive_document

        def download(url):
            with fe.edgar_facts_slot(wait=3) as ok:
                if not ok:
                    raise ValueError("SEC download busy")
                return archive_document(url, get=fe._req_module.get, headers=fe._EDGAR_HEADERS, limit=MAX_BYTES)
    result = []
    for d in docs:
        try:
            body = download(d["url"])
            if not body or len(body) > MAX_BYTES:
                continue
            selected = excerpts(body, gates)
            if selected:
                result.append({**d, "text": selected, "status": "issuer_filing_excerpt"})
        except Exception as exc:
            log.info("mcff filing retrieval %s: %s", d["form"], type(exc).__name__)
    return result


def normalized(text):
    return " ".join(str(text or "").split()).casefold()


def validate_quotes(data, docs, gates, *, computed_peer=False):
    """Only attach citations when an exact quote from the downloaded passage,
    from the selected filing and its known date, exists. Interpretation remains
    unverified. Never count invented quotes or URLs."""
    by_url = {d["url"]: d for d in docs}
    for g in gates:
        gate = data.get(g)
        if not isinstance(gate, dict) or not isinstance(gate.get("criteria"), list):
            continue
        for c in gate["criteria"]:
            if not isinstance(c, dict):
                continue
            if computed_peer and g == "moat" and c.get("key") == "economics":
                c.pop("source_quote", None)
                continue
            quote = c.get("source_quote")
            urls = c.get("source_urls")
            match = None
            if isinstance(quote, str) and 8 <= len(quote.split()) <= 80 and isinstance(urls, list):
                for url in urls:
                    d = by_url.get(url) if isinstance(url, str) else None
                    if d and c.get("source_date") == d["filed"] and normalized(quote) in normalized(d["text"]):
                        match = url
                        break
            c["source_urls"] = [match] if match else []
            if not match:
                c["points"] = None
                c.pop("source_quote", None)
    return data
