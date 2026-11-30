"""Setup Pipeline: the scanner's lists live on their own page; Watchlists keeps
only the user's own lists and shows where the scanner has each stock."""
import json

import pytest


@pytest.fixture
def pipe(monkeypatch):
    import app as legacy
    import web_app
    lists = {1: {"id": 1, "name": "BUY & HOLD", "user_id": 1},
             2: {"id": 2, "name": "A+ READY", "user_id": 1},
             3: {"id": 3, "name": "SETUPS FORMING", "user_id": 1},
             4: {"id": 4, "name": "AVOID / BLOCKED", "user_id": 1}}
    members = {1: ["NVDA", "KLAC"], 2: ["NVDA"], 3: ["AMD", "NVDA"], 4: ["KLAC"]}
    settings = {}

    monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: list(lists.values()))
    monkeypatch.setattr(legacy, "get_active_wl_id", lambda: 2)  # a scanner list was active
    monkeypatch.setattr(legacy, "get_watchlist_by_id", lambda wl: lists.get(wl))
    monkeypatch.setattr(legacy, "get_watchlist_stocks", lambda wl: list(members.get(wl, [])))
    monkeypatch.setattr(legacy, "get_watchlist_structure", lambda wl: {"sections": [], "unsectioned": list(members[wl])})
    monkeypatch.setattr(legacy, "get_price_alerts", lambda uid: [])
    monkeypatch.setattr(legacy, "_zone_preload", lambda tickers, quotes: {})
    monkeypatch.setattr(legacy, "get_user_setting", lambda uid, k, d=None: settings.get(k, d))
    monkeypatch.setattr(legacy, "set_user_setting", lambda uid, k, v: settings.__setitem__(k, v))
    monkeypatch.setattr(legacy, "get_all_stock_data", lambda: [
        {"ticker": t, "current_price": 100.0, "prev_close": 98.0, "earnings_date": None}
        for t in ("NVDA", "KLAC", "AMD")])
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    return c, members, settings


def test_watchlists_page_shows_only_personal_lists(pipe):
    c, _m, _s = pipe
    html = c.get("/watchlists").get_data(as_text=True)
    tabs = html.split('class="te-watch-tabs"', 1)[1].split("</div>", 1)[0]
    assert "BUY &amp; HOLD" in tabs
    assert "A+ READY" not in tabs and "SETUPS FORMING" not in tabs
    assert "Setup Pipeline" in tabs


def test_personal_rows_carry_the_scanner_chip(pipe):
    c, _m, _s = pipe
    html = c.get("/watchlists").get_data(as_text=True)
    assert 'te-pp-chip is-ready' in html and "/pipeline#lane-ready" in html  # NVDA: best lane wins
    assert 'te-pp-chip is-avoid' in html  # KLAC


def test_pipeline_lanes_best_to_worst_and_no_duplicates(pipe):
    c, _m, settings = pipe
    html = c.get("/pipeline").get_data(as_text=True)
    order = [html.index('id="lane-' + k + '"') for k in ("ready", "forming", "trend", "extended", "avoid")]
    assert order == sorted(order)
    forming = html.split('id="lane-forming"', 1)[1].split('id="lane-trend"', 1)[0]
    assert 'data-ticker="AMD"' in forming and 'data-ticker="NVDA"' not in forming
    assert json.loads(settings["pipeline_seen"]) == {"NVDA": "ready", "AMD": "forming", "KLAC": "avoid"}


def test_pipeline_marks_lane_changes_since_last_visit(pipe):
    c, members, settings = pipe
    settings["pipeline_seen"] = json.dumps({"NVDA": "forming", "KLAC": "ready"})
    html = c.get("/pipeline").get_data(as_text=True)
    assert "pp-move up" in html      # NVDA forming → ready
    assert "pp-move down" in html    # KLAC ready → avoid
    assert "pp-move new" in html     # AMD wasn't there last time
    assert "2 changed lane" in html


def test_pipeline_is_in_the_terminal_menu(pipe):
    c, _m, _s = pipe
    html = c.get("/pipeline").get_data(as_text=True)
    assert "Setup Pipeline" in html and 'href="/pipeline"' in html
