"""Radar breaking news: classification, transparent scoring, dedupe and
recycled detection, the stream handler, before-the-move and the feed route.

Every headline, ticker and number below is a made-up fixture."""
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

import database
import radar
import radar_news as rn

NOW = datetime(2026, 12, 14, 14, 0, tzinfo=timezone.utc)      # 9:00 ET


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(radar, "DIR", tmp_path / "radar")
    database.init_db()
    c = database.get_db()
    yield c
    c.close()


def msg(i, headline, syms=("XYZQ",), minutes_ago=1, summary=""):
    t = (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")
    return {"T": "n", "id": i, "headline": headline, "summary": summary, "source": "benzinga",
            "url": f"https://news.example/{i}", "symbols": list(syms), "created_at": t, "updated_at": t}


@pytest.mark.parametrize("headline,cat,direction", [
    ("XYZQ Receives FDA Approval For Lead Candidate", "fda_approval", "bullish"),
    ("XYZQ Gets Complete Response Letter From FDA", "fda_negative", "bearish"),
    ("XYZQ Phase 2 Trial Met Its Primary Endpoint", "trial_positive", "bullish"),
    ("XYZQ Awarded $12 Million U.S. Army Contract", "gov_contract", "bullish"),
    ("XYZQ Announces Pricing Of $8 Million Public Offering", "offering", "bearish"),
    ("XYZQ Announces 1-for-20 Reverse Stock Split", "reverse_split", "bearish"),
    ("XYZQ Agrees To Be Acquired By BigCo For $4.10 Per Share", "acquisition_target", "bullish"),
    ("XYZQ Enters Strategic Partnership With MegaCorp", "partnership", "bullish"),
    ("XYZQ Granted U.S. Patent For Battery Design", "patent", "bullish"),
    ("XYZQ Receives Nasdaq Minimum Bid Price Deficiency Notice", "going_concern", "bearish"),
    ("XYZQ Q3 EPS Beats Estimates, Raises Guidance", "earnings_beat", "bullish"),
    ("XYZQ Hosts Annual Shareholder Meeting", "other", "neutral"),
])
def test_classification(headline, cat, direction):
    c = rn.classify(headline)
    assert (c["category"], c["direction"]) == (cat, direction)


def test_dollar_amounts_ignore_share_prices():
    assert rn.dollar_amounts("Awarded $12 Million contract; stock at $3.10") == [12e6]
    assert rn.dollar_amounts("a $1.2B deal and a $450,000 order") == [1.2e9, 450_000]


def test_score_is_explainable_and_sized_against_the_company():
    s = rn.score({"headline": "XYZQ Awarded $12 Million U.S. Army Contract",
                  "published_at": (NOW - timedelta(seconds=40)).isoformat()},
                 now=NOW, market_cap=30e6, float_shares=6e6)
    names = {p["name"]: p["points"] for p in s["parts"]}
    assert names["Category: Government contract"] == 28
    assert names["Size vs. company"] == 22                  # $12M is 40% of a $30M company
    assert names["Freshness"] == 15 and names["Float"] == 10
    assert s["score"] == 75 and s["confidence"] == "high" and s["significance"] == pytest.approx(.4)
    assert "not a probability" in s["note"]
    # Unknown company size is not scored, and says so.
    u = rn.score({"headline": "XYZQ Awarded $12 Million U.S. Army Contract", "published_at": NOW.isoformat()}, now=NOW)
    size = next(p for p in u["parts"] if p["name"] == "Size vs. company")
    assert size["points"] == 0 and "unknown" in size["why"]
    assert next(p for p in u["parts"] if p["name"] == "Float")["why"] == "float unknown, not scored"
    # Recycled and commentary are capped.
    r = rn.score({"headline": "XYZQ Receives FDA Approval", "published_at": NOW.isoformat(), "recycled_of": "9"}, now=NOW)
    assert r["score"] <= 20 and "recycled" in r["flags"]
    o = rn.score({"headline": "XYZQ Announces Closing Of $5 Million Registered Direct Offering"}, now=NOW)
    assert o["dilution"] == "confirmed" and o["direction"] == "bearish"
    assert rn.score({"headline": "XYZQ Files Shelf Registration"}, now=NOW)["dilution"] == "potential"


def test_ingest_dedupes_updates_and_flags_recycled_and_commentary(conn, monkeypatch):
    class FeedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (NOW + timedelta(days=2)).astimezone(tz)

    monkeypatch.setattr(rn, "datetime", FeedClock)
    ctx = lambda syms: {"XYZQ": {"price": 3.00, "volume": 100_000, "gain_pct": 0.5}}
    s, new = rn.ingest(msg(1, "XYZQ Awarded $12 Million U.S. Army Contract"), now=NOW, conn=conn, context=ctx)
    assert new and s["prices"]["XYZQ"]["price"] == 3.00 and s["prices"]["XYZQ"]["at_publication"]
    assert s["prices"]["_latency_s"] == 60.0
    # Benzinga revises the same story: updated in place, not new, detection price kept.
    s2, new2 = rn.ingest(msg(1, "XYZQ Awarded $12 Million U.S. Army Contract (Updated)"), now=NOW + timedelta(minutes=3),
                         conn=conn, context=lambda syms: {"XYZQ": {"price": 3.60}})
    assert not new2 and s2["prices"]["XYZQ"]["price"] == 3.00
    # Same news re-run two days later under a new id: recycled.
    s3, new3 = rn.ingest(msg(2, "XYZQ Awarded $12 Million US Army Contract"), now=NOW + timedelta(days=2), conn=conn)
    assert new3 and s3["recycled_of"] == "1" and s3["analysis"]["score"] <= 20
    # Same words, different ticker: not recycled.
    s4, _ = rn.ingest(msg(3, "ABCQ Awarded $12 Million U.S. Army Contract", syms=("ABCQ",)), now=NOW, conn=conn)
    assert s4["recycled_of"] is None
    # "Why is ... moving" commentary and mover lists are not catalysts.
    s5, _ = rn.ingest(msg(4, "Why XYZQ Stock Is Soaring Today"), now=NOW, conn=conn)
    assert s5["commentary"]
    idx = rn.index(72, conn)
    assert idx["XYZQ"]["story_id"] == "1" and idx["ABCQ"]["label"] == "Government contract"
    assert rn.get("1", conn)["headline"].endswith("(Updated)")


def test_before_the_move_and_feed_item(conn, monkeypatch):
    # Use the same clock for the 24-hour lookup and both dated news fixtures.
    class FeedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (NOW + timedelta(minutes=2)).astimezone(tz)

    monkeypatch.setattr(rn, "datetime", FeedClock)
    rn.ingest(msg(10, "XYZQ Awarded $40 Million Department of Defense Contract"), now=NOW, conn=conn,
              context=lambda syms: {"XYZQ": {"price": 4.00, "volume": 50_000, "float": 5e6, "market_cap": 40e6}})
    rn.ingest(msg(11, "MOVQ Receives FDA Approval", syms=("MOVQ",)), now=NOW, conn=conn,
              context=lambda syms: {"MOVQ": {"price": 2.00, "volume": 10_000}})
    rows = {"XYZQ": {"symbol": "XYZQ", "price": 4.04, "volume": 400_000, "gain_pct": 1.0, "rvol": 6.0,
                     "float_info": {"float": 5e6}, "spread_pct": 0.5, "spread_state": "ok"},
            "MOVQ": {"symbol": "MOVQ", "price": 2.50, "volume": 90_000, "gain_pct": 25.0}}
    items = [rn.feed_item(s, rows, NOW + timedelta(minutes=2)) for s in rn.recent(24, conn)]
    x = next(i for i in items if i["lead"] == "XYZQ")
    assert x["move_since_pct"] == 1.0 and x["volume_since"] == 350_000 and x["float"] == 5e6
    assert x["price_at_detect"] == 4.00 and x["price_is_publication"]
    crit = radar.clean_criteria({})
    assert not rn.before_the_move([dict(x, move_since_pct=None), dict(x, move_since_pct=-4)], crit)
    before = rn.before_the_move(items, crit)
    assert [b["lead"] for b in before] == ["XYZQ"]           # MOVQ already ran +25% since the news


def test_stream_handler_and_backfill(conn, monkeypatch):
    got = []
    st = rn.Stream(connect=lambda: None, on_new=got.append, backfill_fn=lambda: 0, clock=lambda: 1000.0)
    # handle() goes through the real ingest, on this test connection.
    real = rn.ingest
    monkeypatch.setattr(rn, "ingest", lambda m, **kw: real(m, conn=conn, now=NOW, context=None))
    raw = json.dumps([{"T": "success", "msg": "subscribed"}, msg(20, "XYZQ Receives FDA Approval"),
                      msg(20, "XYZQ Receives FDA Approval")])
    assert st.handle(raw) == 1 and got[0]["id"] == "20"
    assert rn.status()["last_message_at"] == 1000.0
    assert st.handle("not json") == 0
    # REST backfill (oldest first) fills a gap; already-seen ids are not new.
    assert rn.backfill(lambda: [msg(22, "XYZQ Phase 3 Met Primary Endpoint"), msg(20, "XYZQ Receives FDA Approval")],
                       now=NOW, conn=conn) == 1


def test_stream_reconnect_records_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(radar, "DIR", tmp_path / "radar")

    def boom():
        raise RuntimeError("auth failed (402)")
    st = rn.Stream(connect=boom, backfill_fn=lambda: 0, clock=lambda: 5.0)
    st.run_once()
    s = rn.status()
    assert s["connected"] is False and "auth failed" in s["error"] and s["last_error_at"] == 5.0


def test_scanner_uses_stream_stories_as_catalysts(monkeypatch, tmp_path):
    import radar_data
    monkeypatch.setattr(radar, "DIR", tmp_path / "radar")
    sc = radar.Scanner(quotes=lambda s: {}, universe=lambda: [], news_for=lambda t: [], halts_fetch=lambda: "",
                       clock=lambda: 100.0, add=None, push=lambda *a: None)
    sc.rows["XYZQ"] = {"symbol": "XYZQ", "price": 3.0, "gain_pct": 0.5, "rvol": 1.0}
    sc.news_index = lambda: {"XYZQ": {"headline": "XYZQ Awarded Contract", "published_at": NOW.isoformat()}}
    sc.check_news()
    assert sc.rows["XYZQ"]["catalyst"]["headline"] == "XYZQ Awarded Contract" and sc.rows["XYZQ"]["catalyst_checked"] == 100.0


def test_ai_review_is_capped_and_never_invents(monkeypatch):
    class Block:
        text = '{"category": "gov_contract", "direction": "bullish", "why_it_matters": "Large vs. revenue.", ' \
               '"genuinely_new": true, "dilution_risk": "unknown", "evidence": ["$12 Million"], "confidence": "medium", "price_target": 9}'

    class Client:
        calls = 0

        class messages:
            @staticmethod
            def create(**kw):
                Client.calls += 1
                assert "never invent numbers" in kw["system"] and "probability" in kw["system"]
                return type("R", (), {"content": [Block()]})()
    rn._ai_times.clear()
    monkeypatch.setattr(rn, "AI_MAX_PER_HOUR", 2)
    story = {"symbols": ["XYZQ"], "headline": "XYZQ Awarded $12 Million Army Contract"}
    r = rn.ai_review(story, client=Client)
    assert r["direction"] == "bullish" and "price_target" not in r and r["model"].startswith("AI review")
    rn.ai_review(story, client=Client)
    assert rn.ai_review(story, client=Client) is None and Client.calls == 2     # capped per hour
    rn._ai_times.clear()


def test_news_route(monkeypatch, conn):
    import web_app
    # The route judges freshness against the real clock, so the story is stamped
    # one minute before the real clock, not the fixed NOW used by the other tests.
    real = datetime.now(timezone.utc)
    m = msg(30, "XYZQ Awarded $40 Million Department of Defense Contract")
    m["created_at"] = m["updated_at"] = (real - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    rn.ingest(m, now=real, conn=conn, context=lambda syms: {"XYZQ": {"price": 4.0, "volume": 1000}})
    radar._write(radar.DIR / radar.SNAPSHOT, {"rows": [{"symbol": "XYZQ", "price": 4.02, "volume": 5000, "gain_pct": 0.8, "quote_epoch": real.timestamp()}]})
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/radar/news").get_json()
    assert d["ok"] and d["items"][0]["lead"] == "XYZQ" and d["before"][0]["id"] == "30"
    assert "not a probability" in d["note"]
    radar._write(radar.DIR / radar.SNAPSHOT, {"news_quotes": {
        "XYZQ": {"price": 4.02, "quote_epoch": real.timestamp() - 200}}})
    stale = c.get("/api/radar/news").get_json()
    assert stale["items"][0]["lead"] == "XYZQ" and stale["items"][0]["price"] is None
    assert not stale["before"]
    html = c.get("/radar").get_data(as_text=True)
    assert "Breaking before the move" in html and "js/radar_news.js" in html
