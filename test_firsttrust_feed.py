import pytest
import wealth_etf_ingestion as ing

ID = "First Trust Nasdaq Cybersecurity ETF (CIBR)"


def _page(title=ID, date="12/24/2026", rows=(("Cisco", "CSCO", "9.19"), ("Palo Alto", "PANW", "8.39"), ("Cash", "$CASH", "1.00"))):
    body = "".join(f"<tr><td>{n}</td><td>{t}</td><td>c</td><td>cls</td><td>1</td><td>$1</td><td align='right'>{w}%</td></tr>" for n, t, w in rows)
    return (f"<html><head><title>\n\t{title}\n</title></head><body><span>Holdings of the Fund as of {date}</span>"
            f"<table><tr class=\"fundSilverGridHeader\"><td>x</td></tr>{body}</table></body></html>").encode()


def test_parses_dated_us_tickers_and_skips_cash():
    d = ing._firsttrust_html(_page(), ID)
    assert d["as_of"] == "2026-12-24" and [c["ticker"] for c in d["constituents"]] == ["CSCO", "PANW"]


@pytest.mark.parametrize("bad", [_page(title="First Trust Other ETF (XXXX)"), _page(date="soon"), _page(rows=())])
def test_wrong_fund_missing_date_or_no_rows_is_rejected(bad):
    with pytest.raises(ValueError):
        ing._firsttrust_html(bad, ID)


def test_cibr_is_configured_https_on_first_trust():
    cfg = ing.PUBLIC_EQUITY_FEEDS["CIBR"]
    assert cfg["hostname"] == "www.ftportfolios.com" and cfg["url"].startswith("https://www.ftportfolios.com/")
    assert cfg["identifier"] == ID and cfg["format"] == "firsttrust_html"


def test_end_to_end_snapshot_is_validated_and_partial_coverage_is_flagged():
    class R:
        content = _page()
        def raise_for_status(self): pass
    snaps, errs = ing.fetch_issuer_snapshots(["CIBR"], fetch=lambda *a, **k: R(), include_public=True)
    assert not errs and snaps["CIBR"]["complete"] is False and snaps["CIBR"]["coverage_pct"] == 17.58
