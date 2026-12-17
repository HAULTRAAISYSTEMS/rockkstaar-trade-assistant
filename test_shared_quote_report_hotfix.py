"""No network: shared quote capacity and research-grade regressions."""
import time
from datetime import date, timedelta
import market_engine as me
import report_card as rc
import financial_evidence as ev


def setup_quotes(monkeypatch, symbols):
    now = time.time()
    for key, value in {
        "_LQ_WANTED": dict.fromkeys(symbols, now), "_LQ_CACHE": {},
        "_LIVE_CACHE": {}, "_LQ_YAHOO_ATTEMPTED": {}, "_LQ_STATE": {},
        "_LQ_YAHOO_MAX": 2,
    }.items():
        monkeypatch.setattr(me, key, value)
    monkeypatch.setattr(me, "pulse_session", lambda: "regular")
    monkeypatch.setattr(me, "_schwab_live", lambda _: {})
    monkeypatch.setattr(me, "_alpaca_snapshots", lambda _: {})
    monkeypatch.setattr(me, "_lq_share_write", lambda: None)
    return now


def test_failed_quotes_do_not_starve_other_tickers(monkeypatch):
    symbols = ["NVDA", "MRVL", "XLK", "XLF", "SPY", "XLV"]
    setup_quotes(monkeypatch, symbols)
    calls = []
    monkeypatch.setattr(me, "_fetch_live_quote", calls.append)
    for _ in range(3):
        assert not me._refresh_live_quotes()
    assert set(calls) == set(symbols)
    assert len(calls) == len(symbols)
    assert me._LQ_STATE["unanswered"] == len(symbols)


def test_cached_tickers_do_not_consume_fallback_budget(monkeypatch):
    now = setup_quotes(monkeypatch, ["NVDA", "MRVL", "XLK", "XLF"])
    def cache(s):
        me._LIVE_CACHE[s] = {"at": time.time(), "quote": {"price": 100, "epoch": now, "prev_close": 99}}
    cache("NVDA")
    cache("MRVL")
    calls = []
    def fetch(s):
        calls.append(s)
        cache(s)
    monkeypatch.setattr(me, "_fetch_live_quote", fetch)
    assert me._refresh_live_quotes()
    assert set(calls) == {"XLK", "XLF"}
    assert len(me._LQ_CACHE) == 4
    assert me._LQ_CACHE["NVDA"]["at"] == me._LIVE_CACHE["NVDA"]["at"]


def test_provisional_grade_preserves_investment_gate():
    rubric = {"version": "3", "kind": "semis", "eligible": False, "score_percent": 85,
              "coverage": .8, "missing_required": [], "unverified_required": ["cash_margin"], "blocked_rows": []}
    g = rc.grade([{"key":"cash_margin","label":"Cash margin","available":True}], rubric)
    assert not g["available"] and g["letter"] == "—"
    assert "Unverified: Cash margin" in g["text"] and g["provisional_letter"] == "A"
    assert not rc.quadrant(g, {"available":True})["available"]
    assert rc.grade([], dict(rubric, blocked_rows=["cash_margin"]))["provisional_letter"] is None
    assert rc.grade([], dict(rubric, coverage=.5))["provisional_letter"] is None
    assert rc.grade([], dict(rubric, kind="unsupported"))["provisional_letter"] is None


def test_historical_stale_fact_cannot_verify_wrong_scorecard_number():
    today = date.today()
    end = today - timedelta(days=800)
    ctx = {"ticker":"EX","cik":"42","currency":"USD","retrieved_at":today.isoformat()}
    observation = ev.fact(ctx, "operating_income", {
        "value":50,"unit":"USD","period_end":end.isoformat(),
        "start":(end-timedelta(days=364)).isoformat(), "filed":(end+timedelta(days=40)).isoformat(),
        "form":"10-K","tag":"OperatingIncomeLoss","accession":"A","accounting_basis":"US-GAAP"}, "SEC")
    raw = dict(ctx, fiscal_period_ends=[end.isoformat()], operating_income=[100], _observations=[observation])
    result = ev.report(raw, [])
    assert result["metrics"]["operating_income@"+end.isoformat()]["status"] == "CONFLICTING"
    raw["operating_income"] = [50]
    assert ev.report(raw, [])["metrics"]["operating_income@"+end.isoformat()]["status"] == "STALE"
