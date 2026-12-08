"""Company Report Card: growth streaks, quarterly dots, quality grade, red flags, quadrant, peers."""
import report_card as rc


def _bh(years, rev, ni=None, cfo=None, capex=None, shares=None, gp=None, ar=None, debt=None):
    out = []
    for i, y in enumerate(years):
        out.append({"period_end": f"{y}-12-31", "revenue": rev[i],
                    "net_income": ni[i] if ni else None, "cfo": cfo[i] if cfo else None,
                    "capex": capex[i] if capex else None, "diluted_shares": shares[i] if shares else None,
                    "gross_profit": gp[i] if gp else None, "receivables": ar[i] if ar else None,
                    "debt": debt[i] if debt else None})
    return out[::-1]


def test_streak_counts_only_back_to_back_years_and_growth_rates():
    s = rc.streak([("2014-12-31", 100.0), ("2020-12-31", 150.0), ("2021-12-31", 160.0),
                   ("2022-12-31", 170.0), ("2023-12-31", 165.0), ("2024-12-31", 180.0)])
    assert (s["ups"], s["of"]) == (3, 4)           # 2014→2020 is a gap, not a step
    assert abs(s["cagr3"] - ((180 / 160) ** (1 / 3) - 1)) < 1e-9
    assert abs(s["cagr10"] - ((180 / 100) ** (1 / 10) - 1)) < 1e-9
    assert s["cagr5"] is None                       # no 2019 filing


def test_consistent_grower_label_needs_positive_recent_growth():
    up = [(f"{y}-12-31", 100 * 1.1 ** i) for i, y in enumerate(range(2014, 2025))]
    assert rc.streak(up)["label"] == "Consistent grower"
    fading = up[:-3] + [("2022-12-31", 150.0), ("2023-12-31", 151.0), ("2024-12-31", 152.0)]
    assert rc.streak(fading)["label"] != "Consistent grower"
    down = [(f"{y}-12-31", 100 * 0.9 ** i) for i, y in enumerate(range(2014, 2025))]
    assert rc.streak(down)["label"] == "Shrinking"


def test_quarter_dots_compare_same_quarter_a_year_earlier():
    q = [{"end": e, "val": v} for e, v in [("2026-09-30", 120), ("2026-06-30", 90), ("2025-09-30", 100), ("2025-06-30", 100)]]
    d = rc.quarter_dots(q)
    assert [x["end"] for x in d] == ["2026-06-30", "2026-09-30"]
    assert d[0]["up"] is False and d[1]["up"] is True and abs(d[1]["change"] - 0.2) < 1e-9


def _great():
    yrs = list(range(2015, 2026))
    rev = [100 * 1.1 ** i for i in range(11)]
    return {"business_history": _bh(yrs, rev, ni=[r * .3 for r in rev], cfo=[r * .36 for r in rev],
                                     capex=[r * .04 for r in rev], shares=[100 * .99 ** i for i in range(11)],
                                     gp=[r * .7 for r in rev], ar=[r * .1 for r in rev], debt=[50.0] * 11),
            "history": [{"period_end": f"{y}-12-31", "roic_num": 0.25, "gross_margin_num": 0.7} for y in yrs[-5:]],
            "capital": {"debt": 50.0, "cash": 200.0}}


def test_a_great_business_grades_A_with_no_flags():
    c = rc.build(_great(), zone={"available": True, "zone": "accumulate", "zone_label": "Accumulate"})
    assert c["grade"]["letter"] == "A" and c["grade"]["used"] == 6
    assert c["flags"] == []
    assert c["quadrant"]["title"] == "Great company at a good price"
    assert c["growth"]["revenue"]["label"] == "Consistent grower"


def test_flags_fire_on_the_classic_warning_signs():
    yrs = list(range(2020, 2026))
    rev = [100, 110, 120, 130, 140, 150.0]
    d = {"business_history": _bh(yrs, rev, ni=[10, 11, 12, 12, 12, 12.0], cfo=[5, 5, -1, -2, 1, -3.0], capex=[3] * 6,
                                  shares=[100, 104, 109, 114, 119, 125.0], gp=[50, 50, 49, 47, 45, 43.0],
                                  ar=[10, 11, 12, 13, 14, 20.0], debt=[100, 100, 100, 120, 150, 200.0]),
         "history": [], "capital": {}}
    keys = {f["key"] for f in rc.red_flags(rc.yearly_series(d))}
    assert keys == {"receivables", "margins", "debt", "dilution", "cash"}


def test_missing_checks_are_left_out_not_counted():
    d = {"business_history": _bh([2023, 2024, 2025], [1, 2, 3.0]), "history": [], "capital": {}}
    c = rc.build(d)
    assert c["available"] and not c["grade"]["available"]
    assert all(not x["available"] for x in c["checks"])
    assert not c["quadrant"]["available"]


def test_grade_bands():
    mk = lambda pts: [{"available": True, "points": p} for p in pts]
    assert rc.grade(mk([2, 2, 2, 2, 2, 1]))["letter"] == "A"
    assert rc.grade(mk([2, 2, 1, 1, 1, 1]))["letter"] == "C"
    assert rc.grade(mk([0, 0, 0, 1, 1, 0]))["letter"] == "F"
    assert not rc.grade(mk([2, 2, 2]))["available"]


def test_peers_table_ranks_and_converts_percent():
    m = {"A": {"roicTTM": 30, "grossMarginTTM": 70, "netProfitMarginTTM": 25, "revenueGrowth5Y": 10, "totalDebt/totalEquityQuarterly": 0.2},
         "B": {"roicTTM": 10, "grossMarginTTM": 40, "netProfitMarginTTM": 5, "revenueGrowth5Y": 3, "totalDebt/totalEquityQuarterly": 1.0},
         "C": {"roicTTM": 20, "grossMarginTTM": 50, "netProfitMarginTTM": 15, "revenueGrowth5Y": 20, "totalDebt/totalEquityQuarterly": 0.1}}
    t = rc.peers_table("A", ["B", "C", "A"], lambda x: m.get(x))
    assert [r["ticker"] for r in t["rows"]] == ["A", "B", "C"]
    assert t["rows"][0]["roic"] == 0.30 and t["ranks"]["roic"] == "1 of 3"
    assert t["ranks"]["growth5"] == "2 of 3" and t["ranks"]["debt"] == "2 of 3"
    assert not rc.peers_table("A", [], lambda x: m.get(x))["available"]


def test_build_never_raises():
    assert not rc.build({})["available"]
    assert not rc.build(None)["available"]


def test_api_and_page_wiring(monkeypatch):
    import os
    os.environ.setdefault("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")
    import app as legacy, thesis, fundamentals_engine as fe, finnhub_ttm
    monkeypatch.setattr(fe, "get_fundamentals", lambda t, force_refresh=False: dict(_great(), ticker=t))
    monkeypatch.setattr(legacy, "_thesis_daily_bars", lambda t: None)
    monkeypatch.setattr(legacy, "_thesis_live_price", lambda t: None)
    monkeypatch.setattr(thesis, "fetch_peers", lambda t: [])
    monkeypatch.setattr(finnhub_ttm, "fetch_finnhub_metrics", lambda t: None)
    legacy._THESIS_PEERS.pop("ZZTEST", None)
    c = legacy.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/report-card/ZZTEST").get_json()
    assert d["available"] and d["grade"]["letter"] == "A"
    assert d["peers"]["available"] is False
    html = open("templates/research_workbench.html").read()
    assert 'id="lab-report-card"' in html and "report_card.js" in html and "report_card.css" in html


def test_card_falls_back_to_the_five_year_scorecard_when_the_long_history_is_missing():
    """KLAC showed 'Not enough SEC filing history' when the SEC was busy and
    the fundamentals came from another provider without the 20-year rows."""
    d = _great()
    hist = [{"period_end": f"{y}-12-31", "revenue_num": 100 * 1.1 ** i, "net_income_num": 30 * 1.1 ** i,
             "fcf_num": 32 * 1.1 ** i, "cfo_num": 36 * 1.1 ** i, "capex_num": 4 * 1.1 ** i,
             "gross_margin_num": 0.7, "roic_num": 0.25} for i, y in enumerate(range(2021, 2026))][::-1]
    d = {"history": hist, "capital": {"debt": 50.0, "cash": 200.0, "diluted_shares": [96, 97, 98, 99, 100]}}
    c = rc.build(d)
    assert c["available"] and c["partial"] and "five years" in c["partial"]
    assert c["grade"]["available"] and c["growth"]["revenue"]["available"]
    assert c["shares"]["verdict"] == "Buying back shares"
    assert rc.build(dict(_great()))["partial"] is None


def test_peers_without_any_numbers_are_dropped():
    m = {"A": {"roicTTM": 30}, "B": {"psTTM": 3}, "C": {"grossMarginTTM": 40}}
    t = rc.peers_table("A", ["B", "C"], lambda x: m.get(x))
    assert [r["ticker"] for r in t["rows"]] == ["A", "C"]


def _gev_like():
    """GE Vernova's shape: loss in FY2022, spin-off in 2024, rising margins,
    net cash with no debt concept in the filings, near-flat share count."""
    yrs = [2022, 2023, 2024, 2025]
    rev = [29.7e9, 33.2e9, 34.9e9, 38.1e9]
    return {"ticker": "GEV",
            "business_history": _bh(yrs, rev, ni=[-2.7e9, 0.4e9, 1.6e9, 4.9e9],
                                    cfo=[0.2e9, 1.2e9, 2.6e9, 5.0e9], capex=[0.9e9, 0.7e9, 0.9e9, 1.3e9],
                                    shares=[274.1e6, 274.1e6, 278.0e6, 276.0e6],
                                    gp=[r * g for r, g in zip(rev, (0.117, 0.15, 0.18, 0.198))]),
            "history": [{"period_end": f"{y}-12-31", "roic_num": r, "gross_margin_num": g}
                        for y, r, g in zip(yrs[1:], (-0.04, 0.05, 0.12), (0.15, 0.18, 0.198))],
            "capital": {"debt": None, "cash": 8.8e9, "equity": 9.0e9}}


def test_gev_shaped_company_is_not_graded_below_average():
    peers = {"available": True, "rows": [{"ticker": "GEV", "debt": 0.25}], "fields": [], "ranks": {}}
    c = rc.build(_gev_like(), peers=peers)
    chk = {x["key"]: x for x in c["checks"]}
    assert chk["margins"]["points"] == 2 and "expanding" in chk["margins"]["text"]
    assert chk["roic"]["points"] == 1 and "rising" in chk["roic"]["text"]
    assert chk["debt"]["available"] and chk["debt"]["value"] == "net cash"
    assert chk["dilution"]["points"] == 2
    assert not chk["consistency"]["available"]           # too little history: left out, not failed
    assert c["grade"]["letter"] in ("A", "B")
    assert c["growth"]["eps"]["label"] == "Improving"   # 3 of 3 up from a loss year
    assert c["shares"]["verdict"] == "Share count flat"  # agrees with the dilution check


def test_debt_stays_blank_without_any_source():
    c = rc.build(_gev_like())
    assert not {x["key"]: x for x in c["checks"]}["debt"]["available"]


def test_falling_margin_still_penalised():
    d = _gev_like()
    for h, g in zip(d["history"], (0.30, 0.26, 0.22)):
        h["gross_margin_num"] = g
    assert {x["key"]: x for x in rc.build(d)["checks"]}["margins"]["points"] == 0


def test_tax_benefit_year_is_flagged_on_eps():
    d = _gev_like()
    for r in d["business_history"]:
        r["income_tax"] = -2.9e9 if r["period_end"].startswith("2025") else 0.3e9
    c = rc.build(d)
    note = c["growth"]["eps"]["note"]
    assert note and "FY2025" in note and "$2.9B" in note and "+" in note
    assert "2025" in rc.tax_benefit_years(rc.yearly_series(d))


def test_debt_uses_companys_own_metric_without_peers():
    c = rc.build(_gev_like(), metric={"totalDebt/totalEquityQuarterly": 0.25})
    chk = {x["key"]: x for x in c["checks"]}["debt"]
    assert chk["available"] and chk["value"] == "net cash"


def test_tax_benefit_caveat_on_price():
    z = {"available": True, "zone": "accumulate", "zone_label": "Accumulate", "price": 100, "accum_top": 110,
         "tax_adjusted": True}
    c = rc.build(dict(_gev_like(), capital={"debt": 0.0, "cash": 1e9, "equity": 9e9}), zone=z)
    assert "tax benefit" in (c["quadrant"]["caveat"] or "")


def test_zero_debt_needs_no_equity():
    d = dict(_gev_like(), capital={"debt": None, "cash": 10.7e9})
    c = rc.build(d, metric={"totalDebt/totalEquityQuarterly": 0.0})
    chk = {x["key"]: x for x in c["checks"]}["debt"]
    assert chk["points"] == 2 and chk["value"] == "net cash"


def test_equity_falls_back_to_book_value_per_share():
    d = dict(_gev_like(), capital={"debt": None, "cash": 8.8e9}, shares_outstanding={"value": 270e6})
    c = rc.build(d, metric={"totalDebt/totalEquityQuarterly": 0.25, "bookValuePerShareQuarterly": 33.0})
    assert {x["key"]: x for x in c["checks"]}["debt"]["available"]


def test_peer_net_margin_distorted_by_one_off_is_marked():
    r = rc.peer_row("LITE", {"netProfitMarginTTM": -176, "operatingMarginTTM": 28, "roicTTM": -116})
    assert r["net_fmt"].endswith("⚠") and "one-time" in r["oneoff"]
    assert "oneoff" not in rc.peer_row("ANET", {"netProfitMarginTTM": 40, "operatingMarginTTM": 45})


def _visa_like():
    """Several share classes: no per-year share counts, no gross profit line."""
    yrs = list(range(2016, 2027))
    rev = [15e9 * 1.11 ** i for i in range(len(yrs))]
    d = {"ticker": "V",
         "business_history": _bh(yrs, rev, ni=[r * .5 for r in rev], cfo=[r * .55 for r in rev], capex=[r * .03 for r in rev]),
         "history": [{"period_end": f"{y}-09-30", "roic_num": 0.35, "operating_margin_num": m}
                     for y, m in zip(yrs[-5:], (0.66, 0.67, 0.67, 0.68, 0.68))],
         "capital": {"debt": 20e9, "cash": 17e9}}
    return d


def test_multi_class_company_shows_totals_and_operating_margin():
    c = rc.build(_visa_like(), metric={"shareOutstanding": 1930})
    assert c["growth"]["eps"]["available"] and c["labels"]["eps"] == "Net income (company total)"
    assert "company total" in c["growth"]["eps"]["note"]
    m = {x["key"]: x for x in c["checks"]}["margins"]
    assert m["available"] and m["label"].startswith("Operating margin") and "cost-of-sales" in m["text"]
    assert c["shares"]["now_fmt"] == "1.93B" and "Finnhub" in c["shares"]["as_of"]
    assert c["grade"]["available"]


def _bank_like(btype="bank"):
    yrs = list(range(2017, 2026))
    rev = [100e9 * 1.06 ** i for i in range(len(yrs))]
    hist = [{"period_end": f"{y}-12-31", "net_income_num": r * .33, "net_margin_num": 0.33,
             "equity_num": 250e9 + 15e9 * i, "assets_num": 3.5e12, "diluted_shares_num": 3.1e9 - 0.08e9 * i}
            for i, (y, r) in enumerate(zip(yrs[-5:], rev[-5:]))]
    return {"ticker": "JPM", "business_type": btype,
            "business_history": _bh(yrs, rev, ni=[r * .33 for r in rev], shares=[3.5e9 - 0.08e9 * i for i in range(len(yrs))]),
            "history": hist, "capital": {"debt": 400e9, "cash": 20e9}}


def test_bank_is_graded_on_bank_yardsticks():
    c = rc.build(_bank_like())
    chk = {x["key"]: x for x in c["checks"]}
    assert chk["roe"]["available"] and chk["capital"]["available"] and chk["book"]["points"] == 2
    assert chk["cash"].get("not_used") and "bank" in chk["cash"]["text"]
    assert c["grade"]["available"] and c["grade"]["of"] == 6     # 7 checks, 1 not used
    assert "bank" in c["business_note"]
    assert not c["growth"]["fcf_ps"]["available"] and "banks" in c["growth"]["fcf_ps"]["reason"]


def test_bank_debt_growth_is_not_a_red_flag():
    d = _bank_like()
    for r in d["business_history"]:
        r["debt"] = 100e9 if r["period_end"] < "2023" else 300e9
    assert not [f for f in rc.build(d)["flags"] if f["key"] == "debt"]


def test_insurer_has_no_capital_check_but_grades():
    c = rc.build(_bank_like("insurer"))
    keys = {x["key"]: x for x in c["checks"]}
    assert keys["debt"].get("not_used") and c["grade"]["available"]


def test_bank_grades_from_market_data_when_yearly_equity_missing():
    d = _bank_like()
    for h in d["history"]:
        for k in ("equity_num", "assets_num", "diluted_shares_num"):
            h.pop(k)
    m = {"roeTTM": 17.0, "roe5Y": 15.5, "roaTTM": 1.4, "bookValueShareGrowth5Y": 7.8}
    c = rc.build(d, metric=m)
    chk = {x["key"]: x for x in c["checks"]}
    assert chk["roe"]["points"] == 2 and "Finnhub" in chk["roe"]["used"]
    assert chk["capital"]["value"] == "8.2%"          # 1.4 / 17
    assert chk["book"]["points"] == 2
    assert c["grade"]["available"]
    assert not rc.build(d)["grade"]["available"]       # no data at all: still no guess


def test_one_unusual_year_does_not_sink_bank_net_margin():
    d = _bank_like()
    for h, m in zip(d["history"], (0.397, 0.293, 0.31, 0.33, 0.313)):   # JPM-like 2021 spike
        h["net_margin_num"] = m
    assert {x["key"]: x for x in rc.build(d)["checks"]}["margins"]["points"] == 1


def _bank_with_lines(provision=(0.06, 0.05, 0.06, 0.055, 0.06), deposits_last=2.5e12):
    d = _bank_like()
    for i, h in enumerate(d["history"]):
        rev = h["net_income_num"] / 0.33
        h.update(revenue_num=rev, noninterest_expense_num=rev * (0.56 - 0.005 * i),
                 credit_provision_num=rev * provision[i], net_interest_income_num=h["assets_num"] * 0.026,
                 deposits_num=2.4e12 if i < 4 else deposits_last, net_charge_offs_num=-8e9)
    return d


def test_bank_gets_efficiency_credit_nim_and_deposit_checks():
    c = rc.build(_bank_with_lines())
    chk = {x["key"]: x for x in c["checks"]}
    for k in ("efficiency", "credit", "nim", "deposits"):
        assert chk[k]["available"] and chk[k]["points"] == 2, k
    assert "charge-offs" in chk["credit"]["text"]
    assert c["grade"]["of"] == 10


def test_jumping_credit_costs_and_deposit_flight_are_caught():
    c = rc.build(_bank_with_lines(provision=(0.06, 0.05, 0.06, 0.055, 0.12), deposits_last=2.0e12))
    chk = {x["key"]: x for x in c["checks"]}
    assert chk["credit"]["points"] == 0 and chk["deposits"]["points"] == 0


def test_net_cash_debt_flag_is_softened():
    d = {"business_history": _bh([2022, 2023, 2024, 2025], [280e9, 307e9, 350e9, 403e9], ni=[60e9, 74e9, 100e9, 132e9],
                                  debt=[15e9, 14e9, 20e9, 49e9]),
         "history": [], "capital": {"debt": 49.1e9, "cash": 126.8e9}}
    f = [x for x in rc.build(d)["flags"] if x["key"] == "debt"][0]
    assert f["severity"] == "watch" and "net cash" in f["text"]


def _zone(price, model, history=None, **kw):
    z = {"available": True, "zone": "load" if price < model * 0.75 else "accumulate" if price < model else "fair",
         "zone_label": "x", "price": price, "accum_top": (model + history) / 2 if history else model,
         "model_base": model, "history_base": history,
         "methods_used": ["model", "history"] if history else ["model"]}
    z.update(kw)
    return z


def test_agreeing_methods_on_the_same_input_are_one_kind_of_evidence():
    """Audit, Dec 8 2026: the model and the company's own P/E history both value
    today's earnings, so their agreement is one kind of evidence, not two."""
    c = rc.price_confidence(_zone(100, 120, 125), {}, {"available": True, "used": 6})
    assert c["level"] == "medium" and len(c["methods"]) == 2 and c["independent"] == 1
    assert "one kind of evidence" in c["reasons"][0]


def test_independent_agreeing_methods_give_high_confidence():
    methods = [{"key": "history", "label": "Own history", "fair": 125, "usable": True},
               {"key": "forward", "label": "Forward earnings", "fair": 118, "usable": True},
               {"key": "peers", "label": "Vs. peers", "fair": 121, "usable": True},
               {"key": "model", "label": "Cash-flow value", "fair": 15, "usable": False}]
    c = rc.price_confidence(_zone(100, 120, 125), {}, {"available": True, "used": 6}, methods)
    assert c["level"] == "high" and c["independent"] == 2 and len(c["methods"]) == 3


def test_tsla_counts_every_method_the_page_shows():
    """Audit, Dec 8 2026: TSLA said "only one valuation method could be used"
    while the same page listed own history, forward earnings and peers."""
    methods = [{"key": "model", "label": "Cash-flow value", "fair": 22.86, "usable": False},
               {"key": "history", "label": "Own history", "fair": 104.54, "usable": True},
               {"key": "forward", "label": "Forward earnings", "fair": 36.52, "usable": True},
               {"key": "peers", "label": "Vs. peers", "fair": 13.12, "usable": True}]
    trough = {"latest": 2.9e9, "usual": 7.1e9, "ratio": 0.41, "label": "earnings", "text": "…"}
    z = _zone(356.45, 104.54, None, methods_used=["history"], earnings_trough=trough)
    c = rc.price_confidence(z, {}, {"available": True, "used": 6}, methods)
    assert not any("only one" in r for r in c["reasons"]) and len(c["methods"]) == 3
    assert c["independent"] == 2 and c["level"] == "low"
    assert any("41% of their usual level" in r for r in c["reasons"])


def test_disagreeing_methods_are_low_confidence_and_never_a_good_price():
    q = rc.quadrant({"available": True, "tier": "great"}, _zone(100, 130, 80), {})
    assert q["confidence"]["level"] == "low" and "disagree" in q["confidence"]["reasons"][0]
    q2 = rc.quadrant({"available": True, "tier": "great"}, _zone(100, 260, 240), {})
    assert q2["confidence"]["level"] == "low" and q2["price"] == "unclear" and "unclear" in q2["title"]


def test_cautions_lower_confidence():
    z = _zone(100, 120, 125, tax_adjusted=True, cyclical=True)
    assert rc.price_confidence(z, {}, {"available": True, "used": 6})["level"] == "low"
    assert rc.price_confidence(_zone(100, 120), {}, {"available": True, "used": 6})["level"] == "medium"


def test_audit_row_lists_every_reason_to_doubt():
    card = rc.build(_gev_like(), zone=_zone(100, 120, 70))
    row = rc.audit_row("GEV", card)
    assert row["level"] == "low" and any("disagree" in d for d in row["doubts"])
    assert any("grade missing" in d for d in row["doubts"])
    assert "<table>" in rc.audit_html([row])


def test_audit_endpoint(monkeypatch):
    import os
    os.environ.setdefault("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")
    import app as legacy
    monkeypatch.setattr(legacy, "_report_card_full", lambda t, with_peers=True: rc.build(_great(), zone=_zone(100, 120, 125)))
    c = legacy.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/report-card-audit?tickers=AAPL,KLAC").get_json()
    assert [r["ticker"] for r in d["rows"]] == ["AAPL", "KLAC"] and d["rows"][0]["grade"] == "A"
    assert c.get("/api/report-card-audit").status_code == 400


def test_roic_is_rebuilt_when_the_engine_series_is_missing():
    d = _great()
    for i, h in enumerate(d["history"]):
        h.pop("roic_num")
        h.update(operating_margin_num=0.40, revenue_num=50e9 + 5e9 * i, net_income_num=17e9 + 2e9 * i,
                 equity_num=70e9)
    chk = {x["key"]: x for x in rc.build(d)["checks"]}["roic"]
    assert chk["available"] and "rebuilt" in chk["used"]


def test_one_percent_discount_is_fair_not_good_and_not_a_disagreement():
    q = rc.quadrant({"available": True, "tier": "great"}, _zone(345.1, 283.86, 349.59), {})
    assert q["price"] == "fair" and "disagree" not in " ".join(q["confidence"]["reasons"])


def _tsla_like(now=3.95e9, as_of="2026-10-15", annual=3.53e9):
    yrs = list(range(2016, 2026))
    rev = [7e9 * 1.3 ** i for i in range(len(yrs))]
    d = {"business_history": _bh(yrs, rev, ni=[r * .05 for r in rev], cfo=[r * .1 for r in rev], capex=[r * .05 for r in rev],
                                 shares=[3.0e9 + 0.06e9 * i for i in range(9)] + [3.53e9]),
         "history": [], "capital": {"debt": 6.6e9, "cash": 44.1e9},
         "shares_outstanding": {"value": now, "as_of": as_of,
                                "annual": {"value": annual, "as_of": "2026-01-20", "form": "10-K"} if annual else None}}
    return d


def test_new_shares_after_the_annual_report_are_flagged():
    c = rc.build(_tsla_like())
    assert any(f["key"] == "new_shares" and "+11.9%" in f["text"] for f in c["flags"])
    assert c["shares"]["verdict"].startswith("New shares since FY2025") and c["shares"]["tone"] == "bad"
    dil = {x["key"]: x for x in c["checks"]}["dilution"]
    assert dil["points"] == 0 and "since the annual report" in dil["text"]


def test_normal_cover_count_is_not_flagged():
    c = rc.build(_tsla_like(now=3.50e9))
    assert not any(f["key"] == "new_shares" for f in c["flags"])
    # a cover date before the fiscal year end, or market-data shares, are ignored
    assert rc.new_shares_since_annual(_tsla_like(as_of="2025-06-30"), rc.yearly_series(_tsla_like())) is None
    assert rc.new_shares_since_annual(_tsla_like(as_of="latest (Finnhub)"), rc.yearly_series(_tsla_like())) is None


def test_dilution_compares_cover_page_with_cover_page_not_with_diluted_average():
    """Audit, Dec 8 2026: TSLA showed "+12% new shares" from 3.95B on the October
    cover vs 3.53B weighted-average *diluted* for FY2025 — different measures.
    Without the annual report's own cover count there is no flag at all."""
    ys = rc.yearly_series(_tsla_like())
    assert rc.new_shares_since_annual(_tsla_like(annual=None), ys) is None
    # The annual report's cover already showed 3.90B: +1.3% since, under the flag line.
    assert rc.new_shares_since_annual(_tsla_like(annual=3.90e9), ys) is None
    j = rc.new_shares_since_annual(_tsla_like(annual=3.53e9), ys)
    assert j and round(j["change"], 3) == 0.119 and "annual report's cover (2026-01-20)" in j["text"]


def test_roic_rebuilt_from_net_income_when_no_operating_line():
    d = _great()
    for i, h in enumerate(d["history"]):
        h.pop("roic_num")
        h.update(operating_margin_num=None, revenue_num=50e9, net_income_num=20e9 - 2e9 * i,
                 equity_num=80e9)
    chk = {x["key"]: x for x in rc.build(d)["checks"]}["roic"]
    assert chk["available"] and "net income" in chk["used"]


def test_market_cap_is_price_times_cover_shares():
    s = rc._with_market_cap({"available": True, "now": 1.26e9, "now_fmt": "1.26B"}, {"currency": "USD"}, {"price": 196.58})
    assert round(s["market_cap"] / 1e9, 1) == 247.7 and s["market_cap_fmt"].startswith("$247")
    assert s["market_cap_band"] == "Mega cap" and "$196.58 × 1.26B" in s["market_cap_note"]
    assert "market_cap" not in rc._with_market_cap({"available": True, "now": 1e9}, {"currency": "KRW"}, {"price": 50})
    assert "market_cap" not in rc._with_market_cap({"available": True}, {}, {"price": 50})
