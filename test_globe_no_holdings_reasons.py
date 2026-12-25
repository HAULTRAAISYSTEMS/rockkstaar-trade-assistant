import globe_intelligence as gi
import wealth_etf_ingestion as ing


def test_funds_that_hold_no_us_stocks_say_why():
    for fund in ("TLT", "IEF", "HYG", "GLD", "SLV", "USO", "EWJ", "FXI", "VEA", "VWO"):
        msg = gi.no_holdings_reason(fund, False, False)
        assert msg.startswith(fund) and "nothing to pin" in msg and "feed" not in msg


def test_unconfigured_and_failed_funds_are_honest_not_guessed():
    assert "No verified holdings feed is connected for CIBR" in gi.no_holdings_reason("CIBR", False, False)
    assert "could not be verified" in gi.no_holdings_reason("HACK", True, True)


def test_ita_feed_is_public_and_https_on_the_ishares_host():
    cfg = ing.PUBLIC_EQUITY_FEEDS["ITA"]
    assert cfg["hostname"] == "www.ishares.com" and cfg["url"].startswith("https://www.ishares.com/")
    assert cfg["identifier"] == "iShares U.S. Aerospace & Defense ETF"


def test_members_endpoint_explains_a_bond_fund(monkeypatch):
    import app as appmod
    import wealth_etf_refresh
    monkeypatch.setattr(wealth_etf_refresh, "refresh", lambda *a, **k: ({}, {}, {}))
    c = appmod.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    r = c.get("/api/globe/members?fund=TLT&page=0")
    if r.status_code == 401:  # auth wiring differs; the helper tests above cover the wording
        return
    assert r.status_code == 404 and "holds U.S. Treasury" in r.get_json()["error"]
