import fair_price as fp


def _build(**kw):
    base = dict(price=100, shares=1000, growth=0.12, net_income=60_000, fcf=50_000, revenue=400_000,
                net_margins=[.15, .15, .15], fcf_margins=[.12, .12, .12], own_history_price=110)
    base.update(kw)
    return fp.build(**base)


def test_range_spans_methods_and_keeps_fair_price_unchanged():
    without = _build()
    with_sbc = _build(sbc=10_000, reported_fcf=50_000)
    assert with_sbc["fair"] == without["fair"] and with_sbc["verdict"] == without["verdict"]
    r = with_sbc["range"]
    vals = [m["value"] for m in with_sbc["methods"]]
    assert r["high"] == max(vals) and r["base"] == with_sbc["fair"]
    assert r["low"] <= min(vals) and r["note"].startswith("Spread")


def test_stock_pay_lowers_low_end_when_cash_flow_after_it_is_lower():
    out = _build(sbc=45_000, reported_fcf=50_000)
    sp = out["stock_pay"]
    assert sp["pct_fcf"] == 0.9 and sp["tone"] == "neg"
    assert sp["owner_value"] and sp["owner_value"] < next(m["value"] for m in out["methods"] if m["key"] == "dcf")
    assert out["range"]["low"] == sp["owner_value"] and out["range"]["low_from"] == "Cash flow after stock pay"
    assert any(c["label"] == "Stock pay" for c in out["checks"])


def test_small_stock_pay_is_positive_and_missing_figure_is_not_guessed():
    assert _build(sbc=1_000, reported_fcf=50_000)["stock_pay"]["tone"] == "pos"
    none = _build()
    assert none["stock_pay"] is None and not any(c["label"] == "Stock pay" for c in none["checks"])


def test_negative_cash_flow_after_stock_pay_has_no_owner_value():
    sp = _build(sbc=60_000, reported_fcf=50_000)["stock_pay"]
    assert sp["owner_value"] is None and "negative" in sp["line"]


def test_single_method_gives_no_range():
    out = fp.build(price=100, shares=1000, growth=0.1, net_income=None, fcf=50_000)
    assert len(out["methods"]) == 1 and out["range"] is None


def test_zero_or_missing_sbc_is_ignored():
    assert fp.stock_comp_view(0, 50_000, 400_000, 1000, .1, 0) is None
    assert fp.stock_comp_view(None, 50_000, 400_000, 1000, .1, 0) is None


def test_engine_passes_range_and_stock_pay_without_moving_fair_value():
    import valuation_engine as ve
    f = _build(sbc=10_000, reported_fcf=50_000)
    fund = {"history": [], "business_history": []}
    a = ve.analyze(f, fund, 100.0)
    plain = ve.analyze(_build(), fund, 100.0)
    if a.get("available"):
        assert a["fair"] == plain["fair"] and a["zone"] == plain["zone"]
        assert a["range"]["base"] == a["fair"] and a["stock_pay"]["sbc"] == 10_000
