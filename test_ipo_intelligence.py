from datetime import date, datetime
import json

from flask import Flask
import pytest

import ipo_filings
import ipo_intelligence as ipo
import ipo_refresh

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=ipo.ET)
ANT_URL = "https://www.sec.gov/Archives/edgar/data/2130357/000162828026074944/anthropicpbc-424b4.htm"


@pytest.fixture
def db(monkeypatch, tmp_path):
    import database
    from migration_runner import run_migrations
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "ipo.sqlite"))
    database.init_db()
    run_migrations()
    conn = database.get_db()
    yield conn
    conn.close()


def scopes(_):
    return {"ANT"}, set()


def test_seeded_anthropic_identity_schedule_and_no_fabricated_float(db):
    events = ipo.calendar(db, 1, ticker="ANT", today=NOW.date(), scope_resolver=scopes)
    listing = next(e for e in events if e["kind"] == "ipo")
    december = next(e for e in events if e["day"] == "2026-12-15")
    assert listing["day"] == "2026-11-19" and listing["issuer"] == "Anthropic, PBC"
    assert december["at"] == "2026-12-15T06:00:00-05:00" and december["countdown"] == 4
    assert december["shares"] == 303_000_000 and december["share_basis"] == "up to"
    assert december["url"] == ANT_URL and december["risk"]["score"] is None
    assert not december["valuation"]["can_alert"] and december["risk"]["float_pct"] is None
    q1 = next(e for e in events if (e.get("rule") or {}).get("backstop") == "2027-05-17")
    assert q1["status"] == "conditional" and q1["day"] is None and q1["deadline"] == "2027-05-17"
    assert not ipo.calendar(db, 1, ticker="ANT", scope="portfolio", today=NOW.date(), scope_resolver=scopes)
    assert len(ipo.calendar(db, 1, ticker="ANT", start=date(2026, 12, 15), end=date(2026, 12, 15),
                            today=NOW.date(), scope_resolver=scopes)) == 1


def test_conditional_dates_skip_weekends_and_holidays_and_use_first_clause():
    event = {"rule": {"period": "2026-12-31", "days": 2, "basis": "trading", "backstop": "2027-02-20"},
             "status": "conditional", "timing": "06:00"}
    resolved = ipo.resolve_date(event, {"2026-12-31": "2027-01-15"}, date(2027, 1, 16))
    assert resolved["day"] == "2027-01-20" and resolved["status"] == "confirmed"
    assert ipo.resolve_date(event, {}, date(2027, 2, 20))["status"] == "conditional"
    backstop = ipo.resolve_date(event, {"2026-12-31": "2027-02-22"}, date(2027, 2, 23))
    assert backstop["day"] == "2027-02-19" and backstop["timing"] == "16:00"


def test_generic_prospectus_and_offering_distinguish_proposal_from_dilution():
    document = {"cik": "123456", "ticker": "ABCD", "issuer": "Example", "form": "424B4",
                "filed": "2026-12-10", "accession": "0000123456-26-000012",
                "url": "https://www.sec.gov/Archives/edgar/data/123456/000012345626000012/example.htm"}
    sample = """<p>This is our initial public offering. Shares are expected to begin trading on December 18, 2026.</p>
        <p>The lock-up period will expire on June 10, 2027.</p>"""
    events = ipo_filings.extract(sample, document)
    assert {(e["kind"], e["status"], e["day"]) for e in events} == {
        ("ipo", "estimated", "2026-12-18"), ("unlock", "confirmed", "2027-06-10")}
    html = "<p>The selling stockholders are offering 2 million shares. We are offering 3 million shares.</p>"
    offering, = ipo_filings.extract(html, {**document, "form": "424B5"})
    assert offering["shares"] == 2_000_000 and offering["new_shares"] == 3_000_000
    assert ipo_filings.extract("This shelf registration covers the possible sale of 9 million shares.", document) == []


def test_earnings_trigger_does_not_promote_fiscal_period_end_to_confirmed():
    doc = {"cik": "2130357", "ticker": "ANT", "issuer": "Anthropic, PBC", "form": "424B4",
           "filed": "2026-11-19", "accession": "0001628280-26-074944", "url": ANT_URL}
    html = """<p>Prospectus dated November 18, 2026</p><table><tr><th>Available for Sale</th><th>Total shares</th></tr>
    <tr><td>The earlier of (x) the second full trading day immediately following the public release of quarterly financial
    results for the fiscal quarter ending March 31, 2027 (the “Q1 Earnings Release Date”) and
    (y) immediately after the close of trading on the 180 th day after the date of this prospectus</td>
    <td>Up to 3.0 billion shares of Class A and Class N common stock.</td></tr></table>"""
    event, = ipo_filings.extract(html, doc)
    assert event["status"] == "conditional" and event["day"] is None
    assert event["rule"]["backstop"] == "2027-05-17"


def test_risk_has_explainable_weights_and_gates():
    event = {"kind": "unlock", "shares": 300, "share_basis": "up to"}
    assert ipo.risk(event, {"adv": 20}, {})["level"] is None
    pressure = ipo.risk(event, {"adv": 10, "float": 500}, {})
    assert pressure["level"] == "Extreme" and pressure["provisional"]
    assert pressure["float_pct"] == .6 and pressure["volume_days"] == 30 and pressure["coverage"] == 60
    assert len(pressure["factors"]) == 6 and sum(row["weight"] for row in pressure["factors"]) == 100


def test_notifications_are_private_deduplicated_and_scoped(db, monkeypatch):
    db.execute("INSERT INTO user_settings(user_id,key,value) VALUES (?,?,?)", (1, "ipo_alerts", "{}"))
    db.commit()
    prefs = lambda _: {"leads": [1], "discount": None}
    now = datetime(2026, 12, 14, 12, tzinfo=ipo.ET)
    assert ipo_refresh.deliver(db, now, preference=prefs, scopes=scopes) == 1
    assert ipo_refresh.deliver(db, now, preference=prefs, scopes=scopes) == 0
    row = db.execute("SELECT user_id, kind, title FROM notifications").fetchone()
    assert row["user_id"] == 1 and row["kind"] == "ipo" and row["title"].startswith("ANT unlock")


def test_discount_reminders_require_authoritative_eligibility_and_only_fire_on_entry(db, monkeypatch):
    import intrinsic_research
    db.execute("INSERT INTO user_settings(user_id,key,value) VALUES (?,?,?)", (1, "ipo_alerts", "{}"))
    db.commit()
    prefs = lambda _: {"leads": [], "discount": 20}
    view = {"can_alert": False, "value": 100, "price": 75}
    monkeypatch.setattr(intrinsic_research, "cached", lambda *a, **kw: {"ANT": {"dollar_value": view}})
    monkeypatch.setattr(intrinsic_research, "apply_quality", lambda c, u, points: points)
    run = lambda: ipo_refresh.deliver(db, NOW, preference=prefs, scopes=scopes, quote_lookup=lambda _: {})
    assert run() == 0
    view["can_alert"] = True
    assert run() == 1 and run() == 0
    view["price"] = 85
    assert run() == 0
    view["price"] = 77
    assert run() == 1


def test_api_requires_identity_and_validates_private_settings(db):
    import ipo_routes
    me = {}
    app = Flask(__name__)
    app.register_blueprint(ipo_routes.create_blueprint(lambda: me))
    client = app.test_client()
    assert client.get("/api/ipo-intelligence").status_code == 401
    me["id"] = 1
    assert client.get("/api/ipo-intelligence?scope=unknown").status_code == 400
    assert client.post("/api/ipo-intelligence/preferences", json={"leads": [15]}).status_code == 400
    assert client.post("/api/ipo-intelligence/preferences", json={"leads": [7], "discount": 20}).status_code == 200
    assert client.get("/api/ipo-intelligence?ticker=ANT").get_json()["preferences"] == {"leads": [7], "discount": 20}
    me["id"] = 2
    assert client.get("/api/ipo-intelligence?ticker=ANT").get_json()["preferences"] == {"leads": [], "discount": None}


def test_source_url_and_signed_reporting_identity():
    assert not ipo_filings.sec_url("https://sec.gov.example.com/Archives/edgar/data/1")
    assert ipo_filings.filing_url(2130357, "0001628280-26-074944", "anthropicpbc-424b4.htm") == ANT_URL
    assert list(ipo_refresh._filings("1", {"cik": 2}, ("ANT", "Unrelated"), NOW.date())) == []


def test_secondary_cover_shares_distinguish_issuer_and_seller_and_class_conversion():
    metadata = dict(ticker="EX", issuer="Example", cik="123", form="424B4", filed="2026-12-09",
                    accession="0000000123-26-000001",
                    url="https://www.sec.gov/Archives/edgar/data/123/000000012326000001/example.htm")
    cover = """This prospectus relates to the sale of (i) 5,238,629 shares of Class A common stock
    of Example, Inc. by Example, L.P. (collectively, the “selling stockholders”) and
    (ii) 4,761,371 shares of Class A common stock by us. We intend to cancel a corresponding
    number of shares of Class B common stock."""
    offering, = ipo_filings.extract(cover, metadata)
    assert offering["shares"] == 5_238_629 and offering["new_shares"] == 4_761_371
    assert "net issuance" in offering["dilution_note"]
    cover = """The selling stockholders identified in this prospectus (the “selling stockholders”)
    are selling 17,110,011 shares. We are not selling any Class A common stock.
    The conversion will not increase the aggregate number of outstanding shares.
    The number of shares of Class A common stock for sale to the general public will be 13,263,858."""
    offering, = ipo_filings.extract(cover, metadata)
    assert offering["shares"] == 17_110_011 and offering["new_shares"] == 0
    assert offering["public_shares"] == 13_263_858 and "will not increase" in offering["dilution_note"]


def test_actual_earnings_dateline_excludes_calendar_guess_and_preliminary_results(db):
    import earnings_parse

    insert = """INSERT INTO earnings_results
      (id,ticker,period_key,period_end,event_date,filed,detected_at,source,verified,data)
      VALUES(?,?,?,?,?,?,?,?,?,?)"""
    arguments = ("ant-b", "ANT", "annual", "2026-12-31", "2027-02-10", "2027-02-12", "2027-02-12T20:00:00", "sec", 1)
    db.execute(insert, (*arguments, "{}"))
    db.commit()

    def get():
        return next(e for e in ipo.calendar(db, 1, ticker="ANT", today=date(2027, 2, 12), scope_resolver=scopes)
                    if e["key"] == "2026-12-31:trading:2")

    assert get()["status"] == "conditional"
    preliminary = earnings_parse.parse("<h2>Preliminary financial results</h2><p>February 12, 2027 — Example announced results.</p>")
    assert preliminary["preliminary_results"] and preliminary["public_release_date"] == "2027-02-12"
    db.execute("UPDATE earnings_results SET data=? WHERE id='ant-b'", (json.dumps(preliminary),))
    assert get()["status"] == "conditional"
    final = earnings_parse.parse("<h2>Full year results</h2><p>February 12, 2027 — Example announced results.</p>")
    db.execute("UPDATE earnings_results SET data=? WHERE id='ant-b'", (json.dumps(final),))
    assert get()["day"] == "2027-02-17" and get()["status"] == "confirmed"
