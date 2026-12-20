"""AI-draft numbers are compared with the filed figures; conflicts show before anyone confirms."""
import mcff_claims as C


def fund():
    def row(end, rev, gp, oi, ni, sh):
        return {"period_end": end, "revenue": rev, "gross_profit": gp, "operating_income": oi,
                "net_income": ni, "diluted_shares": sh}
    return {"business_history": [
        row("2026-06-30", 3000, 1840, 1250, 1070, 132), row("2025-06-30", 2700, 1650, 1100, 930, 134),
        row("2024-06-30", 2400, 1470, 940, 800, 136), row("2023-06-30", 2200, 1340, 830, 700, 138),
        row("2022-06-30", 2000, 1220, 740, 640, 140), row("2021-06-30", 1800, 1090, 660, 570, 142)],
        "sections": [{"rows": [{"key": "roic", "value": "41.0%"}, {"key": "roe", "value": "87%"}]}]}


def by_metric(res, gate):
    return {c["metric"]: c for c in res[gate]["claims"]}


def test_matching_and_differing_claims_are_labeled():
    text = ("Gross margin has held near 61-62% over five years. Operating margin is 55% today. "
            "ROIC has ranged 30-44% over five years.")
    res = C.check({"moat": text}, fund())
    m = by_metric(res, "moat")
    assert m["Gross margin"]["status"] == "matches"
    assert m["Operating margin"]["status"] == "differs" and "Filed range" in m["Operating margin"]["detail"]
    assert m["ROIC"]["status"] == "matches"


def test_two_drafts_stating_roic_differently_are_flagged():
    res = C.check({"moat": "ROIC has ranged 30-44% over five years.",
                   "ceo": "ROIC has held in the 39-41% range over five fiscal years."}, fund())
    assert res["ceo"]["conflicts"] and "cannot both be right" in res["ceo"]["conflicts"][0]
    assert not res["moat"]["conflicts"]


def test_same_roic_in_two_drafts_is_not_a_conflict():
    res = C.check({"moat": "ROIC is 41%.", "ceo": "ROIC is 41.5%."}, fund())
    assert not res["ceo"]["conflicts"]


def test_revenue_growth_needs_growth_words_and_share_change_reads_direction():
    f = fund()
    res = C.check({"moat": "Revenue has compounded at 10.8%/yr over five years. A customer is 40% of revenue.",
                   "ceo": "Share count has declined 4.3% over three years."}, f)
    assert [c["metric"] for c in res["moat"]["claims"]] == ["Revenue growth per year"]
    assert res["moat"]["claims"][0]["status"] == "matches"
    assert res["ceo"]["claims"][0]["status"] == "matches"      # 138 -> 132 is -4.3% over 3y
    wrong = C.check({"ceo": "Share count has declined 20%."}, f)["ceo"]["claims"][0]
    assert wrong["status"] == "differs"


def test_no_filed_figure_means_not_checked_never_verified():
    res = C.check({"moat": "ROE of 87% is very high."}, {"business_history": [], "sections": []})
    assert res["moat"]["claims"][0]["status"] == "not_checked"
    assert C.check({"moat": "No numbers here."}, fund())["moat"]["claims"] == []


def test_panel_shows_claims_and_auto_status_without_marking_anything_verified():
    panel = open("templates/_mcff_panel.html", encoding="utf-8").read()
    assert "/check-claims" in panel and "data-claims" in panel and "Agreeing with the data on this page is not verification" in panel
    assert "/api/wealth/mcff/auto" in panel and "data-auto-toggle" in panel
