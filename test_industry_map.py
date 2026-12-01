from industry_map import build_map


def test_map_groups_cached_classifications_and_keeps_unknown_symbols_visible():
    symbols = ["NVDA", "NVDA", "AMD", "JPM", "BA"]
    profiles = {
        "NVDA": {"company_sector": "Technology", "company_name": "NVIDIA"},
        "BA": {"company_sector": "Unclassified sector", "company_industry": "Aerospace & Defense"},
    }
    fundamentals = {
        "NVDA": ("Information Technology", "Semiconductors"),
        "AMD": ("Technology", "Semiconductors"),
        "JPM": ("Financial Services", "Banks"),
        "UNTRACKED": ("Technology", "Hardware"),
    }

    overview = build_map(symbols, profiles, fundamentals)
    assert (overview["total"], overview["mapped"], overview["missing"]) == (4, 3, 1)
    assert overview["selected"]["name"] == "Technology"
    assert [(group["name"], group["count"]) for group in overview["sections"]] == [("Semiconductors", 2)]
    assert sum(sector["share"] for sector in overview["sectors"]) == 75

    unknown = build_map(symbols, profiles, fundamentals, view="coverage", query="aerospace")
    assert [row["ticker"] for row in unknown["sections"][0]["rows"]] == ["BA"]


def test_search_filters_groups_before_pagination():
    symbols = [f"CO{number:02}" for number in range(30)] + ["BOND", "REIT"]
    profiles = {ticker: {"company_sector": "Industrials", "company_name": f"Logistics {ticker}"}
                for ticker in symbols if ticker.startswith("CO")}
    fundamentals = {"BOND": ("Financials", "Banks"), "REIT": ("Real Estate", "REITs")}

    last = build_map(symbols, profiles, fundamentals, view="all", query="logistics", page=50)
    assert (last["page"], last["first"], last["last"], last["result_count"]) == (2, 25, 30, 30)
    assert len(last["sections"]) == 1
    assert [row["ticker"] for row in last["sections"][0]["rows"]] == symbols[24:30]


def test_route_loads_filtered_research_links_and_section_targets(monkeypatch):
    import app as legacy
    import database
    import wealth_store
    from web_app import app

    monkeypatch.setattr(legacy, "get_user_tracked_tickers", lambda _: ["NVDA", "BRK.B"])
    monkeypatch.setattr(database, "get_cached_company_classifications", lambda _: {})
    monkeypatch.setattr(wealth_store, "sectors_for", lambda _: {"NVDA": ("Technology", "Semiconductors")})
    client = app.test_client()
    with client.session_transaction() as session:
        session["user_id"] = 1

    response = client.get("/industry-map?view=coverage&q=BRK.B")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '/research?ticker=BRK.B' in html
    assert '/research?ticker=NVDA' not in html
    assert 'href="#industry-results"' in html and 'id="industry-results"' in html
