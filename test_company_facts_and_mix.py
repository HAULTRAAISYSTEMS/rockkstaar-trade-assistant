import company_facts
import research_workbench as rw


SUB = {"cik": "936395", "tickers": ["CIEN"], "exchanges": ["NYSE"], "fiscalYearEnd": "1031",
       "sicDescription": "TELEPHONE & TELEGRAPH APPARATUS", "stateOfIncorporation": "DE",
       "addresses": {"business": {"city": "HANOVER", "stateOrCountry": "MD"}}}


def test_facts_are_exactly_what_the_sec_record_states():
    f = company_facts.parse(SUB, "CIEN")
    assert f == {"exchange": "NYSE", "headquarters": "Hanover, Maryland", "incorporated": "Delaware",
                 "fiscal_year_end": "Oct 31", "sec_industry": "Telephone & Telegraph Apparatus",
                 "source": "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0000936395", "available": True}


def test_foreign_codes_and_bad_dates_are_left_out_not_guessed():
    sub = dict(SUB, stateOfIncorporation="E9", fiscalYearEnd="9999",
               addresses={"business": {"city": "TOKYO", "stateOrCountry": "M0"}})
    f = company_facts.parse(sub, "CIEN")
    assert f["headquarters"] is None and f["incorporated"] is None and f["fiscal_year_end"] is None
    assert f["exchange"] == "NYSE"


def test_exchange_matches_the_ticker_when_a_filer_has_several():
    sub = dict(SUB, tickers=["AAA", "AAA-P"], exchanges=["NYSE", "Nasdaq"])
    assert company_facts.parse(sub, "AAA-P")["exchange"] == "Nasdaq"
    assert company_facts.parse(sub, "ZZZ")["exchange"] is None


def test_empty_record_is_unavailable():
    assert company_facts.parse({}, "X")["available"] is False
    assert company_facts.parse(None, "X")["available"] is False


def test_fetch_never_raises_and_caches(monkeypatch):
    import fundamentals_engine as fe
    company_facts.clear_cache()
    calls = []

    class R:
        status_code = 200
        def json(self): return SUB

    monkeypatch.setattr(fe, "_edgar_cik", lambda t: ("0000936395", "Ciena"))
    monkeypatch.setattr(fe._req_module, "get", lambda *a, **k: calls.append(1) or R())
    assert company_facts.fetch("CIEN")["available"] and company_facts.fetch("CIEN")["available"]
    assert len(calls) == 1
    company_facts.clear_cache()
    monkeypatch.setattr(fe._req_module, "get", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert company_facts.fetch("CIEN") == {"available": False}


def _raw(n_members=3):
    members = [{"name": f"M{i}", "value": 200 - i * 10, "share": 0, "yoy": 0.1} for i in range(n_members)]
    total = sum(m["value"] for m in members)
    return {"available": True, "form": "10-K", "filed": "2026-12-10", "source": "https://www.sec.gov/x",
            "axes": [{"axis": "Segments", "years": [{"period_end": "2026-10-31", "total": total, "members": members}]}]}


def test_mix_keeps_the_filings_numbers_and_shares_add_to_one():
    v = rw.mix_view(_raw(3))
    m = v["axes"][0]["members"]
    assert [x["name"] for x in m] == ["M0", "M1", "M2"] and abs(sum(x["share"] for x in m) - 1) < 1e-9


def test_small_members_roll_into_one_labelled_all_other_row():
    v = rw.mix_view(_raw(12))
    m = v["axes"][0]["members"]
    assert len(m) == rw.MIX_TOP + 1 and m[-1]["name"] == "All other" and m[-1]["yoy"] is None
    assert abs(sum(x["share"] for x in m) - 1) < 1e-9


def test_unavailable_or_pending_breakdowns_show_no_numbers():
    assert rw.mix_view({"available": False, "note": "none"})["axes"] == []
    v = rw.mix_view({"available": False, "pending": True, "note": "Reading…"})
    assert v["pending"] and v["axes"] == []
    assert rw.mix_view(None)["available"] is False


def test_pending_or_empty_profile_is_retried_soon_not_held_for_an_hour():
    assert rw._has_nothing("profile", {"facts": {"available": True}, "mix": {"pending": True}}) is True
    assert rw._has_nothing("profile", {"facts": {"available": False}, "mix": {"available": False}}) is True
    assert rw._has_nothing("profile", {"facts": {"available": True}, "mix": {"available": True}}) is False
    assert "profile" in rw._TTL


def test_profile_section_loads_without_blocking(monkeypatch):
    import intel_hub
    monkeypatch.setattr(company_facts, "fetch", lambda t: {"available": True, "exchange": "NYSE"})
    seen = {}
    monkeypatch.setattr(intel_hub, "segments", lambda t, **k: seen.update(k) or _raw(2))
    data = rw._load("CIEN", "profile", True)
    assert data["facts"]["exchange"] == "NYSE" and data["mix"]["available"]
    assert seen == {"background": True}               # never the blocking path, even on Refresh
