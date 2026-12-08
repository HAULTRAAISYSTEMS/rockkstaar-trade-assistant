"""Red Alert: breaking-news detection, alerting, the strip API and the card.

Sample stories below are test fixtures shaped like the Dec 7 2026 Tesla /
SpaceX headline; prices are made up for the tests."""
from datetime import datetime, timedelta, timezone

import pytest

import breaking_news as bn
import database
import inbox_feeds

NOW = datetime(2026, 12, 7, 12, 10, tzinfo=timezone.utc)


def story(headline, *, mins=5, source="Reuters", ticker="MARKET", tickers=(), summary=""):
    return {"headline": headline, "summary": summary, "source": source, "ticker": ticker,
            "tickers": list(tickers), "url": "https://example.com/" + source,
            "published_at": (NOW - timedelta(minutes=mins)).isoformat()}


TSLA_DOWN = {"TSLA": {"price": 372.0, "prev_close": 410.65, "change_pct": -9.4},
             "SPCX": {"price": 102.0, "prev_close": 100.0, "change_pct": 2.0}}
FLAT = {"TSLA": {"price": 410.0, "prev_close": 410.65, "change_pct": -0.2}}

MERGER = "Tesla, SpaceX call off merger talks after valuation deadlock"


@pytest.fixture(autouse=True)
def _fresh_seen():
    bn._SEEN.clear()
    yield
    bn._SEEN.clear()


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    database.init_db()
    c = database.get_db()
    yield c
    c.close()


# ── detection ────────────────────────────────────────────────────────────────

def test_event_words():
    assert bn.event_of(MERGER) == "Deal off"
    assert bn.event_of("Acme to acquire Widget Co for $4 billion") == "Deal"
    assert bn.event_of("Boeing CEO steps down amid safety review") == "Leadership"
    assert bn.event_of("Nike cuts full-year guidance") == "Guidance cut"
    assert bn.event_of("FDA approves Lilly obesity pill") == "FDA"
    assert bn.event_of("Five stocks to watch this week") is None


def test_names_become_tickers_without_tags():
    assert bn.tickers_in(story(MERGER)) == ["TSLA", "SPCX"]
    # A bare capitalised word is a ticker only when someone follows it.
    s = story("NEW CEO AT ACME (ACME) as SEC opens probe")
    assert bn.tickers_in(s) == ["ACME"]
    assert "NOW" in bn.tickers_in(story("ServiceNow: NOW jumps"), known={"NOW"})
    # A company named only in the summary is not what the story is about.
    assert bn.tickers_in(story("KLA to acquire inspection startup", tickers=["KLAC"],
                               summary="The deal, unlike Tesla's, closes this quarter.")) == ["KLAC"]


def test_event_plus_price_move_is_breaking():
    out = bn.evaluate([story(MERGER)], quotes=TSLA_DOWN, now=NOW, known={"TSLA"})
    assert len(out) == 1
    s = out[0]
    assert s["tickers"] == ["TSLA", "SPCX"]
    assert {r["key"] for r in s["reasons"]} == {"event", "price"}
    assert any("TSLA -9.4%" in r["text"] for r in s["reasons"])


def test_event_alone_is_just_news():
    assert bn.evaluate([story(MERGER)], quotes=FLAT, now=NOW) == []


def test_two_sources_plus_event_is_breaking_even_before_price_moves():
    stories = [story(MERGER), story("Tesla and SpaceX end merger talks over valuation", source="Bloomberg", mins=3)]
    out = bn.evaluate(stories, quotes=FLAT, now=NOW)
    assert len(out) == 1 and {r["key"] for r in out[0]["reasons"]} == {"event", "sources"}
    assert out[0]["sources"] == ["Bloomberg", "Reuters"]


def test_big_move_and_two_sources_without_event_word():
    stories = [story("Tesla shares slide in premarket", ticker="TSLA"),
               story("Tesla shares slide sharply in premarket trading", ticker="TSLA", source="CNBC")]
    out = bn.evaluate(stories, quotes=TSLA_DOWN, now=NOW)
    assert len(out) == 1 and {r["key"] for r in out[0]["reasons"]} == {"price", "sources"}


def test_old_stories_are_never_breaking():
    assert bn.evaluate([story(MERGER, mins=60 * 5)], quotes=TSLA_DOWN, now=NOW) == []


def test_move_since_headline_counts():
    s = [story(MERGER)]
    assert bn.evaluate(s, quotes=FLAT, now=NOW) == []        # first sighting: baseline 410
    later = {"TSLA": {"price": 395.0, "prev_close": 396.0, "change_pct": -0.3}}   # -3.7% since
    out = bn.evaluate(s, quotes=later, now=NOW)
    assert out and any(r["key"] == "price" and "-3.7%" in r["text"] for r in out[0]["reasons"])


# ── storage + alerting ───────────────────────────────────────────────────────

def test_consider_stores_once_and_alerts_followers_and_holders(db):
    added, pushed = [], []
    add = lambda kind, title, body, **k: added.append((kind, title, k)) or True
    push = lambda uid, payload: pushed.append((uid, payload))
    by = {"TSLA": {1, 2}, "SPCX": {2}}
    new = bn.consider([story(MERGER)], now=NOW, quotes=TSLA_DOWN, by=by, conn=db, add=add, push=push)
    assert len(new) == 1
    assert sorted(k["user_id"] for _, _, k in added) == [1, 2]
    kind, title, k = added[0]
    assert kind == "news" and k["severity"] == "danger" and title.startswith("🚨 BREAKING")
    assert k["url"] == f"/breaking/{new[0]['id']}"
    assert any("TSLA · SPCX" in t for _, t, kk in added if kk["user_id"] == 2)
    assert [u for u, _ in pushed] == [1, 2] and pushed[0][1]["tag"].startswith("breaking-")
    # Seen again (a later run, another outlet): stored once, no second alert.
    again = bn.consider([story(MERGER), story("Tesla, SpaceX call off merger talks", source="AP", mins=2)],
                        now=NOW, quotes=TSLA_DOWN, by=by, conn=db, add=add, push=push)
    assert again == [] and len(added) == 2
    stored = bn.get(new[0]["id"], conn=db)
    assert "AP" in stored["sources"] and any(r["key"] == "sources" for r in stored["reasons"])
    assert [s["id"] for s in bn.recent(conn=db, now=NOW)] == [new[0]["id"]]


def test_nobody_following_still_stored_for_the_strip(db):
    added = []
    new = bn.consider([story(MERGER)], now=NOW, quotes=TSLA_DOWN, by={}, conn=db,
                      add=lambda *a, **k: added.append(a) or True, push=lambda *a: None)
    assert new and added == [] and bn.recent(conn=db, now=NOW)


def test_card_shows_what_it_means_for_your_shares():
    s = {"tickers": ["TSLA", "SPCX"], "base_prices": {"TSLA": 380.0}}
    c = bn.card(s, quotes=TSLA_DOWN, held={"TSLA": 12})
    tsla = c["rows"][0]
    assert tsla["shares"] == 12 and tsla["impact"] == pytest.approx(12 * (372.0 - 410.65), abs=0.01)
    assert tsla["since_pct"] == pytest.approx((372 / 380 - 1) * 100)
    assert c["rows"][1]["impact"] is None and c["total_impact"] == tsla["impact"]
    assert bn.card(s, quotes=TSLA_DOWN, held={})["total_impact"] is None


def test_held_mover_with_no_headline_gets_a_heads_up():
    added = []
    add = lambda kind, title, body, **k: added.append((kind, title, k)) or True
    holdings = {1: {"TSLA": 12.0, "KLAC": 3.0, "ADSK": 10.0}}
    quotes = {"TSLA": {"change_pct": -9.4}, "KLAC": {"change_pct": 6.1}, "ADSK": {"change_pct": -1.0}}
    news = {"TSLA": [story(MERGER, ticker="TSLA")], "KLAC": [story("KLA old item", mins=60 * 8)]}
    flagged = bn.movers_without_news(now=NOW, holdings=holdings, quotes=quotes,
                                     news_for=lambda t: news.get(t, []), add=add)
    assert flagged == ["KLAC"]
    kind, title, k = added[0]
    assert kind == "position" and "KLAC up 6.1%" in title and k["key"].startswith("nohead|KLAC|")


# ── feed coverage ────────────────────────────────────────────────────────────

def test_feed_rotates_through_every_ticker_and_holdings_go_first():
    followers = {f"T{i:02d}": [1] for i in range(100)}
    followers["TSLA"] = [1]
    store = {}
    get, put = store.get, store.__setitem__
    seen = set()
    for _ in range(4):
        batch = inbox_feeds.pick_tickers(followers, priority={"TSLA"}, get=get, put=put)
        assert batch[0] == "TSLA" and len(batch) == inbox_feeds.MAX_TICKERS
        seen.update(batch)
    assert seen == set(followers)      # 101 tickers covered in 3 runs of 40


def test_market_headline_reaches_followed_ticker_outside_this_batch():
    watch = {1: {f"A{i:02d}" for i in range(60)} | {"TSLA"}}
    added = []
    add = lambda kind, title, body, **k: added.append((title, k)) or True
    market = [{"headline": MERGER, "ticker": "TSLA", "impact": "CRITICAL", "source": "Reuters",
               "published_at": (NOW - timedelta(minutes=3)).isoformat()}]
    inbox_feeds.news(watch, now=NOW, ticker_news=lambda t: [], market_news=lambda: market, add=add)
    assert any(MERGER in t for t, _ in added)


def test_feed_hands_stories_to_the_breaking_detector():
    got = []
    watch = {1: {"TSLA"}}
    inbox_feeds.news(watch, now=NOW, ticker_news=lambda t: [story(MERGER, ticker="TSLA")],
                     market_news=lambda: [], add=lambda *a, **k: True, consider=got.extend)
    assert got and got[0]["headline"] == MERGER


# ── routes ───────────────────────────────────────────────────────────────────

def _client(monkeypatch, db):
    import web_app
    monkeypatch.setattr(bn, "holdings_by_user", lambda force=False: {1: {"TSLA": 12.0}})
    monkeypatch.setattr(bn, "followers", lambda conn=None: {"TSLA": {1}})
    monkeypatch.setattr(bn, "_quotes", lambda tickers: TSLA_DOWN)
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    return c


def test_api_and_card_page(monkeypatch, db):
    real_now = datetime.now(timezone.utc)
    live = dict(story(MERGER), published_at=(real_now - timedelta(minutes=5)).isoformat())   # relative to the clock, not NOW
    bn.consider([live], now=real_now - timedelta(minutes=1), quotes=TSLA_DOWN,
                by={}, conn=db, add=lambda *a, **k: True, push=lambda *a: None)
    sid = bn.recent(conn=db)[0]["id"]
    real_recent, real_get = bn.recent, bn.get
    monkeypatch.setattr(bn, "recent", lambda hours=6, conn=None, now=None: real_recent(hours, conn=db))
    monkeypatch.setattr(bn, "get", lambda i, conn=None: real_get(i, conn=db))
    c = _client(monkeypatch, db)
    r = c.get("/api/breaking")
    assert r.status_code == 200, r.data[:300]
    s = r.get_json()["stories"][0]
    assert s["mine"] and s["card"]["total_impact"] == pytest.approx(12 * (372 - 410.65), abs=0.01)
    page = c.get(f"/breaking/{sid}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert MERGER in html and "Price reaction" in html and "−$464" in html and "Report card" in html
    assert c.get("/breaking/deadbeef00").status_code == 302


def test_strip_is_on_every_page_for_signed_in_users(monkeypatch, db):
    c = _client(monkeypatch, db)
    html = c.get("/discounts").get_data(as_text=True)
    assert 'id="ra-strip"' in html and "js/breaking.js" in html and "css/breaking.css" in html


def test_push_without_a_second_inbox_record(monkeypatch):
    import browser_push
    recorded = []
    monkeypatch.setattr(browser_push, "_inbox_from_payload", lambda *a, **k: recorded.append(a))

    class _C:
        def execute(self, *a):
            return self
        def fetchall(self):
            return []
        def commit(self):
            pass
    browser_push.send_to_user(1, {"title": "t"}, conn=_C(), record=False)
    assert recorded == []
    browser_push.send_to_user(1, {"title": "t"}, conn=_C())
    assert len(recorded) == 1


def test_strip_items_keep_their_width():
    """Dec 7 2026: a site-wide max-width squeezed the crawl to the strip's width,
    so long headlines overlapped the next story."""
    css = open("static/css/breaking.css", encoding="utf-8").read()
    assert ".ra-strip .ra-strip-track{display:flex;flex-wrap:nowrap;gap:2.2rem;width:max-content;max-width:none;min-width:max-content}" in css
    assert ".ra-strip .ra-item{flex:none;max-width:none;}" in css
