"""Build a watchlist-only view from classifications already in the app."""
from collections import defaultdict

MISSING = {"", "-", "—", "n/a", "none", "unknown", "unclassified", "unclassified sector", "unclassified industry"}


SECTOR_LABELS = {
    "basic materials": "Materials",
    "communication": "Communication Services",
    "consumer cyclical": "Consumer Discretionary",
    "consumer defensive": "Consumer Staples",
    "financial": "Financials",
    "financial services": "Financials",
    "health care": "Healthcare",
    "information technology": "Technology",
}


def _label(value):
    text = str(value or "").strip()
    return text if text.casefold() not in MISSING else ""


def _sector(value):
    name = _label(value)
    return SECTOR_LABELS.get(name.casefold(), name)


def build_map(tickers, profiles, fundamentals, *, view="", sector="", industry="", query="", page=1):
    grouped = defaultdict(lambda: defaultdict(list))
    missing = []
    for ticker in sorted(set(tickers)):
        profile = profiles.get(ticker, {})
        fallback_sector, fallback_industry = fundamentals.get(ticker, (None, None))
        primary_sector = _sector(profile.get("company_sector"))
        secondary_sector = _sector(fallback_sector)
        sector_name = primary_sector or secondary_sector
        industry_name = _label(profile.get("company_industry"))
        # Avoid pairing an industry with a conflicting sector from another cache.
        if not industry_name and (not primary_sector or primary_sector.casefold() == secondary_sector.casefold()):
            industry_name = _label(fallback_industry)
        company = _label(profile.get("company_name"))
        row = {"ticker": ticker, "company": company if company.casefold() != ticker.casefold() else "",
               "sector": sector_name, "industry": industry_name}
        if sector_name:
            grouped[sector_name][industry_name].append(row)
        else:
            missing.append(row)

    sectors = []
    for name, industries in grouped.items():
        count = sum(map(len, industries.values()))
        sectors.append({"name": name, "count": count, "industries": industries})
    sectors.sort(key=lambda item: (-item["count"], item["name"].casefold()))
    total = sum(item["count"] for item in sectors) + len(missing)
    for index, item in enumerate(sectors):
        item.update(share=item["count"] * 100 / total, tone=index % 5)

    selected = next((item for item in sectors if item["name"] == sector), None)
    if view not in {"all", "coverage"}:
        view = "sector" if sectors else "coverage"
        if sectors and selected is None:
            selected = sectors[0]
    selected = selected if view == "sector" else None
    industry = industry if selected and industry in selected["industries"] else ""
    search_words = query.casefold().split()
    sections = []
    if view == "coverage":
        rows = sorted(missing, key=lambda row: (not row["industry"], row["ticker"]))
        sections = [{"name": "Missing sector", "rows": rows}]
    else:
        visible_sectors = [selected] if selected else sectors
        for item in visible_sectors:
            industries = sorted(item["industries"].items(), key=lambda pair: (not pair[0], -len(pair[1]), pair[0].casefold()))
            sections.extend(
                {"name": name or "Industry unavailable", "sector": item["name"], "rows": rows}
                for name, rows in industries if not industry or name == industry
            )
    if search_words:
        for section in sections:
            matching = []
            for row in section["rows"]:
                searchable = " ".join(row.values()).casefold()
                if all(word in searchable for word in search_words):
                    matching.append(row)
            section["rows"] = matching
    result_count = sum(len(section["rows"]) for section in sections)
    page_size = 24
    pages = max(1, (result_count + page_size - 1) // page_size)
    page = min(pages, max(1, page))
    offset = (page - 1) * page_size
    end = offset + page_size
    visible = []
    position = 0
    for section in sections:
        count = len(section["rows"])
        if count and position < end and position + count > offset:
            visible.append({**section, "count": count,
                            "rows": section["rows"][max(0, offset - position):end - position]})
        position += count
    return dict(sectors=sectors, total=total, missing=len(missing), mapped=total - len(missing),
                sections=visible, result_count=result_count, page=page, pages=pages,
                first=offset + 1, last=min(end, result_count),
                view=view, selected=selected, industry=industry, query=query)
