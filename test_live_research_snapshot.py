"""Filtering Live Research to a ticker now shows everything about the company,
not only news: filings, insiders, earnings, analysts, the app's report card."""
from datetime import date
from unittest.mock import patch

from flask import Flask

import live_research_snapshot as snap
from live_research_routes import create_live_research_blueprint

SUBS = {"filings": {"recent": {
    "form": ["8-K", "4", "10-Q", "SC 13G/A", "8-K", "10-K"],
    "filingDate": ["2026-12-02", "2026-12-01", "2026-11-26", "2026-11-14", "2026-11-25", "2026-03-20"],
    "accessionNumber": ["0001-26-1", "0001-26-2", "0001-26-3", "0001-26-4", "0001-26-5", "0001-26-6"],
    "primaryDocument": ["a.htm", "b.xml", "c.htm", "d.htm", "e.htm", "f.htm"],
    "items": ["5.02", "", "", "", "2.02,9.01", ""],
    "primaryDocDescription": ["", "", "", "", "", ""]}}}


def test_filings_in_plain_words_without_insider_forms_or_old_ones():
    out = snap.parse_filings(SUBS, "1234", today=date(2026, 12, 6))
    forms = [(r["form"], r["label"]) for r in out["rows"]]
    assert forms == [("8-K", "Executive or director change"), ("10-Q", "Quarterly report"),
                     ("8-K", "Earnings results"), ("SC 13G/A", "Large passive owner (update)")]
    assert out["rows"][2]["earnings"] and out["rows"][1]["earnings"] and not out["rows"][0]["earnings"]
    assert out["rows"][0]["url"].endswith("/1234/0001261/a.htm")


def test_one_failing_part_leaves_the_rest():
    snap._CACHE.clear()
    with patch.object(snap, "_filings", return_value={"available": True, "rows": []}), \
         patch.object(snap, "_insiders", side_effect=RuntimeError("db")), \
         patch.object(snap, "_earnings", return_value={"available": True, "next": None, "last": None}), \
         patch.object(snap, "_analysts", return_value={"available": False, "reason": "rate-limited"}), \
         patch.object(snap, "_report_card", return_value={"available": True, "grade": "B"}):
        d = snap.snapshot("dell")
    assert d["ticker"] == "DELL" and d["report_card"]["grade"] == "B"
    assert d["insiders"]["available"] is False and "RuntimeError" in d["insiders"]["reason"]
    snap._CACHE.clear()


def test_snapshot_api():
    app = Flask(__name__); app.secret_key = "t"
    app.register_blueprint(create_live_research_blueprint(
        require_admin=lambda v: v, current_user=lambda: {"id": 1, "is_admin": True}, tracked_tickers=lambda u: []))
    c = app.test_client()
    with patch.object(snap, "snapshot", return_value={"ticker": "DELL", "filings": {"available": True, "rows": []}}):
        d = c.get("/api/live-research/snapshot/dell").get_json()
    assert d["ok"] and d["ticker"] == "DELL"
    assert c.get("/api/live-research/snapshot/%3Cx%3E").status_code == 400


def test_analysts_counts(monkeypatch):
    import intel_engine
    import io
    import json

    class R(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False
    rows = [{"period": "2026-12-01", "strongBuy": 8, "buy": 12, "hold": 6, "sell": 1, "strongSell": 0},
            {"period": "2026-11-01", "strongBuy": 7, "buy": 11, "hold": 7, "sell": 1, "strongSell": 0}]
    monkeypatch.setenv("FINNHUB_API_KEY", "k")
    monkeypatch.setattr(intel_engine, "_fh_is_rate_limited", lambda: False)
    monkeypatch.setattr(intel_engine, "_fh_urlopen", lambda url, timeout=8: R(json.dumps(rows).encode()))
    a = snap._analysts("DELL")
    assert a["available"] and a["total"] == 27 and a["prev"]["buy"] == 11
