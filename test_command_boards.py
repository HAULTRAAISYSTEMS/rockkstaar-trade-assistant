"""Sections added inside existing Command Center cards (command_boards.js)."""
import os

os.environ.setdefault("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")
os.environ.setdefault("APP_PASSWORD", "Testpass123!")


def _client(monkeypatch):
    import app as legacy
    monkeypatch.setattr(legacy, "_auth_required", lambda: False, raising=False)
    c = legacy.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    return legacy, c


def test_macro_board_reads_closes_and_scales_the_yield(monkeypatch):
    import market_engine
    legacy, c = _client(monkeypatch)
    legacy._MACRO_BOARD.update(at=0.0, data=None)
    series = {"^TNX": [41.0, 41.2, 41.5, 41.4, 41.6, 41.8, 41.8], "DX-Y.NYB": [103.5, 104.0],
              "CL=F": [72.0, 71.0], "GC=F": [4000.0, 4100.0], "BTC-USD": []}
    monkeypatch.setattr(market_engine, "_fetch_prices_chart", lambda syms, period="1mo": series)
    d = c.get("/api/command/macro").get_json()
    rows = {r["symbol"]: r for r in d["rows"]}
    assert d["ok"] and abs(rows["^TNX"]["price"] - 4.18) < 1e-9          # 41.8 → 4.18%
    assert abs(rows["^TNX"]["chg_5d"] - 0.06) < 1e-9 and len(rows["^TNX"]["spark"]) == 7
    assert rows["BTC-USD"]["price"] is None and abs(rows["GC=F"]["pct_1d"] - 2.5) < 1e-9
    legacy._MACRO_BOARD.update(at=0.0, data=None)


def test_movers_and_holding_sectors(monkeypatch):
    import market_engine
    legacy, c = _client(monkeypatch)
    monkeypatch.setattr(legacy, "get_user_tracked_tickers", lambda uid: ["AAA", "BBB", "CCC", "DDD"])
    monkeypatch.setattr(market_engine, "live_quotes", lambda syms: {
        "AAA": {"change_pct": 4.2, "price": 10}, "BBB": {"change_pct": -3.1, "price": 20},
        "CCC": {"change_pct": 0.5, "price": 30}})
    d = c.get("/api/command/movers").get_json()
    assert [r["ticker"] for r in d["up"]] == ["AAA", "CCC"] and [r["ticker"] for r in d["down"]] == ["BBB"]
    assert d["count"] == 3 and d["tracked"] == 4
    s = c.get("/api/command/holding-sectors?tickers=NVDA,KLAC,ZZZZ").get_json()["sectors"]
    assert s["NVDA"]["etf"] == "SMH" and s["KLAC"]["etf"] == "SMH" and s["ZZZZ"]["etf"] is None


def test_sections_live_inside_the_existing_cards():
    tpl = open("templates/liquidity.html", encoding="utf-8").read()
    brief = tpl[tpl.index('id="ai-brief-card"'):tpl.index('cc-picks cmd27-card')]
    assert 'id="cb-heat"' in brief and 'id="cb-hold"' in brief
    econ = tpl[tpl.index('cmd27-card cmd27-events'):]
    econ = econ[:econ.index("</section>")]
    assert 'id="cb-macro"' in econ and 'id="cb-movers"' in econ and "Economy &amp; Markets This Week" in econ
    js = open("static/js/command_boards.js", encoding="utf-8").read()
    for url in ("/api/today/breadth", "/api/command/macro", "/api/command/movers", "/api/command/holding-sectors", "/api/wealth/mcff-status"):
        assert url in js


def test_sector_tiles_are_shown_once_the_briefing_only_summarises_them():
    import pathlib
    js = pathlib.Path("static/js/command_boards.js").read_text()
    css = pathlib.Path("static/css/command_center_picture.css").read_text()
    page = pathlib.Path("templates/liquidity.html").read_text()
    assert "cb-tile" not in js and "cb-tile" not in css       # no second grid of the same eleven sector funds
    assert "data-cb-go" in js and 'id="globe-intelligence"' in page   # the pointer to the one copy exists
    assert 'id="cb-heat"' in page
