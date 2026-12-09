"""Sector intelligence, historical market frames and watchlist alert contracts."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

import analyst_actions as analysts
import globe_intelligence as globe


def test_every_sector_is_visible_even_without_quotes():
    rows = globe.quote_rows({"XLK": {"price": 200, "change_pct": -1, "epoch": 1796864410, "source": "Example"}})
    sectors = {row["symbol"]: row for row in rows if row["group"] == "Sectors"}
    assert set(sectors) == {"XLK", "XLF", "XLI", "XLP", "XLY", "XLC", "XLV", "XLE", "XLB", "XLU", "XLRE"}
    assert sectors["XLV"]["change_pct"] is None
    assert sectors["XLK"]["as_of"] == 1796864410
    assert globe.INDUSTRY_SECTORS["SMH"] == "XLK"


def test_replay_uses_same_completed_spy_sessions_and_omits_missing_bars():
    a, b, c = "2026-12-03", "2026-12-04", "2026-12-07"
    bars = {"SPY": {a: 100, b: 110, c: 99}, "XLU": {a: 100, b: 101, c: 120},
            "XLF": {a: 100, c: 110}}
    replay = globe.replay(bars)
    assert replay["frames"][-1]["rows"]["XLU"]["change_pct"] == 20
    assert "XLF" not in replay["frames"][1]["rows"]
    assert globe.replay(bars, window="high")["start"] == b
    assert globe.replay(bars, start="2026-12-05")["start"] == c
    with pytest.raises(ValueError):
        globe.replay(bars, start="2027-12-05")


def test_replay_does_not_include_an_in_progress_session(monkeypatch):
    import data_fetcher
    today = datetime.now(ZoneInfo("America/New_York")).date()
    midday = datetime.combine(today, datetime.min.time(), tzinfo=ZoneInfo("America/New_York"))
    monkeypatch.setattr(data_fetcher, "_fetch_ohlcv_via_chart_api", lambda *a, **kw: {
        "timestamps": [midday.timestamp() - 86400, midday.timestamp() + 3600], "closes": [100, 115]})
    assert list(globe.daily_closes("SPY").values()) == [100]


def test_overlap_keeps_observed_weights_and_combines_direct_with_held_funds():
    def snap(items):
        return {"source": "Issuer", "as_of": "2026-12-08", "coverage_pct": sum(items.values()),
                "constituents": [{"ticker": t, "weight_pct": w} for t, w in items.items()]}
    result = globe.overlap("HACK", "IGV", {"IGV": 1000, "CRWD": 100, "SOXX": 200}, {
        "HACK": snap({"CRWD": 8, "AVGO": 5}), "IGV": snap({"CRWD": 3}),
        "SOXX": snap({"AVGO": 10})}, total_value=2000)
    assert result["shared_pct"] == 3
    assert result["rows"] == [
        {"ticker": "CRWD", "weight_pct": 8, "shared_pct": 3,
         "direct_value": 100, "indirect_value": 30, "portfolio_pct": 6.5},
        {"ticker": "AVGO", "weight_pct": 5, "shared_pct": 0,
         "direct_value": 0, "indirect_value": 20, "portfolio_pct": 1}]


def test_analyst_actions_distinguish_rating_and_price_target_changes():
    grade = {"date": "2026-12-09", "gradingCompany": "Example Bank", "action": "upgrade",
             "previousGrade": "Hold", "newGrade": "Buy"}
    target = {"publishedDate": "2026-12-09 15:20:00", "analystCompany": "Example Bank",
              "priceTarget": 150, "newsURL": "https://example.com/research",
              "newsTitle": "Example Bank raises AVGO price target to $150 from $125"}
    rows = analysts.events("AVGO", [grade, grade, {**grade, "action": "hold"}],
                           [target, target, {**target, "priceTarget": 145, "newsTitle": "New target set at $145"}])
    assert [r["action"] for r in rows] == ["upgrade", "target raise"]
    assert rows[0]["description"] == "Hold → Buy"
    assert rows[1]["description"] == "125.00 → 150.00 per share"
    cut = {**target, "newsTitle": "Example Bank cuts its price target"}
    assert analysts.events("AVGO", [], [cut])[0]["description"] == "150.00 per share (prior target unavailable)"


def test_scanner_fans_out_to_personal_watchers_and_uses_same_key_on_retry(monkeypatch):
    import inbox_feeds
    def watchers(conn, *, personal_only):
        assert personal_only
        return {1: {"AVGO"}, 2: {"AVGO"}, 3: {"NVDA"}}
    monkeypatch.setattr(inbox_feeds, "watch_by_user", watchers)
    grade = {"symbol": "AVGO", "date": "2026-12-09", "gradingCompany": "Bank", "action": "downgrade",
             "previousGrade": "Buy", "newGrade": "Hold"}
    def fetch(endpoint, **kwargs):
        return [grade] if endpoint == "grades" else []
    settings, recorded, pushed = {}, set(), []
    def add(*args, **kwargs):
        pair = (kwargs["user_id"], kwargs["key"])
        if pair in recorded:
            return False
        recorded.add(pair)
        return True
    params = dict(now=datetime(2026, 12, 9, 20, tzinfo=timezone.utc),
                  fetch=fetch, add=add, push=lambda user, *a, **kw: pushed.append(user),
                  get=settings.get, put=settings.__setitem__)
    assert analysts.scan(object(), **params) == 2
    assert set(pushed) == {1, 2}
    assert analysts.scan(object(), **params) == 0


def test_public_issuer_parsers_reject_wrong_identity_and_report_partial_coverage():
    from wealth_etf_ingestion import _amplify_top10, _ishares_equities
    csv_contents = ('iShares Semiconductor ETF\nFund Holdings as of,"Dec 08, 2026"\n\n'
                    'Ticker,Name,Sector,Asset Class,Weight (%),Exchange\n'
                    'AVGO,Broadcom,Technology,Equity,8.68,NASDAQ\n'
                    'USD,Cash,Cash,Cash,0.10,-\n').encode()
    assert _ishares_equities(csv_contents, "iShares Semiconductor ETF") == {
        "as_of": "2026-12-08", "constituents": [{"ticker": "AVGO", "weight_pct": 8.68, "sector": "Technology"}]}
    with pytest.raises(ValueError):
        _ishares_equities(csv_contents, "Different ETF")
    html = b"""<div data-fund="HACK" data-type="holdings">
        <span>Data as of </span><span class="data-as-of-date">12/09/2026</span></div>
        <div data-widget="top-holdings-table" data-fund="HACK"><table><tbody><tr>
        <td class="col-ticker">AVGO</td><td class="col-weight">4.93%</td>
        </tr></tbody></table></div>"""
    assert _amplify_top10(html, "HACK") == {"as_of": "2026-12-09",
                                           "constituents": [{"ticker": "AVGO", "weight_pct": 4.93}]}
    with pytest.raises(ValueError):
        _amplify_top10(html, "SOXX")


def test_command_center_market_apis_and_markup(monkeypatch):
    import market_engine
    import web_app
    client = web_app.app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = 1
    monkeypatch.setattr(market_engine, "live_quotes", lambda tickers: {"XLV": {"price": 125, "change_pct": 0.5}})
    assert len([r for r in client.get("/api/globe/etfs").get_json()["rows"] if r["group"] == "Sectors"]) == 11
    import app
    monkeypatch.setattr(app, "_symbol_search_results", lambda query: [
        {"symbol": "QQQM", "name": "Nasdaq-100 ETF", "type": "ETF"},
        {"symbol": "QQQ", "name": "Nasdaq-100 ETF", "type": "ETF"},
        {"symbol": "NDAQ", "name": "Nasdaq", "type": "Stock"}])
    assert [row["symbol"] for row in client.get("/api/globe/etfs?q=Nasdaq").get_json()["matches"]] == ["QQQM"]
    monkeypatch.setattr(globe, "history", lambda **kwargs: ({"SPY": {"2026-12-03": 100, "2026-12-04": 105}}, False))
    replay = client.get("/api/globe/replay?window=5d").get_json()
    assert replay["frames"][-1]["rows"]["SPY"]["change_pct"] == 5
    assert client.get("/api/globe/replay?window=unknown").status_code == 400
    assert client.get("/api/wealth/etf-overlap?fund=NotAFund").status_code == 400
    html = client.get("/").get_data(as_text=True)
    assert 'data-mode="etfs"' in html and 'id="gi-overlap-form"' in html
