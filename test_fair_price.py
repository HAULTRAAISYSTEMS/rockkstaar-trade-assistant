"""Fair Price: four methods, median, verdict and a quality-tuned ladder."""
import fair_price as fp

BASE = dict(shares=1e9, growth=0.20, net_income=5e9, fcf=5e9, revenue=20e9,
            net_margins=[0.24, 0.25, 0.25, 0.26, 0.25], fcf_margins=[0.25] * 5, cash_ps=0.0)


def test_uses_the_middle_of_the_methods():
    r = fp.build(price=100.0, own_history_price=120.0, **BASE)
    vals = sorted(m["value"] for m in r["methods"])
    assert len(vals) == 3 and r["fair"] == vals[1]


def test_too_expensive_says_where_to_buy():
    r = fp.build(price=400.0, **BASE)
    assert r["verdict"] == "TOO EXPENSIVE"
    assert r["ladder"]["start"] < r["fair"] < 400
    assert "Start buying at" in r["line"]


def test_ladder_and_verdict_bands():
    fair = fp.build(price=100.0, **BASE)["fair"]
    start = fair * 0.75
    assert fp.build(price=fair * 1.05, **BASE)["verdict"] == "STRETCHED"
    assert fp.build(price=fair * 0.9, **BASE)["verdict"] == "FAIR"
    assert fp.build(price=start * 0.95, **BASE)["verdict"] == "BUY ZONE"
    assert fp.build(price=start * 0.7, **BASE)["verdict"] == "DEEP VALUE"


def test_quality_tunes_the_margin_of_safety():
    strong = fp.build(price=100.0, quality=8.5, **BASE)
    weak = fp.build(price=100.0, quality=5.0, **BASE)
    std = fp.build(price=100.0, **BASE)
    assert strong["margin_of_safety"] == 0.15 and weak["margin_of_safety"] == 0.35 and std["margin_of_safety"] == 0.25


def test_peak_margins_are_valued_on_the_cycle_average():
    peak = dict(BASE, net_income=11e9, fcf=11e9, net_margins=[0.20, 0.18, 0.22, 0.20, 0.55],
                fcf_margins=[0.2, 0.18, 0.22, 0.2, 0.55], industry="Semiconductors")
    r = fp.build(price=100.0, **peak)
    naive = fp.build(price=100.0, **dict(peak, industry=None, net_margins=None, fcf_margins=None))
    assert r["cyclical"] and r["basis_note"]
    assert r["fair"] < naive["fair"] * 0.6          # a record year is not the new normal


def test_growth_fades_so_hot_growth_is_not_paid_forever():
    hot = fp.build(price=100.0, **dict(BASE, growth=0.80))
    assert hot["methods"][0]["value"] <= 5e9 * 1.4 / 1e9 * fp.PE_MAX + 1e-6


def test_no_shares_or_no_earnings_is_honest():
    assert not fp.build(price=10.0, **dict(BASE, shares=None))["available"]
    assert not fp.build(price=10.0, **dict(BASE, net_income=-1, fcf=-1))["available"]


def test_from_fundamentals_never_raises():
    assert fp.from_fundamentals(None, "X", 10.0)["available"] is False
    assert fp.from_fundamentals({"history": "bad"}, "X", 10.0)["available"] is False
