"""Short tickers like DE must find their company, offline, whatever the outside symbol service returns."""
import os
os.environ.setdefault("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")
import pytest

import company_directory as cd

SEC = {str(i): {"ticker": t, "title": n} for i, (t, n) in enumerate([
    ("NVDA", "NVIDIA CORP"), ("AAPL", "Apple Inc."), ("DE", "DEERE & CO"), ("DECK", "DECKERS OUTDOOR CORP"),
    ("DELL", "Dell Technologies Inc."), ("BRK-B", "BERKSHIRE HATHAWAY INC"), ("CAT", "CATERPILLAR INC"),
    ("TER", "TERADYNE, INC"), ("APP", "AppLovin Corp"), ("DEO", "DIAGEO PLC"), ("D", "DOMINION ENERGY, INC"),
])}


@pytest.fixture(autouse=True)
def directory():
    old = cd._ROWS
    cd.set_rows(SEC)
    yield
    cd._ROWS = old


def test_a_two_letter_ticker_is_found_first_with_its_company_name():
    rows = cd.search("de")
    assert rows[0] == {"symbol": "DE", "name": "Deere & Co", "type": "Stock"}
    assert {r["symbol"] for r in rows} >= {"DE", "DECK", "DELL", "DEO"}


@pytest.mark.parametrize("q,sym", [("cat", "CAT"), ("ter", "TER"), ("app", "APP"), ("d", "D"), ("brk.b", "BRK.B")])
def test_tickers_that_start_a_tool_word_still_resolve(q, sym):
    assert cd.search(q)[0]["symbol"] == sym


def test_company_names_match_by_word_start():
    assert [r["symbol"] for r in cd.search("deere")][:1] == ["DE"]
    assert "NVDA" in [r["symbol"] for r in cd.search("nvidia")]
    assert "BRK.B" in [r["symbol"] for r in cd.search("berkshire hath")]
    assert cd.search("zzzzqq") == []


def test_share_classes_use_a_dot_and_bad_rows_are_skipped():
    rows = cd.build({"0": {"ticker": "BRK-B", "title": "X"}, "1": {"ticker": "", "title": "Y"}, "2": {"ticker": "TOOLONGTICKER", "title": "Z"}})
    assert [r[0] for r in rows] == ["BRK.B"]


def test_not_ready_returns_nothing_instead_of_blocking(monkeypatch):
    cd._ROWS = None
    monkeypatch.setattr(cd, "ensure_loaded", lambda: None)
    assert cd.search("de") == [] and not cd.ready()


def test_symbol_search_merges_the_directory_when_the_outside_service_misses(monkeypatch):
    import app
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    app._SYMBOL_SEARCH.clear()
    rows = app._symbol_search_results("de")
    assert rows[0]["symbol"] == "DE" and rows[0]["name"] == "Deere & Co"
    assert "DECK" in [r["symbol"] for r in rows]
    app._SYMBOL_SEARCH.clear()
    assert app._symbol_search_results("nvidia")[0]["symbol"] == "NVDA"


def test_results_are_not_cached_before_the_directory_is_ready(monkeypatch):
    import app
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    app._SYMBOL_SEARCH.clear()
    cd._ROWS = None
    monkeypatch.setattr(cd, "ensure_loaded", lambda: None)
    app._symbol_search_results("de")
    assert "de" not in app._SYMBOL_SEARCH


def test_search_box_treats_short_letters_as_a_company_first():
    src = open("static/js/workspace.js").read()
    assert "const tickerLike = /^\\$?[A-Za-z]{1,5}$/.test(raw);" in src
    assert "tickerLike ? toolTitleWord(lower, destinations)" in src


def test_every_member_page_in_the_navigation_is_also_searchable():
    import re
    nav = open("templates/_elite_navigation.html").read()
    pal = open("templates/_workspace_palette.html").read()
    in_nav = set(re.findall(r"url_for\('([\w.]+)'", nav))
    searchable = set(re.findall(r"\('([\w.]+)', '", pal))
    skip = {"logout", "static", "refresh_all", "api_live_status"}             # actions, assets and admin-only pages
    missing = {e for e in in_nav - searchable - skip if not e.startswith("admin_") and e != "live_research.admin_page"}
    assert not missing, f"pages in the navigation that search cannot find: {sorted(missing)}"
