"""Tradestaar Radar R1: universe, rows, Five-Pillar scoring, catalysts,
halts, freshness, alerts, settings and routes.

Quotes, headlines and halts below are made-up fixtures for the tests."""
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

import database
import radar

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)      # 10:00 ET, 30 min into the session


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    import radar_data
    monkeypatch.setattr(radar, "DIR", tmp_path / "radar")
    # Each test gets its own database (alert logs must not leak between tests).
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "radar-test.db"))
    database.init_db()
    radar._news_cache.clear()
    radar_data._float_cache.clear()
    radar_data._profile_cache.clear()
    # No network in tests: float and volume-profile lookups find nothing.
    monkeypatch.setattr(radar_data, "float_for", lambda sym, **kw: {"float": None, "outstanding": None})
    monkeypatch.setattr(radar_data, "profile_for", lambda sym, now, **kw: None)
    yield


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    database.init_db()
    c = database.get_db()
    yield c
    c.close()


def quote(price, prev, vol, avg10, *, t=None, bid=None, ask=None, status="Normal"):
    t = t or int(time.time() * 1000)
    return {"quote": {"lastPrice": price, "closePrice": prev, "totalVolume": vol, "tradeTime": t,
                      "bidPrice": bid or price - 0.01, "askPrice": ask or price + 0.01, "securityStatus": status},
            "fundamental": {"avg10DaysVolume": avg10}}


NASDAQ = """Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares
ABCD|Abcd Therapeutics, Inc. - Common Stock|S|N|N|100|N|N
ABCDW|Abcd Therapeutics, Inc. - Warrants|S|N|N|100|N|N
QQQ|Invesco QQQ Trust|G|N|N|100|Y|N
ZZZT|Test Co|S|Y|N|100|N|N
File Creation Time: 1208202600:00|||||||"""
OTHER = """ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
EFGH|Efgh Corp Common Stock|A|EFGH|N|100|N|EFGH
BRK.B|Berkshire Class B|N|BRK.B|N|100|N|BRK.B
PRZ|Prz 6.5% Preferred|N|PRZ|N|100|N|PRZ"""


def test_universe_keeps_common_stocks_only():
    assert [r["symbol"] for r in radar.parse_symbol_directory(NASDAQ, "nasdaq")] == ["ABCD"]
    other = radar.parse_symbol_directory(OTHER, "other")
    assert [r["symbol"] for r in other] == ["EFGH"] and other[0]["exchange"] == "NYSE American"


def test_universe_keeps_the_last_good_list_when_a_refresh_fails(monkeypatch):
    big_n = "\n".join(["Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares"]
                      + [f"A{chr(65 + i // 26)}{chr(65 + i % 26)}|Co {i} Common Stock|S|N|N|100|N|N" for i in range(676)])
    big_o = "\n".join(["ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol"]
                      + [f"B{chr(65 + i // 26)}{chr(65 + i % 26)}|Co {i} Common|N|X|N|100|N|X" for i in range(676)])
    uni = radar.load_universe(fetch=lambda u: big_n if "nasdaqlisted" in u else big_o)
    assert len(uni) == 1352
    monkeypatch.setattr(radar, "UNIVERSE_TTL", -1)        # force a refresh, which fails
    def boom(u):
        raise OSError("blocked")
    assert len(radar.load_universe(fetch=boom)) == 1352


def test_row_paces_relative_volume_to_the_session():
    r = radar.row_from_quote("ABCD", quote(4.40, 4.00, 3_000_000, 1_000_000), NOW, {"name": "Abcd"})
    assert r["gain_pct"] == 10.0 and r["volume"] == 3_000_000
    # 30 minutes in, a typical session has done ~13% of its volume (heavy open):
    # 3x the whole-day average is ~23x the pace (a straight line said 39x).
    assert r["rvol"] == pytest.approx(3 / 0.13, rel=0.01) and r["rvol_basis"] == "paced to a typical intraday volume curve"
    assert r["spread_state"] == "ok" and r["session"] == "regular"
    assert r["spread_pct"] == pytest.approx(0.02 / 4.40 * 100, abs=0.01)
    pre = radar.row_from_quote("ABCD", quote(4.4, 4.0, 300_000, 1_000_000), NOW - timedelta(hours=2))
    assert pre["rvol"] == 0.3 and pre["rvol_basis"].startswith("premarket")
    assert radar.row_from_quote("X", quote(4.4, 4.0, 10, 0), NOW)["rvol"] is None


def _row(**kw):
    base = {"symbol": "ABCD", "price": 4.4, "gain_pct": 25.0, "rvol": 8.0, "float_shares": None,
            "catalyst": None, "status": "Normal"}
    base.update(kw)
    return base


def test_five_pillars_always_out_of_five_and_unknown_never_passes():
    crit = radar.clean_criteria({})
    fresh = {"headline": "Abcd wins FDA nod", "published_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()}
    s = radar.score(_row(catalyst=fresh, catalyst_checked=1), crit)
    assert s["pillars"] == {"price": "pass", "gain": "pass", "rvol": "pass", "float": "nodata", "catalyst": "pass"}
    # Float unknown: 4 of 5, a partial match, never a full one.
    assert (s["score"], s["scored"], s["full_match"], s["partial_match"]) == (4, 5, False, True)
    assert s["unknown"] == ["float"]
    # Shares outstanding under the limit proves float is under it too.
    s = radar.score(_row(catalyst=fresh, catalyst_checked=1, float_info={"float": None, "outstanding": 12e6}), crit)
    assert s["pillars"]["float"] == "pass" and s["full_match"] and s["float_basis"] == "outstanding"
    # Outstanding over the limit without a float figure: still unknown.
    s = radar.score(_row(catalyst=fresh, catalyst_checked=1, float_info={"float": None, "outstanding": 60e6}), crit)
    assert s["pillars"]["float"] == "nodata" and not s["full_match"]
    # A news lookup that failed is unknown, not "no news".
    s = radar.score(_row(catalyst={"lookup_failed": True, "error": "Timeout"}), crit)
    assert s["pillars"]["catalyst"] == "nodata"
    # No catalyst checked yet: never a full match, whatever else passes.
    s = radar.score(_row(), crit)
    assert s["pillars"]["catalyst"] == "nodata" and not s["full_match"]
    # Checked, nothing found: fails.
    s = radar.score(_row(catalyst_checked=1), crit)
    assert s["pillars"]["catalyst"] == "fail" and not s["full_match"]
    # Old news fails; a float when known counts.
    old = dict(fresh, published_at=(datetime.now(timezone.utc) - timedelta(hours=30)).isoformat())
    assert radar.score(_row(catalyst=old, catalyst_checked=1), crit)["pillars"]["catalyst"] == "fail"
    s = radar.score(_row(catalyst=fresh, catalyst_checked=1, float_shares=8e6), crit)
    assert (s["score"], s["scored"], s["full_match"]) == (5, 5, True)
    assert not radar.score(_row(catalyst=fresh, catalyst_checked=1, float_shares=80e6), crit)["full_match"]
    # Halted: keeps its pillars, never a match (can't be traded).
    h = radar.score(_row(catalyst=fresh, catalyst_checked=1, float_shares=8e6, status="Halted"), crit)
    assert h["halted"] and h["score"] == 5 and not h["full_match"]
    assert not radar.score(_row(catalyst=fresh, catalyst_checked=1, float_shares=8e6), crit, {"ABCD"})["full_match"]
    assert radar.score(_row(price=25.0), crit)["pillars"]["price"] == "fail"


def test_criteria_are_validated_and_customizable(db):
    assert radar.clean_criteria({"price_max": 500})["price_max"] == 20.0        # over the $100 cap: ignored
    c = radar.clean_criteria({"price_min": "30", "price_max": "5", "gain_min": "-4", "rvol_min": "abc", "alerts": "off"})
    assert (c["price_min"], c["price_max"]) == (5.0, 30.0)         # swapped into order
    assert c["gain_min"] == 10.0 and c["rvol_min"] == 5.0 and c["alerts"] is False
    radar.save_criteria(7, {"gain_min": 20, "alerts": True}, conn=db)
    assert radar.get_criteria(7, conn=db)["gain_min"] == 20.0
    assert radar.get_criteria(8, conn=db) == radar.DEFAULTS
    radar.save_criteria(8, {"alerts": False}, conn=db)
    assert set(radar.alert_users(conn=db)) == {7}


def test_catalyst_must_be_tagged_to_the_ticker_and_recent():
    now = datetime.now(timezone.utc)
    news = [{"headline": "Sector roundup", "tickers": ["SPY"], "published_at": now.isoformat()},
            {"headline": "Abcd prices offering", "ticker": "ABCD", "source": "Benzinga",
             "published_at": (now - timedelta(hours=1)).isoformat()},
            {"headline": "Abcd old news", "ticker": "ABCD", "published_at": (now - timedelta(days=9)).isoformat()}]
    c = radar.catalyst_for("ABCD", news_for=lambda t: news)
    assert c["headline"] == "Abcd prices offering" and c["source"] == "Benzinga"
    assert radar.catalyst_for("ZZZ", news_for=lambda t: news) is None


HALTS = """<?xml version="1.0"?><rss xmlns:ndaq="http://www.nasdaqtrader.com/"><channel>
<item><ndaq:HaltDate>12/08/2026</ndaq:HaltDate><ndaq:HaltTime>09:41:12.345</ndaq:HaltTime>
<ndaq:IssueSymbol>ABCD</ndaq:IssueSymbol><ndaq:IssueName>Abcd Therapeutics</ndaq:IssueName><ndaq:Market>NASDAQ</ndaq:Market>
<ndaq:ReasonCode>LUDP</ndaq:ReasonCode><ndaq:ResumptionDate></ndaq:ResumptionDate><ndaq:ResumptionTradeTime></ndaq:ResumptionTradeTime></item>
<item><ndaq:HaltDate>12/01/2026</ndaq:HaltDate><ndaq:HaltTime>09:35:00</ndaq:HaltTime>
<ndaq:IssueSymbol>EFGH</ndaq:IssueSymbol><ndaq:ReasonCode>T1</ndaq:ReasonCode>
<ndaq:ResumptionDate>12/01/2026</ndaq:ResumptionDate><ndaq:ResumptionTradeTime>09:50:00</ndaq:ResumptionTradeTime></item>
</channel></rss>"""


def test_halts_feed_parses_active_and_resumed():
    from zoneinfo import ZoneInfo
    h = radar.parse_halts(HALTS, now=datetime(2026, 12, 8, 10, 0, tzinfo=ZoneInfo("America/New_York")))
    assert [(x["symbol"], x["active"], x["reason"]) for x in h] == [("ABCD", True, "LUDP"), ("EFGH", False, "T1")]
    assert radar.parse_halts("not xml") == []


def _scanner(clock, quotes, news=None, halts=HALTS):
    uni = [{"symbol": s, "name": s + " Inc", "exchange": "NASDAQ"} for s in ("ABCD", "EFGH", "BIGG", "FLAT")]
    return radar.Scanner(quotes=lambda syms: {s: quotes[s] for s in syms if s in quotes},
                         universe=lambda: uni, news_for=news or (lambda t: []),
                         halts_fetch=lambda: halts, clock=clock, add=None, push=lambda *a: None)


def test_scanner_passes_snapshot_and_view(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(radar, "session_fraction", lambda now: 30 / 390)
    # Relative volume reads the real clock (a thin 1e5 volume looks heavy 10 minutes after the open), so pin it to a
    # fixed 30 minutes into the session. Otherwise this test only passes outside market hours.
    import radar_data as _rd
    monkeypatch.setattr(_rd, "relative_volume",
                        lambda vol, avg, now, profile=None: (round(vol / (avg * 30 / 390), 2), "test basis") if vol and avg else (None, "none"))
    quotes = {"ABCD": quote(4.4, 4.0, 3e6, 1e6), "EFGH": quote(7.0, 5.0, 4e6, 5e5),
              "BIGG": quote(150.0, 120.0, 9e6, 1e6), "FLAT": quote(3.0, 3.0, 1e5, 1e6)}
    now = datetime.now(timezone.utc)
    news = lambda s: [{"headline": f"{s} news", "ticker": s, "published_at": (now - timedelta(hours=1)).isoformat()}] if s == "EFGH" else []
    import radar_data
    monkeypatch.setattr(radar_data, "float_for", lambda sym, **kw: {"float": None, "outstanding": 6e6})
    sc = _scanner(lambda: t[0], quotes, news)
    assert sc.full_pass() == 4 and sc.full_at == 1000.0
    sc.poll_halts()
    sc.check_news()
    sc.enrich()
    snap = sc.write()
    assert snap["health"]["quotes"]["last_ok"] and snap["health"]["float"]["last_ok"]
    assert {r["symbol"] for r in snap["rows"]} == {"ABCD", "EFGH"}     # FLAT isn't moving; BIGG is over $100
    v = radar.view(radar.clean_criteria({}), snap)
    syms = [r["symbol"] for r in v["rows"]]
    assert syms[0] == "EFGH" and v["matches"] == 1                 # news + 40% + volume
    abcd = next(r for r in v["rows"] if r["symbol"] == "ABCD")
    assert abcd["halted"] and abcd["pillars"]["catalyst"] == "fail"
    assert radar.view(radar.clean_criteria({}), snap, only_matches=True)["rows"][0]["symbol"] == "EFGH"
    # hot pass re-quotes only movers
    seen = []
    sc.quotes = lambda syms: seen.extend(syms) or {s: quotes[s] for s in syms}
    t[0] = 1011.0
    sc.hot_pass()
    assert set(seen) == {"ABCD", "EFGH"} and sc.hot_at == 1011.0


def test_freshness_levels():
    now = 10_000.0
    assert radar.freshness({"hot_at": now - 5, "full_at": now - 60}, now)["level"] == "green"
    assert radar.freshness({"hot_at": now - 45, "full_at": now - 60}, now)["level"] == "amber"
    assert radar.freshness({"hot_at": now - 500, "full_at": now - 60}, now)["level"] == "red"
    assert radar.freshness({}, now)["level"] == "red"


def test_alerts_once_per_day_and_never_when_stale(monkeypatch, db):
    t = [time.time()]
    monkeypatch.setattr(radar, "session_fraction", lambda now: 30 / 390)
    now = datetime.now(timezone.utc)
    quotes = {"EFGH": quote(7.0, 5.0, 4e6, 5e5)}
    news = lambda s: [{"headline": "Efgh contract", "ticker": s, "published_at": (now - timedelta(hours=1)).isoformat()}]
    sent = []
    sc = _scanner(lambda: t[0], quotes, news, halts="<rss/>")
    sc.add = lambda kind, title, body, **k: sent.append((kind, title, k)) or (k["key"] not in [x[2]["key"] for x in sent[:-1]])
    import radar_data
    monkeypatch.setattr(radar_data, "float_for", lambda sym, **kw: {"float": 4e6, "outstanding": 6e6})
    sc.full_pass(); sc.hot_at = t[0]; sc.check_news(); sc.enrich()
    snap = sc.write()
    users = {1: radar.clean_criteria({})}
    assert sc.alert(snap, users) == 1
    kind, title, k = sent[0]
    assert kind == "radar" and "EFGH" in title and "5/5 pillars" in title and k["url"] == "/radar?focus=EFGH"
    assert sc.alert(snap, users) == 0                              # same day: deduped
    stale = dict(snap, hot_at=t[0] - 600)
    sent.clear()
    assert sc.alert(stale, users) == 0 and sent == []


def test_closed_market_does_not_scan(monkeypatch):
    import exchange_schedule
    monkeypatch.setattr(exchange_schedule, "session_status", lambda now=None: {"session": "closed", "label": "MARKET CLOSED"})
    calls = []
    sc = _scanner(time.time, {})
    sc.quotes = lambda syms: calls.append(syms) or {}
    assert sc.tick() is None and len(calls) == 1          # one closing-board try after a restart
    assert sc.tick() is None and len(calls) == 1          # not again for 10 minutes


def test_closed_market_builds_the_board_once_after_a_restart(monkeypatch):
    import exchange_schedule
    monkeypatch.setattr(exchange_schedule, "session_status", lambda now=None: {"session": "closed", "label": "MARKET CLOSED"})
    quotes = {"EFGH": quote(7.0, 5.0, 4e6, 5e5)}
    calls = []
    sc = _scanner(time.time, quotes)
    real = sc.quotes
    sc.quotes = lambda syms: calls.append(len(syms)) or real(syms)
    sent = []
    sc.alert = lambda snap, users=None: sent.append(1)
    snap = sc.tick()
    assert [r["symbol"] for r in snap["rows"]] == ["EFGH"] and snap["status"].startswith("market closed · board from ")
    assert sc.tick()["rows"] and len(calls) == 1 and sent == []          # holds the board, no rescans, no alerts


def test_routes(monkeypatch, db):
    import web_app
    snap = {"mode": "free", "source": "Schwab quotes (polled)", "full_at": time.time(), "hot_at": time.time(),
            "universe_count": 5400, "quoted_count": 5200, "status": "ok", "halts": [],
            "rows": [dict(_row(symbol="EFGH", price=7.0, gain_pct=40.0, rvol=30.0, catalyst_checked=1, float_shares=5e6,
                                catalyst={"headline": "Efgh contract", "published_at": datetime.now(timezone.utc).isoformat()}))]}
    radar._write(radar.DIR / radar.SNAPSHOT, snap)
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    html = c.get("/radar").get_data(as_text=True)
    assert "RADAR · DAY TRADING" in html and "js/radar.js" in html and "never places an order" in html
    d = c.get("/api/radar/scan").get_json()
    assert d["rows"][0]["symbol"] == "EFGH" and d["rows"][0]["full_match"] and d["freshness"]["level"] == "green"
    assert d["universe"] == 5400 and d["matches"] == 1
    assert c.post("/api/radar/settings", json={"gain_min": 50}).status_code == 400     # CSRF enforced
    monkeypatch.setitem(web_app.app.config, "WTF_CSRF_ENABLED", False)
    r = c.post("/api/radar/settings", json={"gain_min": 50})
    assert r.status_code == 200 and r.get_json()["criteria"]["gain_min"] == 50
    assert c.get("/api/radar/scan").get_json()["matches"] == 0
    assert c.post("/api/radar/settings", json={"reset": True}).get_json()["criteria"]["gain_min"] == 10


def test_mover_lists_are_not_catalysts():
    """Dec 7 2026: 'Top US Stock Movers in Today's Session: Gainers and Losers'
    counted as JLHL's catalyst."""
    for h in ("Top US Stock Movers in Today's Session: Gainers and Losers",
              "After-Hours Market Movers: USNA and FTHM Lead Postmarket Gainers and Losers",
              "Top Stock Movers: U.S. Session on Dec. 7, 2026",
              "12 Health Care Stocks Moving In Monday's After-Hours Session",
              "Gap Movers: Stocks Gapping Higher and Lower in Today's US Session",
              "Unusual Volume Movers in US Stocks on Dec. 7, 2026"):
        assert radar.is_roundup({"headline": h}), h
    for h in ("USANA Health Sciences Expects $180 Million in Proceeds from Sale of Built Brands Stake",
              "Jlhl surges after FDA approval", "Abcd prices $20M registered direct offering",
              "Why Is Poas Stock Soaring Today?", "Twg announces 1-for-10 reverse stock split",
              "Abcd shares gap up after partnership with Pfizer"):
        assert not radar.is_roundup({"headline": h}), h
    assert radar.is_roundup({"headline": "Five names to own", "tickers": ["A", "B", "C", "D", "E"]})
    now = datetime.now(timezone.utc)
    lists_only = [{"headline": "Top US Stock Movers in Today's Session: Gainers and Losers", "ticker": "JLHL",
                   "published_at": (now - timedelta(hours=4)).isoformat()}]
    c = radar.catalyst_for("JLHL", news_for=lambda t: lists_only)
    assert c == {"roundup_only": True, "count": 1}
    s = radar.score(_row(symbol="JLHL", catalyst=c, catalyst_checked=1), radar.clean_criteria({}))
    assert s["pillars"]["catalyst"] == "fail" and not s["full_match"]
    radar._news_cache.clear()
    mixed = lists_only + [{"headline": "Jlhl wins contract", "ticker": "JLHL", "published_at": (now - timedelta(hours=1)).isoformat()}]
    assert radar.catalyst_for("JLHL", news_for=lambda t: mixed)["headline"] == "Jlhl wins contract"


def test_rows_open_the_chart_and_the_mini_radar_pops_out(monkeypatch, db):
    import web_app
    js = open("static/js/radar.js", encoding="utf-8").read()
    assert "'/terminal?ticker=' + encodeURIComponent(sym)" in js and "'/stock/' +" not in js
    assert "documentPictureInPicture" in js and "/radar/mini" in js
    mini_js = open("static/js/radar_mini.js", encoding="utf-8").read()
    assert "window.open(url, 'tradestaar-main')" in mini_js
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    page = c.get("/radar").get_data(as_text=True)
    assert 'id="rd-popout"' in page and "tap to trade view" in page
    mini = c.get("/radar/mini?pip=1")
    assert mini.status_code == 200
    html = mini.get_data(as_text=True)
    assert 'id="radar-mini"' in html and 'data-pip="1"' in html and "js/radar_mini.js" in html
    assert "elite-navbar" not in html          # no app chrome in the floating window


def _subs(*filings):
    return {"filings": {"recent": {"form": [f for f, _ in filings], "filingDate": [d for _, d in filings],
                                   "accessionNumber": [f"0000000000-26-{i:06d}" for i in range(len(filings))],
                                   "primaryDocument": ["doc.htm"] * len(filings), "items": [""] * len(filings)}}}


def test_dilution_check_reads_offering_filings():
    from datetime import date
    today = date(2026, 12, 7)
    d = radar.dilution_from_submissions(_subs(("424B5", "2026-11-30"), ("S-3", "2025-06-01"), ("10-Q", "2026-11-10")),
                                        cik="1234567", today=today)
    assert d["available"] and d["level"] == "danger"
    assert [i["form"] for i in d["items"]] == ["424B5", "S-3"]
    assert d["items"][0]["days_ago"] == 7 and d["items"][0]["url"].startswith("https://www.sec.gov/")
    w = radar.dilution_from_submissions(_subs(("S-3", "2025-06-01"), ("424B3", "2026-08-01")), today=today)
    assert w["level"] == "watch" and [i["form"] for i in w["items"]] == ["S-3"]      # old prospectus is not "recent"
    assert radar.dilution_from_submissions(_subs(("S-1", "2025-01-01"), ("S-3", "2022-01-01"), ("8-K", "2026-12-01")),
                                           today=today)["level"] == "clear"
    assert not radar.dilution_from_submissions({}, today=today)["available"]


def test_side_panel_detail_route_and_page(monkeypatch, db):
    import web_app
    monkeypatch.setattr(radar, "dilution_for", lambda s: {"available": True, "level": "watch", "items": []})
    snap = {"mode": "free", "full_at": time.time(), "hot_at": time.time(), "status": "ok",
            "halts": [{"symbol": "EFGH", "active": True, "reason": "LUDP"}],
            "rows": [dict(_row(symbol="EFGH", price=7.0, gain_pct=40.0, rvol=30.0))]}
    radar._write(radar.DIR / radar.SNAPSHOT, snap)
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/radar/detail/efgh").get_json()
    assert d["symbol"] == "EFGH" and d["row"]["halted"] and not d["row"]["full_match"]
    assert d["halts"][0]["reason"] == "LUDP" and d["dilution"]["level"] == "watch"
    assert c.get("/api/radar/detail/NOPE").get_json()["row"] is None
    assert c.get("/api/radar/detail/TOOLONG1").status_code == 400
    page = c.get("/radar").get_data(as_text=True)
    assert 'id="rp"' in page and 'id="dp"' in page and "js/radar_panel.js" in page and "js/depth_panel.js" in page
    assert "Radar never places" in page or "never places an order" in page
    term = c.get("/terminal?ticker=EFGH").get_data(as_text=True)
    assert term.count('id="dp"') == 1
    js = open("static/js/radar_panel.js", encoding="utf-8").read()
    assert "window.RadarPanel" in js and "ArrowDown" in js and "Escape" in js and "dpStop" in js


def test_panel_works_on_a_phone(db):
    import web_app
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    page = c.get("/radar").get_data(as_text=True)
    assert 'id="rp-prev"' in page and 'id="rp-next"' in page and 'id="rp-webull-phone"' in page
    css = open("static/css/radar.css", encoding="utf-8").read()
    assert "env(safe-area-inset-top" in css and ".rp-head{position:sticky" in css
    assert "(hover:none) and (pointer:coarse)" in css
    js = open("static/js/radar_panel.js", encoding="utf-8").read()
    assert "https://www.webull.com/quote/" in js and "'NYSE American': 'amex'" in js


def _open(monkeypatch):
    import exchange_schedule
    monkeypatch.setattr(exchange_schedule, "session_status", lambda now=None: {"session": "premarket", "label": "PREMARKET"})
    monkeypatch.setattr(radar, "session_fraction", lambda now: 30 / 390)
    import radar_data
    monkeypatch.setattr(radar_data, "curve_fraction", lambda now: 30 / 390)


def test_movers_are_requoted_in_the_middle_of_a_whole_market_pass(monkeypatch):
    """Dec 8 2026: 'movers 57s old' — the whole-market pass (~28 calls) used to
    block the 10-second mover refresh until it finished."""
    _open(monkeypatch)
    t = [1000.0]
    syms = [f"S{i:04d}" for i in range(1500)]          # 8 batches of 200
    calls = []

    def quotes(batch):
        calls.append(list(batch))
        return {s: quote(5.5, 5.0, 3e6, 5e5) if s == "S0001" else quote(3.0, 3.0, 1e5, 1e6) for s in batch}
    sc = radar.Scanner(quotes=quotes, universe=lambda: [{"symbol": s, "name": s, "exchange": "NASDAQ"} for s in syms],
                       news_for=lambda s: [], halts_fetch=lambda: "", clock=lambda: t[0], push=lambda *a: None)
    sc.alert = lambda snap, users=None: 0
    sc.tick()                                            # first piece: 6 batches
    assert len(calls) == 6 and sc.cursor == 1200 and sc.full_at == 0.0
    t[0] += 10
    sc.tick()                                            # movers first, then the rest of the pass
    assert calls[6] == ["S0001"] and len(calls) == 9     # 1 mover call + the last 2 batches
    assert sc.cursor == 0 and sc.full_at == t[0] and sc.hot_at == t[0]


def test_news_is_not_rechecked_every_pass_and_runs_off_the_quote_path(monkeypatch):
    _open(monkeypatch)
    t = [1000.0]
    looked = []

    def news(s):
        looked.append(s)
        time.sleep(0.4)
        return []
    sc = _scanner(lambda: t[0], {"EFGH": quote(7.0, 5.0, 4e6, 5e5)}, news)
    sc.full_pass()
    radar._news_cache.clear()
    assert sc.check_news() == 1 and sc.check_news() == 0          # within NEWS_TTL: skipped
    t[0] += radar.NEWS_TTL
    radar._news_cache.clear()
    assert sc.check_news() == 1 and looked == ["EFGH", "EFGH"]
    t[0] += radar.NEWS_TTL
    radar._news_cache.clear()
    sc.news_async = True
    sc.alert = lambda snap, users=None: 0
    t[0] += radar.FULL_EVERY
    start = time.time()
    assert sc.tick() is not None
    assert time.time() - start < 0.3                   # the slow lookup didn't hold up the quotes
    sc._news_thread.join(2)
    assert len(looked) == 3


def test_streamed_quotes_update_movers_between_scans(monkeypatch, tmp_path):
    import market_depth
    _open(monkeypatch)
    monkeypatch.setattr(market_depth, "DIR", tmp_path)
    monkeypatch.setattr(market_depth, "ensure_started", lambda: None)
    t = [time.time()]
    sc = _scanner(lambda: t[0], {"EFGH": quote(7.0, 5.0, 4e6, 5e5), "FLAT": quote(3.0, 3.0, 1e5, 1e6)})
    sc.alert = lambda snap, users=None: 0
    sc.streaming = True
    sc.tick()                                               # full pass; publishes the hot list
    assert market_depth.radar_symbols() == ["EFGH"]
    row = sc.rows["EFGH"]
    old_epoch = row["quote_epoch"]
    market_depth._write_json(tmp_path / market_depth.RADAR_L1, {"at": time.time(), "quotes": {
        "EFGH": {"last": 7.6, "bid": 7.58, "ask": 7.62, "volume": 6_000_000, "high": 7.7, "prev_close": 5.0,
                 "trade_ms": int((old_epoch + 5) * 1000)}}})
    t[0] += 1
    snap = sc.tick()                                        # nothing polled is due; the stream alone updates
    r = next(x for x in snap["rows"] if x["symbol"] == "EFGH")
    assert r["price"] == 7.6 and r["gain_pct"] == 52.0 and r["high"] == 7.7 and r["streamed"]
    assert r["rvol"] == round(6_000_000 / 5e5 / (30 / 390), 2) and r["spread_pct"] == 0.53
    assert snap["streaming"] and snap["source"] == radar.STREAM_LABEL and snap["hot_at"] >= t[0] - 1
    # An older print never overwrites a newer one.
    assert not radar.apply_stream(r, {"last": 1.0, "trade_ms": int((old_epoch - 60) * 1000)}, datetime.now(timezone.utc))
    assert r["price"] == 7.6


def _rrow(**kw):
    base = {"symbol": "RUNR", "price": 3.0, "prev_close": 2.9, "gain_pct": 3.4, "high": 3.0, "volume": 1_000_000,
            "avg10_volume": 390_000, "rvol": 2.0, "bid": 2.99, "ask": 3.01, "spread_pct": 0.67}
    base.update(kw)
    return base


def test_detect_running_spike_hod_and_quiet():
    now = 10_000.0
    # +4% in 2 minutes; 1,000/min is normal (390k / 390) and 12,000 traded per minute → 12x.
    trail = [(now - 120, 3.00, 1_000_000), (now - 60, 3.06, 1_012_000), (now, 3.12, 1_024_000)]
    hit = radar.detect_running(trail, _rrow(price=3.12, volume=1_024_000, high=3.30), now)
    assert hit["kind"] == "spike" and hit["pct"] == 4.0 and hit["vol_x"] == 12.0 and hit["minutes"] == 2.0
    # +2% to a new high of day on 4x volume.
    trail = [(now - 120, 3.00, 1_000_000), (now - 60, 3.03, 1_004_000), (now, 3.06, 1_008_000)]
    hit = radar.detect_running(trail, _rrow(price=3.06, volume=1_008_000, high=3.06), now)
    assert hit["kind"] == "hod" and hit["vol_x"] == 4.0
    # Same move below the day's high: not a breakout or a spike. It is a +2% two-minute
    # move, detected at the floor but under the default 3% setting, so not shown.
    hit = radar.detect_running(trail, _rrow(price=3.06, volume=1_008_000, high=3.50), now)
    assert hit["kind"] == "fast_120" and not radar.running_for(hit, radar.clean_criteria({}))
    assert radar.running_for(hit, radar.clean_criteria({"fast120_pct": 2.0}))
    # Big move on thin volume, too little history, or a wide spread: nothing.
    thin = [(now - 120, 3.00, 1_000_000), (now, 3.20, 1_000_500)]
    assert radar.detect_running(thin, _rrow(price=3.20, volume=1_000_500), now) is None
    assert radar.detect_running([(now - 20, 3.0, 1_000_000), (now, 3.3, 1_100_000)], _rrow(price=3.3, volume=1_100_000), now) is None
    spike = [(now - 120, 3.00, 1_000_000), (now, 3.12, 1_024_000)]
    assert radar.detect_running(spike, _rrow(price=3.12, volume=1_024_000, spread_pct=4.2), now) is None


def test_scanner_flags_and_alerts_a_runner_once(monkeypatch):
    _open(monkeypatch)
    t = [10_000.0]
    px = {"p": 3.0, "v": 1_000_000}
    sc = _scanner(lambda: t[0], {}, halts="")
    sc.quotes = lambda syms: {s: quote(px["p"], 2.9, px["v"], 390_000) for s in syms if s == "ABCD"}
    added, pushed = [], []
    sc.add = lambda kind, title, body, **kw: added.append((title, body, kw["key"])) or True
    sc.push = lambda uid, p: pushed.append(p)
    users = {1: radar.clean_criteria({})}
    monkeypatch.setattr(radar, "alert_users", lambda: users)
    sc.tick()                                       # full pass at t0
    assert "ABCD" not in sc.running
    for dt, p, v in ((60, 3.06, 1_012_000), (120, 3.12, 1_024_000)):
        t[0] = 10_000.0 + dt
        px.update(p=p, v=v)
        sc.full_at = 0                              # force a re-quote each step
        snap = sc.tick()
    assert sc.running["ABCD"]["kind"] == "spike"
    row = next(r for r in snap["rows"] if r["symbol"] == "ABCD")
    assert row["running"]["kind"] == "spike"
    v = radar.view(users[1], snap)
    assert v["running"][0]["symbol"] == "ABCD" and v["rows"][0]["symbol"] == "ABCD"
    runs = [a for a in added if a[0].startswith("⚡ ABCD")]
    # Caught at the first minute (+2% in 60 s), before it became a spike; the spike
    # a minute later is the same move, so it doesn't alert again within the cooldown.
    assert len(runs) == 1 and "+2.0% in 60 s on 12x normal volume" in runs[0][1] and "fast move" in runs[0][0]
    t[0] += 5
    sc.full_at = 0
    sc.tick()
    assert len([a for a in added if a[0].startswith("⚡ ABCD")]) == 1      # no repeat within 15 minutes
    t[0] += radar.RUN["keep"] + 1
    sc.full_at = 0
    px.update(p=3.12, v=1_024_000)                  # flat since: the flag expires
    sc.tick()
    assert "ABCD" not in sc.running


def test_halted_on_the_way_up_counts_as_running(monkeypatch):
    _open(monkeypatch)
    sc = _scanner(lambda: 5000.0, {"EFGH": quote(7.0, 5.0, 4e6, 5e5)}, halts="")
    sc.full_pass()
    sc.halts = [{"symbol": "EFGH", "active": True, "reason": "LUDP"}]
    sc.track([])
    assert sc.running["EFGH"]["kind"] == "halt_up" and sc.running["EFGH"]["pct"] == 40.0
    sc.halts = [{"symbol": "EFGH", "active": True, "reason": "T1"}]      # news halt: not a momentum signal
    sc.running.clear(); sc.track([])
    assert "EFGH" not in sc.running


def test_radar_page_has_the_running_lane(db):
    import web_app
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    page = c.get("/radar").get_data(as_text=True)
    assert 'id="rd-run"' in page and "Running now" in page and 'id="rd-run-list"' in page


def test_backup_rejects_stale_or_invalid_trades():
    q = dict(price=5, prev_close=4, epoch=NOW.timestamp())
    for changes in ({"epoch": NOW.timestamp() - 121}, {"epoch": NOW.timestamp() + 1},
                    {"prev_close": 0}, {"price": float("nan")}, {"epoch": None}):
        assert radar.backup_row("ABCD", {**q, **changes}, NOW, {}) is None


def test_quote_outage_mid_pass_uses_fresh_prices_only_then_recovers(monkeypatch):
    import exchange_schedule
    import market_engine
    import schwab
    now = [int(time.time())]
    monkeypatch.setattr(exchange_schedule, "session_status", lambda *a: {"session": "pre_market"})
    monkeypatch.setattr(radar, "BATCH", 1)
    def primary(syms, **kw):
        return {"ABCD": quote(7, 4, 3000, 1000)} if "ABCD" in syms else {}
    monkeypatch.setattr(schwab, "fetch_quotes", primary)
    monkeypatch.setattr(schwab, "market_data_status", lambda: {"last_error": "HTTP 429"})
    symbols = ["ABCD", "EFGH", "OLD"]
    scan = radar.Scanner(universe=lambda: [{"symbol": s} for s in symbols], clock=lambda: now[0],
                         pace=0, halts_fetch=lambda: "<rss/>", news_for=lambda *a, **kw: [])
    scan.news_index = lambda: {"EFGH": {"headline": "Report"}}
    monkeypatch.setattr(scan, "kick_enrich", lambda: None)
    monkeypatch.setattr(scan, "measure", lambda: None)
    monkeypatch.setattr(market_engine, "live_quotes", lambda syms: {
        s: dict(price=4.01, prev_close=4, epoch=now[0]) for s in syms if s == "EFGH"})
    monkeypatch.setattr(market_engine, "_alpaca_snapshots", lambda syms: {
        s: dict(price=5, prev_close=4, epoch=now[0] - (150 if s == "OLD" else 0), source="Test")
        for s in syms if s != "EFGH"})
    snap = scan.tick()
    assert snap["backup"] and snap["quoted_count"] == 2 and not scan.rows and not scan.full_at
    assert snap["news_quotes"]["EFGH"]["price"] == 4.01
    data = radar.view({}, snap)
    assert data["board"]["state"] == "delayed" and "rate limit" in data["quote_notice"]
    row, = data["rows"]
    assert row["symbol"] == "ABCD" and row["gain_pct"] == 25
    assert row["volume"] is None and row["pillars"]["rvol"] == "nodata"
    assert not row["full_match"] and not row["partial_match"] and scan.alert(snap) == 0
    assert scan.tick() is None  # respect backoff
    assert radar.view({}, dict(snap, rows=[]))["sample"]
    row = snap["rows"][0]
    row["quote_epoch"] -= 121
    assert not radar.view({}, snap)["rows"]
    now[0] += radar.HOT_EVERY
    monkeypatch.setattr(schwab, "fetch_quotes", lambda syms, **kw: {
        s: quote(4.01, 4, 100, 10000) for s in syms})
    primary = scan.tick()
    assert primary["status"] == "ok" and primary["quoted_count"] == 3
    assert not scan.backup_rows and not primary.get("backup")
