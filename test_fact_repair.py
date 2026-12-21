import fact_repair as fr
import history_extras as he


def F(start, end, val, form="10-K", filed="2026-02-12"):
    return {"start": start, "end": end, "val": val, "form": form, "filed": filed, "accn": form + end}


def lhx_like(year_total_val=21_865, with_ytd=True):
    """FY2025: the year stated under a one-quarter period; 10-Qs give Q1-Q3."""
    facts = [F("2025-01-04", "2025-03-28", 5_132, "10-Q", "2025-05-01"),
             F("2025-03-29", "2025-06-27", 5_426, "10-Q", "2025-07-31"),
             F("2025-06-28", "2025-10-03", 5_659, "10-Q", "2025-10-30"),
             F("2025-10-04", "2026-01-02", year_total_val)]
    if with_ytd:
        facts.append(F("2025-01-04", "2025-10-03", 16_217, "10-Q", "2025-10-30"))
    return facts


def test_year_stated_under_a_quarter_period_is_proved_by_the_nine_months():
    facts = lhx_like()
    year, copies = fr.year_totals(facts)
    assert id(facts[3]) in year and not copies


def test_a_real_fourth_quarter_is_never_promoted():
    facts = lhx_like(year_total_val=5_648)          # a true Q4 figure
    year, copies = fr.year_totals(facts)
    assert not year and not copies


def test_without_a_nine_month_figure_nothing_is_assumed():
    facts = lhx_like(with_ytd=False)
    assert fr.year_totals(facts) == (set(), set())


def test_a_total_that_leaves_an_implausible_fourth_quarter_is_not_accepted():
    facts = lhx_like(year_total_val=40_000)         # would imply a $23.8B quarter
    assert fr.year_totals(facts) == (set(), set())


def test_a_copy_of_a_full_year_fact_is_marked_as_a_copy():
    facts = [F("2023-12-30", "2025-01-03", 21_325), F("2024-09-28", "2025-01-03", 21_325)]
    year, copies = fr.year_totals(facts)
    assert not year and id(facts[1]) in copies


def test_losses_and_missing_values_are_left_alone():
    facts = lhx_like()
    facts[3]["val"] = -21_865
    assert fr.year_totals(facts) == (set(), set())
    assert fr.year_totals(None) == (set(), set())
    assert fr.year_totals([{"end": "2026-01-02"}]) == (set(), set())


def test_quarterly_chart_derives_the_fourth_quarter_instead_of_plotting_the_year():
    facts = lhx_like()
    out = he.quarterly(facts, annual={"2026-01-02": 21_865})
    q4 = next(r for r in out if r["end"] == "2026-01-02")
    assert q4["derived"] and q4["val"] == 21_865 - (5_132 + 5_426 + 5_659)
    assert max(r["val"] for r in out) < 6_000


def test_quarterly_chart_drops_a_copy_of_the_year():
    facts = [F("2023-12-30", "2025-01-03", 21_325), F("2024-09-28", "2025-01-03", 21_325)]
    assert he.quarterly(facts) == []


def test_engine_reads_the_latest_year_from_a_quarter_period_fact(monkeypatch):
    import fundamentals_engine as fe

    def annual(end, val):
        start = f"{int(end[:4]) - 1}-{end[5:]}"
        return F(start, end, val, filed=f"{int(end[:4]) + 1}-02-12")
    rev = [annual("2023-12-29", 19_419), annual("2025-01-03", 21_325)] + lhx_like()
    facts = {"cik": 202058, "facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": rev}}}}}

    class R:
        status_code = 200

        def json(self):
            return facts
    monkeypatch.setattr(fe._req_module, "get", lambda *a, **k: R())
    monkeypatch.setattr(fe, "_edgar_cik", lambda t: ("0000202058", "L3Harris"))
    raw = fe._fetch_fundamentals_edgar("LHX")
    assert raw["revenue"][0] == 21_865 and raw["revenue"][1] == 21_325


def test_price_ruler_places_today_against_good_and_fair():
    import report_card as rc
    zone = {"price": 272.0, "value": 200.0}
    r = rc._price_ruler(zone, None, verified=False)
    assert r["fair"] == 200.0 and r["good"] == 150.0 and r["where"] == "high" and not r["verified"]
    assert rc._price_ruler({"price": 140, "value": 200}, None, False)["where"] == "good"
    assert rc._price_ruler({"price": 190, "value": 200}, None, False)["where"] == "fair"
    assert rc._price_ruler({"price": 100, "value": 0}, [{"fair": 90}, {"fair": 110}, {"fair": 100}], False)["fair"] == 100
    assert rc._price_ruler({"price": 100}, None, False) is None
    v = rc._price_ruler({"price": 100, "value": 200, "entry_policy": {"entry_ceiling": 120}}, None, True)
    assert v["good"] == 120 and v["verified"] and v["where"] == "good"


def test_research_only_quadrant_carries_a_hint_and_a_ruler():
    import report_card as rc
    q = rc.quadrant({"available": True, "tier": "weak"}, {"available": True, "actionable": False,
                    "price": 272.0, "value": 200.0, "zone_label": "x"})
    assert q["quality"] == "weak" and q["price"] == "unclear" and q["price_hint"] == "high" and q["ruler"]["good"] == 150.0
