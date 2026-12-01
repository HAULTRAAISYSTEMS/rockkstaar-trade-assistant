from globe_sectors import classify_tickers
from industry_map import build_map


def test_map_groups_cached_classifications_and_keeps_unknown_symbols_visible():
    symbols = ["NVDA", "NVDA", "AMD", "JPM", "ZZTEST"]
    profiles = {
        "NVDA": {"company_sector": "Technology", "company_name": "NVIDIA"},
        "ZZTEST": {"company_sector": "Unclassified sector", "company_industry": "Manufacturing"},
    }
    fundamentals = {
        "NVDA": ("Information Technology", "Semiconductors"),
        "AMD": ("Technology", "Semiconductors"),
        "JPM": ("Financial Services", "Banks"),
        "UNTRACKED": ("Technology", "Hardware"),
    }

    classifications = classify_tickers(symbols, profiles, fundamentals)
    overview = build_map(classifications)
    assert (overview["total"], overview["mapped"], overview["missing"]) == (4, 3, 1)
    assert overview["selected"]["name"] == "Technology"
    assert [(group["name"], group["count"]) for group in overview["sections"]] == [("Semiconductors", 2)]
    assert sum(sector["share"] for sector in overview["sectors"]) == 75

    unknown = build_map(classifications, view="coverage", query="manufacturing")
    assert [row["ticker"] for row in unknown["sections"][0]["rows"]] == ["ZZTEST"]


def test_search_filters_groups_before_pagination():
    symbols = [f"CO{number:02}" for number in range(30)] + ["BOND", "REIT"]
    profiles = {ticker: {"company_sector": "Industrials", "company_name": f"Logistics {ticker}"}
                for ticker in symbols if ticker.startswith("CO")}
    fundamentals = {"BOND": ("Financials", "Banks"), "REIT": ("Real Estate", "REITs")}

    last = build_map(classify_tickers(symbols, profiles, fundamentals), view="all", query="logistics", page=50)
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

    response = client.get("/industry-map?sector=Financials&q=BRK.B")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '/research?ticker=BRK.B' in html
    assert '/research?ticker=NVDA' not in html
    assert 'href="#industry-results"' in html and 'id="industry-results"' in html



def test_shared_classification_routes_companies_and_instruments_into_real_sectors():
    symbols = ["AAPL", "AMAT", "AMCR", "CEG", "CL", "COST", "EQIX", "ES", "ES=F", "GLD",
               "GOOG", "HON", "JPM", "NVDA", "PG", "SKHY", "VRT", "XOM", "ZBANK", "ZBAD", "ZZTEST"]
    profiles = {
        "GOOG": {"company_sector": "Technology"},
        "ZBANK": {"company_industry": "Banking"},
        "ZBAD": {"company_sector": "Utilities", "company_industry": "Banking"},
    }
    rows = classify_tickers(symbols, profiles, {})
    expected = {
        "AAPL": "XLK", "AMAT": "XLK", "AMCR": "XLB", "CEG": "XLU", "CL": "XLP",
        "COST": "XLP", "EQIX": "XLRE", "ES": "XLU", "ES=F": "FUT", "GLD": "INDEX", "GOOG": "XLC",
        "HON": "XLI", "JPM": "XLF", "NVDA": "XLK", "PG": "XLP", "SKHY": "XLK", "VRT": "XLI",
        "XOM": "XLE", "ZBANK": "XLF", "ZBAD": "XLU", "ZZTEST": "",
    }
    assert {ticker: row["code"] for ticker, row in rows.items()} == expected
    assert rows["ZBAD"]["industry"] == ""
    assert rows["NVDA"]["industry"] == "Semiconductors"
    assert rows["GLD"]["industry"] == "Commodity Funds"


def test_unknown_classification_persists_using_provider_taxonomy(monkeypatch):
    import globe_sectors
    import intel_engine

    monkeypatch.setattr(intel_engine, "_yahoo_company_info", lambda _: {
        "sector": "Consumer Defensive", "industry": "Food Distribution", "quoteType": "EQUITY",
    })
    globe_sectors._resolve_batch(["ZFOD"])
    row = globe_sectors.classifications_for(["ZFOD"])["ZFOD"]
    assert (row["code"], row["sector"], row["industry"]) == ("XLP", "Consumer Staples", "Food Distribution")



def test_all_ten_reported_symbols_resolve_and_empty_sectors_remain_browsable():
    expected = {
        "AKAM": "XLK", "JBHT": "XLI", "NOK": "XLK", "NTRA": "XLV", "PAYX": "XLI",
        "PNC": "XLF", "RVMD": "XLV", "SHW": "XLB", "SPGI": "XLF", "VLO": "XLE",
    }
    rows = classify_tickers(expected, {}, {})
    assert {ticker: row["code"] for ticker, row in rows.items()} == expected
    assert all(row["industry"] for row in rows.values())
    result = build_map(rows, sector="XLP")
    assert result["missing"] == 0
    assert len([sector for sector in result["sectors"] if sector["code"].startswith("XL")]) == 11
    assert result["selected"]["name"] == "Consumer Staples"
    assert result["selected"]["count"] == 0
    assert result["sections"] == []
