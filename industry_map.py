"""Build a watchlist-only view from classifications already in the app."""
from collections import defaultdict

from globe_sectors import SECTOR_NAMES


def build_map(classifications, *, view="", sector="", industry="", query="", page=1):
    grouped = defaultdict(lambda: defaultdict(list))
    missing = []
    for ticker, row in sorted(classifications.items()):
        if row["sector"]:
            grouped[row["sector"]][row["industry"]].append(row)
        else:
            missing.append(row)

    sectors = []
    for name, industries in grouped.items():
        count = sum(map(len, industries.values()))
        sectors.append({"name": name, "count": count, "industries": industries})
    sectors.sort(key=lambda item: (-item["count"], item["name"].casefold()))
    total = sum(item["count"] for item in sectors) + len(missing)
    tones = dict(zip(SECTOR_NAMES.values(), range(len(SECTOR_NAMES))))
    for item in sectors:
        item.update(share=item["count"] * 100 / total, tone=tones[item["name"]])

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
                searchable = " ".join(row[key] for key in ("ticker", "company", "sector", "industry")).casefold()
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
