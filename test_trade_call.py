"""One call for the stock page, with the market gate and the entry zone."""
import trade_call as tc

BASE = dict(current_price=401.0, entry_zone_low=399.32, entry_zone_high=404.10, stop_level=370.91,
            target_1=432.0, target_2=455.0, risk_reward=2.5, swing_score=9, catalyst_score=8,
            rel_volume=2.1, swing_status="READY — confirmed", trade_bias="Long")


def call(market="RISK_ON", **over):
    return tc.build(dict(BASE, **over), {"regime": market}, [], {"account_size": 10000, "risk_pct": 1})


def test_enter_needs_score_confirmation_and_the_zone():
    c = call()
    assert c["decision"] == "ENTER" and c["scores"]["total"] == 26 and c["confidence"] == "HIGH"


def test_below_the_zone_is_wait_with_the_level_to_reclaim():
    c = call(current_price=398.92)
    assert c["decision"] == "WAIT" and "Reclaim $399.32" in c["why"]


def test_caution_market_needs_22_and_risk_off_needs_27():
    assert call("NEUTRAL", catalyst_score=5, rel_volume=1.0)["decision"] == "WAIT"   # 19
    assert call("NEUTRAL")["decision"] == "ENTER"                                   # 26
    off = call("RISK_OFF")
    assert off["decision"] == "WAIT" and "27+" in off["why"]
    assert call("NO_TRADE")["decision"] == "WAIT"


def test_through_the_stop_is_avoid():
    c = call(current_price=360.0)
    assert c["decision"] == "AVOID" and "stop" in c["why"]


def test_size_comes_from_risk_settings():
    s = call()["size"]
    assert s["per_share"] == round(404.10 - 370.91, 2)
    assert s["shares"] == int(100 // (404.10 - 370.91))


def test_track_orders_stop_entry_targets():
    t = call()["track"]
    assert t["stop"] < t["lo"] <= t["hi"] < t["t1"] < t["t2"]
    assert 0 <= t["price"] <= 100


def test_missing_market_still_decides_and_never_raises():
    c = tc.build({}, None, None, None)
    assert c["decision"] in ("WAIT", "AVOID") and c["env"]["label"] == "MARKET ?"
