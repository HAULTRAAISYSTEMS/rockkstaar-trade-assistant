"""Earnings scanner: detection, extraction, comparison, notification, health.

Regression: MRVL reported Q3 FY2027 on December 1, 2026 and filed its 10-Q
the same day. The old reader only showed a release filed after the latest
10-Q, so MRVL never reached the notification center while CRDO and OKTA
(10-Q filed later) did. The fixtures are trimmed copies of the filed
exhibits — see fixtures/earnings/README.md.
"""
import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

os.environ.setdefault("SECRET_KEY", "test-only-not-a-real-key")

import database
import earnings_parse as ep
import earnings_release as er
import earnings_scanner as es
import earnings_strip

ETZ = ZoneInfo("America/New_York")
FIX = os.path.join(os.path.dirname(__file__), "fixtures", "earnings")


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def et(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=ETZ).astimezone(timezone.utc)


# ── the parser ─────────────────────────────────────────────────────────────
def test_mrvl_release_is_read_completely():
    r = ep.parse(fixture("mrvl_q3fy2027_ex991.html"))
    assert r["is_results"]
    assert r["revenue"] == pytest.approx(3155.2e6) and r["revenue_prior"] == pytest.approx(2075.0e6)
    assert r["revenue_yoy"] == pytest.approx(0.5206, abs=1e-4)                # "grew by 52%"
    assert r["net_income"] == pytest.approx(693.1e6)
    assert r["eps_gaap"] == 0.75 and r["eps_gaap_prior"] == 2.20
    assert r["eps_adj"] == 1.11 and r["eps_adj_prior"] == 0.76
    assert (r["fiscal_quarter"], r["fiscal_year"], r["period_end"]) == (3, 2027, "2026-10-31")
    g = {(x["metric"], x["basis"]): x for x in r["guidance"]}
    assert g[("revenue", "gaap")]["mid"] == pytest.approx(3.9e9) and g[("revenue", "gaap")]["low"] == pytest.approx(3.705e9)
    assert g[("eps", "adjusted")]["low"] == pytest.approx(1.38) and g[("eps", "adjusted")]["high"] == pytest.approx(1.56)
    assert g[("eps", "gaap")]["mid"] == pytest.approx(0.89)
    assert len(r["guidance"]) == 3                                                # gross margin % is not money guidance


def test_crdo_and_okta_releases_are_read():
    c = ep.parse(fixture("crdo_q2fy2027_ex991.html"))
    assert c["revenue"] == pytest.approx(540.189e6) and c["revenue_yoy"] == pytest.approx(1.015, abs=1e-3)
    assert c["eps_gaap"] == 0.80 and c["eps_adj"] == 1.36                         # "Diluted" row under "Net income per share:"
    assert (c["fiscal_quarter"], c["fiscal_year"]) == (2, 2027)
    assert c["guidance"][0]["low"] == pytest.approx(645e6) and c["guidance"][0]["high"] == pytest.approx(655e6)
    o = ep.parse(fixture("okta_q3fy2027_ex991.html"))
    assert o["revenue"] == pytest.approx(834e6) and o["revenue_prior"] == pytest.approx(742e6)
    assert o["eps_gaap"] == 0.67 and o["eps_adj"] == 1.04 and o["eps_adj_prior"] == 0.82
    assert o["period_end"] == "2026-10-31" and (o["fiscal_quarter"], o["fiscal_year"]) == (3, 2027)
    assert {(x["metric"], x["basis"]) for x in o["guidance"]} == {("revenue", "gaap"), ("eps", "adjusted")}


def test_preliminary_revenue_only_release_is_not_results():
    doc = "<p>Marvell today announced preliminary net revenue for the third quarter of fiscal 2027 of $3.15 billion.</p>"
    assert ep.parse(doc)["is_results"] is False


@pytest.mark.parametrize("pe,fye,want", [
    ("2026-10-31", "0131", (3, 2027)),      # MRVL / OKTA: fiscal year ends January
    ("2026-11-01", "0131", (3, 2027)),      # 52/53-week quarter ending the first days of a month
    ("2026-10-31", "0502", (2, 2027)),      # CRDO: fiscal year ends early May
    ("2026-09-30", "1231", (3, 2026)),      # calendar-year company
    ("2026-12-31", "1231", (4, 2026)),
    ("2026-06-30", "0630", (4, 2026)),      # fiscal year ends June
    ("2026-09-30", "0630", (1, 2027)),
    ("2026-10-31", None, (None, None)),
])
def test_fiscal_period_for_non_calendar_years(pe, fye, want):
    assert ep.fiscal_period(pe, fye) == want


def test_period_month_joins_52_53_week_ends():
    assert ep.period_month("2026-11-01") == ep.period_month("2026-10-31") == "2026-10"
    assert es.period_key("mrvl", "2026-11-01", None) == "MRVL|2026-10"


# ── comparison ─────────────────────────────────────────────────────────────
def test_compare_uses_the_matching_basis():
    res = {"revenue": 3155.2e6, "revenue_basis": "total_revenue", "eps_gaap": 0.75, "eps_adj": 1.11}
    c = es.compare(res, {"eps_est": 1.10, "eps_est_basis": "adjusted", "rev_est": 3156.9e6})
    assert c["eps_basis"] == "adjusted" and c["eps_verdict"] == "BEAT" and c["rev_verdict"] == "MEET"
    assert c["headline"] == "BEAT"
    gaap_only = es.compare({"revenue": 100e6, "eps_gaap": 0.40}, {"eps_est": 0.45, "eps_est_basis": "gaap"})
    assert gaap_only["eps_basis"] == "gaap" and gaap_only["eps_verdict"] == "MISS"
    assert es.verdict(1.104, 1.10, "eps") == "MEET" and es.verdict(1.11, 1.10, "eps") == "BEAT"
    assert es.verdict(99.4, 100, "rev") == "MISS" and es.verdict(99.6, 100, "rev") == "MEET"
    none = es.compare({"revenue": 1e9, "eps_adj": 1.0}, {})
    assert none["headline"] is None                                                # no estimate, no verdict


# ── cadence ────────────────────────────────────────────────────────────────
def test_poll_interval_tightens_inside_release_windows():
    amc = {"event_date": "2026-12-01", "session": "AMC"}
    assert es.poll_interval(amc, et(2026, 12, 1, 16, 10)) == 60
    assert es.poll_interval(amc, et(2026, 12, 2, 7, 0)) == 60                     # next-morning catch-up
    assert es.poll_interval(amc, et(2026, 12, 1, 12, 0)) == es.NEAR_EVERY
    assert es.poll_interval(amc, et(2026, 11, 20, 12, 0)) is None
    tbd = {"event_date": "2026-12-01", "session": "TBD"}
    assert 60 <= es.poll_interval(tbd, et(2026, 12, 1, 11, 0)) <= 120
    assert es.poll_interval({"event_date": "2026-12-01", "session": "BMO"}, et(2026, 12, 1, 7, 0)) == 60


# ── a scanner against fake SEC / IR / providers ────────────────────────────
class Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload, text
        self.content = text.encode()

    def json(self):
        return self._payload


def submissions(*filings, fye="0131"):
    return {"fiscalYearEnd": fye, "filings": {"recent": {
        "form": [f[0] for f in filings], "filingDate": [f[1] for f in filings],
        "accessionNumber": [f[2] for f in filings], "items": [f[3] for f in filings],
        "acceptanceDateTime": [f[1] + "T16:05:00.000Z" for f in filings]}}}


CIKS = {"MRVL": "1835632", "CRDO": "1807794", "OKTA": "1660134", "SPCX": None}
SEC = {
    "1835632": (submissions(("10-Q", "2026-12-01", "0001835632-26-000034", ""),
                            ("8-K", "2026-12-01", "0001104659-26-133339", "2.02,9.01"),
                            ("8-K", "2026-11-02", "0001104659-26-120000", "2.02,8.01"),
                            ("10-Q", "2026-09-04", "0001835632-26-000022", "")),
                "tm2630963d1_ex99-1.htm", "mrvl_q3fy2027_ex991.html"),
    "1807794": (submissions(("8-K", "2026-12-01", "0001628280-26-076473", "2.02,9.01"), fye="0502"),
                "credoq22027ex-991.htm", "crdo_q2fy2027_ex991.html"),
    "1660134": (submissions(("8-K", "2026-12-01", "0001660134-26-000086", "2.02,9.01")),
                "okta-10312026_ex991.htm", "okta_q3fy2027_ex991.html"),
}


def sec_get(calls, fail=None):
    def get(url, params=None, headers=None, timeout=10):
        calls.append(url)
        if fail and fail(url):
            return Resp(503)
        for cik, (subs, exhibit, fx) in SEC.items():
            if url.endswith(f"CIK{int(cik):010d}.json"):
                return Resp(payload=subs)
            if f"/data/{int(cik)}/" in url and url.endswith("/index.json"):
                return Resp(payload={"directory": {"item": [{"name": "form8-k.htm"}, {"name": exhibit}]}})
            if f"/data/{int(cik)}/" in url and url.endswith(exhibit):
                return Resp(text=fixture(fx))
        return Resp(404)
    return get


CAL = {"today": [
    {"ticker": "MRVL", "date": "2026-12-01", "time_label": "AMC", "eps_est": 1.10, "eps_est_basis": "adjusted", "rev_est": 3156.9e6, "source": "yahoo"},
    {"ticker": "CRDO", "date": "2026-12-01", "time_label": "AMC", "eps_est": 1.30, "eps_est_basis": "adjusted", "rev_est": 530e6},
    {"ticker": "OKTA", "date": "2026-12-01", "time_label": "AMC", "eps_est": 0.97, "eps_est_basis": "adjusted", "rev_est": 824e6}]}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    database.init_db()
    from migration_runner import run_migrations
    run_migrations()
    c = database.get_db()
    yield c
    c.close()


def scanner(conn, calls, *, inbox, pushes=None, fail=None, calendar=CAL, watch=None, **kw):
    def add(kind, title, body, **k):
        if (k["user_id"], k["key"]) in {(u, key) for u, key, *_ in inbox}:
            return False
        inbox.append((k["user_id"], k["key"], title, body, k.get("severity")))
        return True

    def push(conn_, uid, key, payload, now):
        (pushes if pushes is not None else []).append((uid, key))
        return 1
    settings = {}
    return es.Scanner(conn, fetch_get=sec_get(calls, fail), sleep=lambda s: None, calendar=calendar,
                      watch=watch or {1: {"MRVL", "CRDO", "OKTA", "SPCX"}, 2: {"MRVL"}},
                      cik_lookup=lambda t: CIKS.get(t), finnhub_key=kw.pop("finnhub_key", ""), fmp_key="",
                      push=push, add=add, get=lambda k: settings.get(k), put=lambda k, v: settings.__setitem__(k, v), **kw)


def test_old_reader_hid_mrvl_because_the_10q_was_filed_the_same_day():
    subs = SEC["1835632"][0]
    assert er.pending_release(subs) is None                       # the bug this replaces


def test_mrvl_regression_detected_compared_and_notified_once(db):
    calls, inbox, pushes = [], [], []
    s = scanner(db, calls, inbox=inbox, pushes=pushes)
    out = s.tick(et(2026, 12, 1, 16, 10))
    assert set(out["polled"]) == {"MRVL", "CRDO", "OKTA"} and out["new"] == 3
    mrvl = [i for i in inbox if "MRVL" in i[2]]
    assert {i[0] for i in mrvl} == {1, 2}                         # both followers
    uid, key, title, body, sev = mrvl[0]
    assert key == "earnres|MRVL|2026-10"
    assert title == "MRVL Q3 FY2027: BEAT on EPS · MEET on revenue"
    assert "Revenue $3.16B (+52% y/y) vs $3.16B est" in body and "Adj. EPS $1.11 vs $1.10 est" in body
    assert "GAAP EPS $0.75" in body and "Net income $693.1M" in body
    assert "Guidance: revenue $3.71B–$4.10B" in body and "Source: SEC 8-K." in body
    assert sorted(pushes) == sorted([(1, "earnres|MRVL|2026-10"), (2, "earnres|MRVL|2026-10"),
                                     (1, "earnres|CRDO|2026-10"), (1, "earnres|OKTA|2026-10")])
    # The November 2 preliminary-revenue 8-K is older than the window and never read as results.
    assert not any("000110465926120000" in u for u in calls)
    # Next minute: nothing new, nothing re-sent, and the SEC is not asked about reported tickers.
    n = len(inbox)
    out2 = s.tick(et(2026, 12, 1, 16, 12), last_poll={})
    assert out2["new"] == 0 and len(inbox) == n and out2["polled"] == []


def test_crdo_and_okta_keep_working_with_their_own_fiscal_years(db):
    inbox = []
    s = scanner(db, [], inbox=inbox)
    s.tick(et(2026, 12, 1, 16, 10))
    titles = {i[2] for i in inbox if i[0] == 1}
    assert "CRDO Q2 FY2027: BEAT on EPS · BEAT on revenue" in titles
    assert "OKTA Q3 FY2027: BEAT on EPS · BEAT on revenue" in titles
    rows = {r["ticker"]: r for r in es.recent_results(conn=db, now=et(2026, 12, 1, 17, 0))}
    assert rows["CRDO"]["fiscal_label"] == "Q2 FY2027" and rows["OKTA"]["fiscal_label"] == "Q3 FY2027"
    assert rows["MRVL"]["compare"]["eps_basis"] == "adjusted" and rows["MRVL"]["verified"] == 1


def test_two_processes_and_the_cron_send_one_notification(db):
    import notify_inbox
    calls = []
    a = es.Scanner(db, fetch_get=sec_get(calls), sleep=lambda s: None, calendar=CAL, watch={1: {"MRVL"}},
                   cik_lookup=lambda t: CIKS.get(t), finnhub_key="", fmp_key="", push=lambda *a: 0,
                   get=lambda k: None, put=lambda k, v: None)
    b_conn = database.get_db()
    b = es.Scanner(b_conn, fetch_get=sec_get(calls), sleep=lambda s: None, calendar=CAL, watch={1: {"MRVL"}},
                   cik_lookup=lambda t: CIKS.get(t), finnhub_key="", fmp_key="", push=lambda *a: 0,
                   get=lambda k: None, put=lambda k, v: None)
    now = et(2026, 12, 1, 16, 10)
    a.tick(now)
    b.tick(now, last_poll={})
    db.execute("UPDATE earnings_results SET notified_at = NULL")            # as if a crash came between
    db.commit()
    a.tick(now + timedelta(minutes=1), last_poll={})
    rows = db.execute("SELECT * FROM notifications WHERE ticker='MRVL'").fetchall()
    assert len(rows) == 1 and rows[0]["kind"] == "calendar"
    b_conn.close()
    notify_inbox  # imported for the table


def test_sec_outage_retries_then_falls_back_to_provider_then_upgrades(db):
    calls, inbox = [], []
    down = {"on": True}
    fin = {"MRVL": [{"actual": 1.11, "estimate": 1.10, "period": "2026-10-31", "quarter": 3, "year": 2027}]}

    def get(url, params=None, headers=None, timeout=10):
        calls.append(url)
        if "finnhub" in url:
            return Resp(payload=fin.get(params["symbol"], []))
        if down["on"] and "sec.gov" in url:
            return Resp(503)
        return sec_get([])(url, params, headers, timeout)
    s = es.Scanner(db, fetch_get=get, sleep=lambda s: None, calendar=CAL, watch={1: {"MRVL"}},
                   cik_lookup=lambda t: CIKS.get(t), finnhub_key="k", fmp_key="",
                   push=lambda *a: 1, add=lambda *a, **k: inbox.append((a, k)) or True,
                   get=lambda k: None, put=lambda k, v: None)
    s.tick(et(2026, 12, 1, 16, 0))                       # window open, SEC down, too early for a provider
    assert sum("sec.gov" in u for u in calls) == 3     # three attempts with backoff
    assert inbox == [] and s.health.src("sec")["fails_in_row"] == 1
    s.tick(et(2026, 12, 1, 16, 20), last_poll={})      # past the grace period: provider fallback
    assert len(inbox) == 1
    (_kind, title, body), _k = inbox[0][0][:3], inbox[0][1]
    assert title == "MRVL Q3 FY2027: BEAT on EPS" and "not yet confirmed by the company's filing" in body
    down["on"] = False
    s.tick(et(2026, 12, 1, 16, 40), last_poll={}, force_sweep=True)
    row = db.execute("SELECT * FROM earnings_results WHERE ticker='MRVL'").fetchone()
    assert row["verified"] == 1 and row["source"] == "sec" and len(inbox) == 1   # upgraded, not re-sent
    data = json.loads(row["data"])
    assert data["eps_gaap"] == 0.75 and data["compare"]["eps_basis"] == "adjusted"


def test_avgo_report_replaces_conflicting_provider_card_and_repairs_saved_period(db):
    # SEC exhibit 99.1, accession 0001730168-26-000089.
    release = """<h1>Broadcom Inc. Announces Fourth Quarter and Fiscal Year 2026 Financial Results
                 and Quarterly Dividend</h1>
                 <p>Broadcom today reported financial results for its fourth quarter and fiscal year ended
                 November 1, 2026, provided guidance for its first quarter of fiscal year 2027.</p>"""
    parsed = ep.parse(release)
    assert (parsed["fiscal_quarter"], parsed["fiscal_year"], parsed["period_end"]) == (4, 2026, "2026-11-01")
    now = et(2026, 12, 9, 18)
    event = {"ticker": "AVGO", "event_date": "2026-12-09", "eps_est": 3.45, "eps_est_basis": "adjusted", "rev_est": 34.89e9,
             "fiscal_quarter": 4, "fiscal_year": 2026}
    previous = {**event, "event_date": "2026-09-03", "fiscal_quarter": 3}
    provider = {"source": "finnhub", "period_end": "2026-08-31", "fiscal_quarter": 3, "fiscal_year": 2026,
                "eps_provider": 3.32}
    official = {"source": "sec", "verified": True, "filed": event["event_date"], "eps_adj": 3.91,
                "eps_gaap": 3.22, "revenue": 35.442e9, "revenue_basis": "total_revenue", "accn": "0001730168-26-000089"}
    s = scanner(db, [], inbox=[])
    assert s._provider_match("AVGO", [provider], [event]) is None
    assert s._provider_match("AVGO", [provider], [{**event, "fiscal_quarter": None}]) is None
    assert s._provider_match("AVGO", [provider], [previous])["event_date"] == previous["event_date"]

    es.record(db, "AVGO", provider, event, now)  # Previously attributed to the December event.
    old, _ = es.record(db, "AVGO", {**official, "fiscal_quarter": 1, "fiscal_year": 2027}, event, now)
    db.execute("UPDATE earnings_results SET notified_at=? WHERE id=?", (now.isoformat(), old["id"]))
    db.commit()
    assert official["accn"] not in s._seen("AVGO")[0]
    assert len(es.recent_results(["AVGO"], conn=db, now=now)) == 1
    assert s.pending_notifications({"AVGO": [1]}, now) == 0

    repaired, is_new = es.record(db, "AVGO", {**official, **parsed, "release_parse_version": ep.RELEASE_PARSE_VERSION},
                                 event, now)
    assert not is_new and repaired["id"] == old["id"]
    assert repaired["notified_at"] == now.isoformat()
    assert official["accn"] in s._seen("AVGO")[0]
    row, = es.recent_results(["AVGO"], conn=db, now=now)
    assert row["fiscal_label"] == "Q4 FY2026" and row["period_end"] == "2026-11-01"
    assert row["compare"]["eps_verdict"] == row["compare"]["rev_verdict"] == "BEAT"
    assert row["compare"]["eps_basis"] == "adjusted"
    assert es.record(db, "AVGO", provider, event, now)[0]["id"] == old["id"]
    from live_research_snapshot import _earnings
    assert _earnings("AVGO", conn=db)["last"]["fiscal_label"] == "Q4 FY2026"


def test_circuit_breaker_rests_a_failing_source(db):
    h = es.Health()
    now = et(2026, 12, 1, 16, 0)
    for _ in range(es.BREAKER_FAILS):
        h.fail("sec", now, "HTTP 503")
    assert h.open("sec", now) is False and h.open("sec", now + timedelta(seconds=es.BREAKER_COOL)) is True
    f = es.Fetcher(h, get=lambda *a, **k: Resp(), sleep=lambda s: None, now=lambda: now)
    with pytest.raises(RuntimeError, match="paused"):
        f.get("sec", "https://data.sec.gov/x")


def test_ir_feed_catches_the_release_before_the_8k(db):
    inbox = []
    rss = ("<?xml version='1.0'?><rss><channel>"
           "<item><title>Marvell Declares Quarterly Dividend Payment</title><link>https://ir.example/div</link>"
           "<pubDate>Tue, 01 Dec 2026 21:05:00 GMT</pubDate></item>"
           "<item><title>Marvell Technology, Inc. Reports Third Quarter of Fiscal Year 2027 Financial Results</title>"
           "<link>https://ir.example/q3</link><pubDate>Tue, 01 Dec 2026 21:05:00 GMT</pubDate></item>"
           "</channel></rss>")

    def get(url, params=None, headers=None, timeout=10):
        if url == es.SEED_IR_FEEDS["MRVL"]:
            return Resp(text=rss)
        if url == "https://ir.example/q3":
            return Resp(text=fixture("mrvl_q3fy2027_ex991.html"))
        if "sec.gov" in url and url.endswith(".json") and "CIK" in url:
            return Resp(payload=submissions(("10-Q", "2026-09-04", "x", "")))    # 8-K not on EDGAR yet
        return Resp(404)
    s = es.Scanner(db, fetch_get=get, sleep=lambda s: None, calendar=CAL, watch={1: {"MRVL"}},
                   cik_lookup=lambda t: CIKS.get(t), finnhub_key="", fmp_key="", push=lambda *a: 0,
                   add=lambda *a, **k: inbox.append(a) or True, get=lambda k: None, put=lambda k, v: None)
    s.tick(et(2026, 12, 1, 16, 6))
    row = db.execute("SELECT * FROM earnings_results WHERE ticker='MRVL'").fetchone()
    assert row["source"] == "ir" and row["verified"] == 1 and row["url"] == "https://ir.example/q3"
    assert inbox[0][1].startswith("MRVL Q3 FY2027: BEAT")


def test_backfill_catches_a_missed_report_without_a_stale_push(db):
    calls, inbox, pushes = [], [], []
    s = scanner(db, calls, inbox=inbox, pushes=pushes, watch={1: {"MRVL"}})
    out = s.tick(et(2026, 12, 6, 12, 0))               # five days late, outside any window
    assert out["swept"] == 1 and out["new"] == 1
    assert inbox[0][2].startswith("Missed earlier: MRVL Q3 FY2027") and pushes == []


def test_unknown_or_unreadable_filings_are_logged_not_guessed(db):
    inbox = []
    SEC["9"] = (submissions(("8-K", "2026-12-01", "acc-9", "2.02")), "nope.htm", "missing.html")

    def get(url, params=None, headers=None, timeout=10):
        if "CIK0000000009" in url:
            return Resp(payload=SEC["9"][0])
        if url.endswith("/index.json"):
            return Resp(payload={"directory": {"item": [{"name": "form8k.htm"}]}})
        return Resp(404)
    try:
        s = es.Scanner(db, fetch_get=get, sleep=lambda s: None,
                       calendar={"today": [{"ticker": "ZZZ", "date": "2026-12-01", "time_label": "AMC"}]},
                       watch={1: {"ZZZ"}}, cik_lookup=lambda t: "9", finnhub_key="", fmp_key="",
                       push=lambda *a: 0, add=lambda *a, **k: inbox.append(a) or True,
                       get=lambda k: None, put=lambda k, v: None)
        s.tick(et(2026, 12, 1, 16, 10))
    finally:
        SEC.pop("9")
    assert inbox == []
    msgs = [r["message"] for r in db.execute("SELECT message FROM earnings_scan_log WHERE ticker='ZZZ'").fetchall()]
    assert any("no readable results" in m for m in msgs)


def test_estimates_survive_the_calendar_dropping_the_row(db):
    inbox = []
    s = scanner(db, [], inbox=inbox, watch={1: {"MRVL"}})
    s.refresh_events({"MRVL"}, et(2026, 11, 30, 12, 0))
    s._calendar = {"today": []}                       # the day after, the calendar has forgotten MRVL
    s.tick(et(2026, 12, 2, 7, 0), force_sweep=True)
    assert inbox[0][2] == "MRVL Q3 FY2027: BEAT on EPS · MEET on revenue"


# ── push rules ─────────────────────────────────────────────────────────────
def _subscribe(conn, uid=1, quiet=(0, 0), triggers=None):
    now = datetime(2026, 12, 1, tzinfo=timezone.utc).isoformat()
    sid = str(uuid4())
    conn.execute("INSERT INTO browser_push_subscriptions (id,user_id,endpoint_hash,subscription_ciphertext,enabled,"
                 "created_at,updated_at) VALUES (?,?,?,?,1,?,?)", (sid, uid, str(uuid4()), "c", now, now))
    conn.execute("INSERT INTO browser_push_preferences (user_id,enabled,quiet_start,quiet_end,timezone,daily_cap,"
                 "created_at,updated_at,calendar_triggers) VALUES (?,1,?,?,'America/New_York',1,?,?,?)",
                 (uid, quiet[0], quiet[1], now, now, triggers))
    conn.commit()


def test_push_ignores_the_daily_cap_but_honours_quiet_hours_and_the_switch(db):
    import browser_push as bp
    _subscribe(db, 1)
    _subscribe(db, 2, quiet=(15, 18))
    _subscribe(db, 3, triggers="watchlist_earnings")
    now = et(2026, 12, 1, 16, 10)
    db.execute("INSERT INTO calendar_alert_deliveries (id,user_id,subscription_id,alert_key,status,attempted_at) "
               "SELECT 'x', 1, id, 'digest', 'sent', ? FROM browser_push_subscriptions WHERE user_id=1", (now.isoformat(),))
    db.commit()                                         # user 1 already used their cap of 1 today
    with patch.object(bp, "_send") as send, patch.object(bp, "_decrypt_subscription", lambda c: {"endpoint": "x"}):
        assert es._push(db, 1, "earnres|MRVL|2026-10", {"title": "t", "body": "b"}, now) == 1
        assert es._push(db, 1, "earnres|MRVL|2026-10", {"title": "t", "body": "b"}, now) == 0   # once per device
        assert es._push(db, 2, "earnres|MRVL|2026-10", {"title": "t"}, now) == 0                # quiet hours
        assert es._push(db, 3, "earnres|MRVL|2026-10", {"title": "t"}, now) == 0                # results switched off
        assert send.call_count == 1
    inbox = db.execute("SELECT COUNT(*) AS n FROM notifications").fetchone()["n"]
    assert inbox == 0                                   # the scanner writes its own inbox item


def test_calendar_push_no_longer_sends_results():
    import calendar_alerts as ca
    cal = {"today": [{"ticker": "MRVL", "date": "2026-12-01", "eps_actual": 1.11, "eps_est": 1.10}]}
    alerts = ca.build_alerts(calendar=cal, macro_events=[], watchlist={"MRVL"},
                             triggers=[t for t in ca.DEFAULT_TRIGGERS if t != "earnings_results"],
                             timings=[], now_local=datetime(2026, 12, 1, 17, tzinfo=ETZ), prior_state={})
    assert alerts == []


def test_inbox_cron_leaves_results_to_the_scanner():
    import inbox_feeds
    got = []
    cal = {"today": [{"ticker": "MRVL", "date": "2026-12-01", "days_away": 0, "eps_actual": 1.11, "eps_est": 1.1}]}
    inbox_feeds.earnings({1: {"MRVL"}}, now=et(2026, 12, 1, 17), calendar=cal,
                         add=lambda *a, **k: got.append(a) or True, results=False)
    assert got == []


# ── pages ──────────────────────────────────────────────────────────────────
def test_strip_shows_the_result_for_two_days_after(db):
    inbox = []
    s = scanner(db, [], inbox=inbox, watch={1: {"MRVL"}})
    s.tick(et(2026, 12, 1, 16, 10))
    results = es.recent_results(["MRVL"], conn=db, now=et(2026, 12, 2, 9, 0))
    rows = es.overlay_calendar_rows([], results)                      # the calendar already dropped MRVL
    strip = earnings_strip.build_strip(rows, datetime(2026, 12, 2, 9, 0, tzinfo=ETZ))
    assert len(strip) == 1 and strip[0]["state"] == "reported" and strip[0]["verdict"] == "beat"
    assert strip[0]["result"] == "Beat · Adj. EPS $1.11 vs $1.10 · Revenue met"
    assert strip[0]["fiscal_label"] == "Q3 FY2027" and strip[0]["days"] == -1
    gone = earnings_strip.build_strip(rows, datetime(2026, 12, 5, 9, 0, tzinfo=ETZ))
    assert gone == []


def test_admin_page_and_earnings_center_render(monkeypatch):
    import app as legacy
    import web_app
    monkeypatch.setattr(legacy, "_auth_required", lambda: False)
    c = web_app.app.test_client()
    assert c.get("/api/admin/earnings-scanner").status_code == 403          # admins only
    with c.session_transaction() as sess:
        sess["user_id"] = 1
        sess["is_admin"] = 1
    html = c.get("/admin/earnings-scanner").get_data(as_text=True)
    assert "Earnings scanner" in html and "SEC EDGAR 8-K" in html and "Company IR feeds" in html
    assert "investor.marvell.com/rss-news-feed" in html
    data = c.get("/api/admin/earnings-scanner").get_json()
    assert data["ok"] and [x["name"] for x in data["sources"]] == list(es.SOURCES)
    bad = c.post("/admin/earnings-scanner/feeds", json={"ticker": "MRVL", "url": "http://insecure"})
    assert bad.status_code in (400, 403)                                    # https only (403 if CSRF is enforced)
    page = c.get("/earnings").get_data(as_text=True)
    assert "Results scanner" in page


def test_first_sweep_after_deploy_does_not_repeat_old_style_notifications(db):
    import notify_inbox
    notify_inbox.add("calendar", "CRDO reported results", "Revenue $540M", ticker="CRDO", user_id=1,
                     key="release|CRDO|0001628280-26-076473", conn=db, now=et(2026, 12, 1, 16, 30))
    calls, pushes = [], []
    s = es.Scanner(db, fetch_get=sec_get(calls), sleep=lambda s: None, calendar=CAL, watch={1: {"CRDO", "MRVL"}},
                   cik_lookup=lambda t: CIKS.get(t), finnhub_key="", fmp_key="",
                   push=lambda c, u, k, p, n: pushes.append(k) or 1, get=lambda k: None, put=lambda k, v: None)
    s.tick(et(2026, 12, 1, 17, 0))
    titles = [r["title"] for r in db.execute("SELECT title FROM notifications WHERE user_id=1").fetchall()]
    assert "CRDO reported results" in titles and not any(t.startswith("CRDO Q2") for t in titles)
    assert any(t.startswith("MRVL Q3 FY2027") for t in titles) and pushes == ["earnres|MRVL|2026-10"]


def test_non_result_filings_are_read_once():
    es._NOT_RESULTS.discard("acc-n")
    calls = []

    def get(url, params=None, headers=None, timeout=10):
        calls.append(url)
        if url.endswith(".json") and "CIK" in url:
            return Resp(payload=submissions(("8-K", "2026-12-01", "acc-n", "2.02")))
        if url.endswith("index.json"):
            return Resp(payload={"directory": {"item": [{"name": "ex99-1.htm"}]}})
        return Resp(text="<p>Conference call to review third quarter results on December 1.</p>")
    f = es.Fetcher(es.Health(), get=get, sleep=lambda s: None)
    out = es.from_sec("ZZ", "2026-11-30", f, seen_accns=set(), cik_lookup=lambda t: "9")
    assert out and out[0]["is_results"] is False
    es._NOT_RESULTS.add("acc-n")
    n = len(calls)
    assert es.from_sec("ZZ", "2026-11-30", f, seen_accns=set(), cik_lookup=lambda t: "9") == []
    assert len(calls) == n + 1                       # only the submissions list, not the exhibit again
    es._NOT_RESULTS.discard("acc-n")


def test_earnings_page_renders_provider_only_results(db, monkeypatch):
    """A Finnhub-only result has no revenue or GAAP EPS. The Earnings Center
    used to 500 on it (production, Dec 1 2026, after #328)."""
    now = datetime.now(timezone.utc)
    db.execute("INSERT INTO earnings_results (id,ticker,period_key,fiscal_label,period_end,event_date,filed,detected_at,"
               "source,verified,accn,url,data,notified_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               ("ZZZ|2026-10", "ZZZ", "2026-10", None, "2026-10-31", now.date().isoformat(), now.date().isoformat(),
                now.isoformat(), "finnhub", 0, None, None,
                json.dumps({"eps_provider": 1.11, "compare": {"eps_actual": 1.11, "eps_basis": "provider"}}), now.isoformat()))
    db.commit()
    rows = es.recent_results(["ZZZ"], conn=db)
    assert rows[0]["data"]["revenue"] is None and rows[0]["compare"]["rev_est"] is None
    import app as legacy
    import web_app
    monkeypatch.setattr(legacy, "_auth_required", lambda: False)
    monkeypatch.setattr(legacy, "_all_watch_tickers", lambda: ["ZZZ"])
    c = web_app.app.test_client()
    with c.session_transaction() as sess:
        sess["user_id"] = 1
    r = c.get("/earnings")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "ZZZ" in html and "Provider data · unconfirmed" in html and "All lists" in html


def test_costco_q1_fy2027_uses_consolidated_revenue_and_gaap_diluted_eps():
    doc = fixture("cost_q1fy2027_ex991.html")
    actual = ep.parse(doc)
    assert actual["is_results"]
    assert (actual["fiscal_quarter"], actual["fiscal_year"], actual["period_end"]) == (1, 2027, "2026-11-22")
    assert (actual["net_sales"], actual["membership_fees"], actual["revenue"]) == (74.355e9, 1.412e9, 75.767e9)
    assert actual["net_income"] == 2.514e9
    assert actual["eps_gaap"] == 5.66 and actual["eps_gaap_prior"] == 4.50
    assert "eps_adj" not in actual
    assert er.parse_release(doc) == {"revenue": 75.767e9, "net_income": 2.514e9, "eps_diluted": 5.66}

    # Synthetic estimates test the classifier without claiming a real consensus.
    est = {"rev_est": 75e9, "eps_est": 5.1, "eps_est_basis": "gaap"}
    cmp = es.compare(actual, est)
    assert (cmp["eps_verdict"], cmp["rev_verdict"]) == ("BEAT", "BEAT")
    assert cmp["eps_surprise_pct"] == pytest.approx((5.66 / 5.1 - 1) * 100)
    assert cmp["rev_surprise_pct"] == pytest.approx((75.767 / 75 - 1) * 100)
    for basis in ("adjusted", "analyst consensus", None):
        blocked = es.compare(actual, {**est, "eps_est_basis": basis})
        assert blocked["eps_actual"] == 5.66 and blocked["eps_verdict"] is None
        assert blocked["eps_surprise_pct"] is None and blocked["rev_verdict"] == "BEAT"
    assert es.compare(actual, {**est, "rev_est_basis": "adjusted revenue"})["rev_verdict"] is None
    invalid = es.compare(actual, {**est, "fiscal_year": 2026})
    assert invalid["eps_verdict"] is None and invalid["rev_verdict"] is None


def test_cash_flow_ytd_and_statement_conflicts_cannot_create_a_fake_surprise():
    doc = fixture("cost_q1fy2027_ex991.html")
    doc = doc.replace("Net income for the quarter was $2,514 million, $5.66", "Net income for the quarter was $2,514 million, $6.66")
    banner = "<p>(In millions)</p><table><tr><td>Six months ended</td></tr><tr><td>Total revenue</td><td>150,000</td></tr></table>"
    actual = ep.parse(banner + doc)
    assert actual["revenue"] == 75.767e9
    assert "eps_gaap" in actual["validation_issues"]
    assert es.compare(actual, {"eps_est": 5, "eps_est_basis": "gaap"})["eps_verdict"] is None
    sales_only = ep.parse(doc.replace("<tr><td>Total revenue</td><td>75,767</td><td>67,307</td></tr>", ""))
    assert sales_only["revenue_basis"] == "net_sales"
    assert es.compare(sales_only, {"rev_est": 75e9})["rev_verdict"] is None


def test_costco_saved_release_is_corrected_in_place_and_hub_requeues(db):
    import intel_hub
    now = et(2026, 12, 10, 18)
    accession = "0000909832-26-000181"
    url = "https://www.sec.gov/Archives/edgar/data/909832/000090983226000181/costex9918-k121026.htm"
    event = {"event_date": "2026-12-10", "eps_est": 5.1, "eps_est_basis": "gaap", "rev_est": 75e9}
    old, _ = es.record(db, "COST", {"source": "sec", "verified": True, "filed": event["event_date"],
                                   "accn": accession, "url": url, "revenue": 74.355e9,
                                   "revenue_basis": "total_revenue", "release_parse_version": 2}, event, now)
    assert json.loads(old["data"])["compare"]["rev_verdict"] == "MISS"
    assert es.publish_verified(db, old, now)
    import notify_inbox
    key = f"earnres|{old['id']}"
    url_inbox = "/earnings?focus=COST#result-COST"
    assert notify_inbox.add("calendar", "COST: MISS on revenue", url=url_inbox, user_id=1, key=key, conn=db, now=now)
    db.execute("UPDATE intel_events SET processed_at=? WHERE ticker='COST'", (now.isoformat(),))
    db.execute("UPDATE earnings_results SET notified_at=? WHERE id=?", (now.isoformat(), old["id"]))
    db.commit()
    s = scanner(db, [], inbox=[], watch={1: {"COST"}})
    s.fetch.get = lambda source, requested, **kwargs: Resp(text=fixture("cost_q1fy2027_ex991.html")) if requested == url else None
    assert s.reprocess_saved(now) == 1
    result, = es.recent_results(["COST"], conn=db, now=now)
    assert result["id"] == old["id"] and result["notified_at"] == now.isoformat()
    assert result["fiscal_label"] == "Q1 FY2027"
    assert result["compare"]["rev_verdict"] == result["compare"]["eps_verdict"] == "BEAT"
    events = intel_hub.recent_events(db, ["COST"], now=now)
    assert len(events) == 1 and events[0]["processed_at"] is None
    assert events[0]["payload"]["rev_verdict"] == "BEAT"
    note = db.execute("SELECT title, created_at FROM notifications WHERE id=?",
                      (notify_inbox.notification_id(1, key),)).fetchone()
    assert "BEAT on revenue" in note["title"] and note["created_at"] == now.isoformat()
    assert not es.publish_verified(db, es._existing(db, result["id"]), now)


def test_guidance_eps_and_missing_eps_cells_are_not_actuals():
    doc = """
        <h1>Reports Second Quarter Fiscal 2027</h1>
        <p>Financial Outlook</p><p>Adjusted EPS of $2.00</p>
        <table><tr><th>(in millions)</th></tr><tr><td>Revenue</td><td>95</td></tr>
        <tr><td>Net Income</td><td>8</td></tr><tr><td>Diluted EPS</td><td>—</td><td>0.40</td></tr></table>
    """
    actual = ep.parse(doc)
    assert actual["is_results"] and "eps_gaap" not in actual and "eps_adj" not in actual
    cmp = es.compare(actual, {"eps_est": 1, "eps_est_basis": "adjusted"})
    assert cmp["eps_verdict"] is None and cmp["eps_surprise_pct"] is None


def test_same_period_official_sources_can_flag_incompatible_figures():
    report = {"period_end": "2026-11-22", "revenue_basis": "total_revenue", "revenue": 75.767e9, "eps_gaap": 5.66}
    issues = ep.validation_issues(report, {**report, "revenue": 74.355e9}, "Conflicting filing")
    cmp = es.compare({**report, "validation_issues": issues}, {"rev_est": 75e9, "eps_est": 5, "eps_est_basis": "gaap"})
    assert cmp["rev_verdict"] is None and cmp["eps_verdict"] == "BEAT"
