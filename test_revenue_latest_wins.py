import fundamentals_engine as fe


def fact(end, val, filed, form="10-K"):
    start = f"{int(end[:4]) - 1}-{end[5:]}"
    start = f"{end[:4]}-01-01" if end.endswith("12-31") else start
    return {"start": f"{end[:4]}-01-01", "end": end, "val": val, "form": form, "filed": filed,
            "accn": f"{form}-{filed}-{end}", "fy": int(end[:4]), "fp": "FY"}


def run(monkeypatch, gaap):
    facts = {"cik": 1, "facts": {"us-gaap": gaap}}

    class R:
        status_code = 200

        def json(self):
            return facts
    monkeypatch.setattr(fe._req_module, "get", lambda *a, **k: R())
    monkeypatch.setattr(fe, "_edgar_cik", lambda t: ("0000000001", "Test Co"))
    return fe._fetch_fundamentals_edgar("TST")


def u(rows):
    return {"units": {"USD": rows}}


def test_later_filed_total_replaces_an_older_restated_tag(monkeypatch):
    rfc = u([fact("2021-12-31", 29_845, "2022-02-10"), fact("2022-12-31", 22_237, "2023-02-10")])
    rev = u([fact("2021-12-31", 18_884, "2022-02-10"), fact("2022-12-31", 25_098, "2023-02-15"),
             fact("2023-12-31", 28_167, "2024-02-15")])
    raw = run(monkeypatch, {"RevenueFromContractWithCustomerExcludingAssessedTax": rfc, "Revenues": rev})
    assert raw["revenue"][0] == 28_167
    assert 25_098 in raw["revenue"]


def test_first_concept_stays_when_amounts_agree_within_two_percent(monkeypatch):
    rfc = u([fact("2022-12-31", 1000, "2023-02-10"), fact("2023-12-31", 1100, "2024-02-10")])
    rev = u([fact("2022-12-31", 1010, "2023-03-01"), fact("2023-12-31", 1105, "2024-03-01")])
    raw = run(monkeypatch, {"RevenueFromContractWithCustomerExcludingAssessedTax": rfc, "Revenues": rev})
    assert raw["revenue"][:2] == [1100, 1000]


def test_earlier_filed_second_concept_never_overrides(monkeypatch):
    rfc = u([fact("2022-12-31", 1000, "2023-03-10"), fact("2023-12-31", 1100, "2024-03-10")])
    rev = u([fact("2022-12-31", 5000, "2023-02-01"), fact("2023-12-31", 5500, "2024-02-01")])
    raw = run(monkeypatch, {"RevenueFromContractWithCustomerExcludingAssessedTax": rfc, "Revenues": rev})
    assert raw["revenue"][:2] == [1100, 1000]
