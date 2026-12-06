"""Share counts (cover page + split-adjusted history), the company peek, and the search jumps."""
import os
from unittest.mock import patch

os.environ.setdefault("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")

import business_overview
import fundamentals_engine as fe
import report_card as rc
from test_edgar_pipeline import _Resp
from test_full_history import _engine_facts


def _with_cover(facts, rows):
    facts["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": rows}}}
    return facts


def _fetch(facts):
    with patch.object(fe, "_edgar_cik", return_value=("0000319201", "KLA")), \
         patch.object(fe._req_module, "get", return_value=_Resp(facts)):
        return fe.fetch_fundamentals_edgar("KLAC")


def test_cover_shares_sum_share_classes_from_the_newest_filing():
    facts = _with_cover(_engine_facts(), [
        {"end": "2026-04-20", "val": 133e6, "accn": "a1", "filed": "2026-04-25", "form": "10-Q"},
        {"end": "2026-07-20", "val": 100e6, "accn": "a2", "filed": "2026-07-28", "form": "10-K"},
        {"end": "2026-07-20", "val": 31e6, "accn": "a2", "filed": "2026-07-28", "form": "10-K"}])
    raw = _fetch(facts)
    assert raw["shares_outstanding"] == {"value": 131e6, "as_of": "2026-07-20", "form": "10-K", "classes": 2}
    assert fe.score_fundamentals(raw)["shares_outstanding"]["value"] == 131e6


def test_shares_block_reads_buybacks_and_dilution():
    up = {"shares": [(f"{y}-12-31", 100 * 1.03 ** i) for i, y in enumerate(range(2014, 2026))]}
    s = rc.shares_block({"shares_outstanding": {"value": 140.0, "as_of": "2026-10-01"}}, up)
    assert s["verdict"] == "Diluting owners" and s["tone"] == "bad" and s["now_fmt"] == "140"
    down = {"shares": [(f"{y}-12-31", 100 * 0.98 ** i) for i, y in enumerate(range(2018, 2026))]}
    assert rc.shares_block({}, down)["verdict"] == "Buying back shares"
    assert not rc.shares_block({}, {"shares": []})["available"]
    assert rc._count(3.22e9) == "3.22B" and rc._count(131e6) == "131.0M"


def test_history_table_has_a_shares_column():
    out = business_overview.annual({"business_history": [
        {"period_end": "2025-12-31", "revenue": 10, "cfo": 3, "capex": 1, "diluted_shares": 110},
        {"period_end": "2024-12-31", "revenue": 9, "cfo": 3, "capex": 1, "diluted_shares": 100}]})
    assert out["rows"][0]["shares"] == 110 and out["rows"][0]["change"]["shares"] == 10
    js = open("static/js/business_overview.js").read()
    assert "'Diluted shares'" in js and "key === 'shares' ? change < 0" in js


def test_scorecard_version_bumped_so_old_cards_rebuild():
    assert fe.SCORECARD_VERSION >= "2026-12-06.1"


def test_company_peek_uses_cache_only(monkeypatch):
    import app as legacy, database
    from test_report_card import _great
    monkeypatch.setattr(database, "get_fundamentals_cache", lambda t: dict(_great(), company_name="Great Co",
                        shares_outstanding={"value": 90.0, "as_of": "2026-10-01"}) if t == "GRT" else None)
    c = legacy.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/company-peek/GRT").get_json()
    assert d["cached"] and d["grade"] == "A" and d["name"] == "Great Co" and d["shares"] == "90"
    assert c.get("/api/company-peek/NONE").get_json() == {"ticker": "NONE", "cached": False}


def test_search_palette_has_company_jumps():
    tpl = open("templates/_workspace_palette.html").read()
    js = open("static/js/workspace.js").read()
    assert 'id="workspace-company-jumps"' in tpl and "data-thesis-url" in tpl and "data-checks-url" in tpl
    for bit in ("splitTopic", "renderJumps", "#report-card", "#buy-price", "#shares", "#history", "/api/company-peek/"):
        assert bit in js
    lab = open("static/js/research_workbench.js").read()
    assert "'report-card':'lab-report-card'" in lab and "'shares':'rc-shares'" in lab


def test_same_page_jumps_close_search_and_scroll():
    """On the page already open, a jump only changes the #hash — the browser
    doesn't navigate, so search must close itself and run the scroll."""
    js = open("static/js/workspace.js").read()
    assert "url.pathname !== location.pathname || url.search !== location.search" in js
    assert "dialog.close();" in js and "window.labJump(hash)" in js
    lab = open("static/js/research_workbench.js").read()
    assert "root.labJump=labJump" in lab and "addEventListener('hashchange'" in lab


def test_topic_words_cover_how_people_ask():
    js = open("static/js/workspace.js").read()
    assert "'price'" in js and "FILLER" in js and "toolNamed" in js


def test_a_company_name_typed_as_a_ticker_redirects_to_the_real_symbol(monkeypatch):
    import app as legacy
    rows = {"TESLA": [{"symbol": "TSLA", "name": "Tesla Inc", "type": "Stock"}],
            "GOOGL": [{"symbol": "GOOGL", "name": "Alphabet Inc", "type": "Stock"}],
            "ZZZZZ": [{"symbol": "ZZZZZ", "name": "", "type": ""}]}
    monkeypatch.setattr(legacy, "_symbol_search_results", lambda q: rows.get(q.upper(), []))
    assert legacy._resolve_name_ticker("TESLA") == "TSLA"
    assert legacy._resolve_name_ticker("GOOGL") is None       # a real 5-letter ticker stays
    assert legacy._resolve_name_ticker("ZZZZZ") is None       # nothing found: leave it
    assert legacy._resolve_name_ticker("NVDA") is None        # under 5 letters: never looked up
    c = legacy.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    for path in ("/research?ticker=TESLA", "/thesis?ticker=tesla&basis=fcf", "/fundamentals?ticker=TESLA&tab=quarter"):
        r = c.get(path)
        assert r.status_code == 302 and "ticker=TSLA" in r.headers["Location"], path
    assert "basis=fcf" in c.get("/thesis?ticker=tesla&basis=fcf").headers["Location"]


def test_search_waits_for_the_name_lookup_before_enter():
    js = open("static/js/workspace.js").read()
    assert "looksLikeName" in js and "enterWaiting = true" in js and "Looking up" in js


def test_every_jump_has_a_landing_spot():
    js = open("static/js/research_workbench.js").read()
    assert "'peers':'rc-peers'" in js and "if(!el&&painted)el=card" in js
    rc_js = open("static/js/report_card.js").read()
    assert 'id="rc-shares"' in rc_js and 'id="rc-peers"' in rc_js
    css = open("static/css/report_card.css").read()
    assert "scroll-margin-top" in css and "#buy-price{scroll-margin-top" in open("static/css/thesis.css").read()


def test_search_remembers_recent_companies():
    js = open("static/js/workspace.js").read()
    for bit in ("tradestaar.recent.", "rememberTicker", "renderRecent", "lab-ticker-recent", "workspace-recent-clear", "RECENT_MAX = 8"):
        assert bit in js, bit
    assert ".workspace-recent-head" in open("static/css/workspace.css").read()
