"""Radar data quality: the causes behind the inflated relative volume, the huge
spreads, the missing float and the unlabeled 40-hour-old board.

All quotes, bars and facts below are made-up fixtures."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import radar_data as rd

ET = ZoneInfo("America/New_York")


def et(*a):
    return datetime(*a, tzinfo=ET)


def test_weekend_board_is_not_paced_as_if_the_session_just_opened():
    # Saturday 9:45 ET: the old pace divided Friday's whole volume by 5% (20x).
    sat = et(2026, 12, 12, 9, 45)
    assert rd.curve_fraction(sat) == 1.0
    rv, basis = rd.relative_volume(2_000_000, 1_000_000, sat)
    assert rv == 2.0 and basis.startswith("last complete session")
    # Sunday afternoon, a holiday, and after 8 PM on a trading day: the same.
    assert rd.curve_fraction(et(2026, 12, 13, 13, 47)) == 1.0
    assert rd.curve_fraction(et(2026, 12, 25, 11, 0)) == 1.0
    assert rd.curve_fraction(et(2026, 12, 14, 21, 0)) == 1.0


def test_intraday_curve_front_loads_the_open():
    mon = et(2026, 12, 14, 10, 0)                       # 30 minutes in
    assert rd.curve_fraction(mon) == pytest.approx(0.13)
    assert rd.curve_fraction(et(2026, 12, 14, 9, 31)) == rd.CURVE_FLOOR
    assert rd.curve_fraction(et(2026, 12, 14, 12, 45)) == pytest.approx(0.13 + .085 + .07 + .06 + .055 + .05 + .05 * .5)
    assert rd.curve_fraction(et(2026, 12, 14, 15, 59, 59)) == pytest.approx(1.0, abs=0.01)
    assert rd.curve_fraction(et(2026, 12, 14, 8, 0)) is None          # premarket: no regular pace
    rv, basis = rd.relative_volume(300_000, 1_000_000, et(2026, 12, 14, 8, 0))
    assert rv == 0.3 and "premarket" in basis


def _bars(days, per_bar):
    """5-minute bars 4:00-20:00 ET for each date, `per_bar(minute)` shares each."""
    ts, vol = [], []
    for d in days:
        for m in range(4 * 60, 20 * 60, 5):
            ts.append(int(et(d.year, d.month, d.day, m // 60, m % 60).timestamp()))
            vol.append(per_bar(m))
    return {"timestamps": ts, "volumes": vol}


def test_same_time_of_day_profile_includes_premarket_and_skips_today():
    days = [et(2026, 12, d).date() for d in (1, 2, 3, 4, 7, 8, 9, 10, 11)]
    bars = _bars(days + [et(2026, 12, 14).date()], lambda m: 1000 if m < 570 else 3000)
    prof = rd.build_profile(bars, et(2026, 12, 14).date())
    assert prof["sessions"] == 9 and prof["through"] == "2026-12-11"
    # By 8:00 ET a typical day has done 48 premarket bars x 1,000 shares.
    assert rd.typical_by(prof, et(2026, 12, 14, 8, 0)) == pytest.approx(48 * 1000)
    rv, basis = rd.relative_volume(480_000, 9e9, et(2026, 12, 14, 8, 0), prof)
    assert rv == 10.0 and basis == "vs. the same time of day, last 9 sessions"
    assert rd.build_profile(_bars(days[:2], lambda m: 10), et(2026, 12, 14).date()) is None


def test_spread_states_by_session_and_quote_age():
    now = et(2026, 12, 14, 11, 0).timestamp()
    assert rd.spread(4.99, 5.01, session="regular", quote_epoch=now - 2, now=now) == {"pct": 0.4, "state": "ok"}
    assert rd.spread(4.80, 5.00, session="regular", quote_epoch=now, now=now)["state"] == "wide"
    assert rd.spread(2.00, 5.00, session="regular", quote_epoch=now, now=now)["state"] == "unreliable"
    assert rd.spread(4.90, 5.10, session="pre_market", quote_epoch=now, now=now)["state"] == "extended"
    assert rd.spread(1.00, 9.00, session="closed", quote_epoch=now - 40 * 3600, now=now)["state"] == "closed"
    assert rd.spread(4.99, 5.01, session="regular", quote_epoch=now - 600, now=now)["state"] == "stale"
    assert rd.spread(0, 5.01, session="regular", quote_epoch=now, now=now) == {"pct": None, "state": "none"}


def test_float_pillar_never_passes_unknown():
    assert rd.float_pillar({"float": 8e6}, 20)["state"] == "pass"
    assert rd.float_pillar({"float": 30e6, "outstanding": 40e6}, 20)["state"] == "fail"
    assert rd.float_pillar({"float": None, "outstanding": 15e6}, 20) == {"state": "pass", "shares": 15e6, "basis": "outstanding"}
    assert rd.float_pillar({"float": None, "outstanding": 90e6}, 20)["state"] == "nodata"
    assert rd.float_pillar(None, 20) == {"state": "nodata", "shares": None, "basis": "unknown"}


def test_float_lookup_rejects_a_float_above_shares_outstanding():
    rd._float_cache.clear()
    out = rd.float_for("ZZZ", yahoo=lambda s: 50e6, sec=lambda s: (12e6, "2026-11-01", "https://sec.example/x"))
    assert out["float"] is None and out["outstanding"] == 12e6 and out["outstanding_source"].startswith("SEC")
    rd._float_cache.clear()
    out = rd.float_for("ZZZ", yahoo=lambda s: 7e6, sec=lambda s: (None, None, None))
    assert out["float"] == 7e6 and out["source"] == "Yahoo Finance float"
    rd._float_cache.clear()


def test_sec_cover_page_sums_share_classes_of_the_newest_filing():
    facts = [{"val": 9e6, "end": "2026-05-01", "filed": "2026-05-10", "accn": "a1"},
             {"val": 10e6, "end": "2026-11-01", "filed": "2026-11-12", "accn": "a2"},
             {"val": 2e6, "end": "2026-11-01", "filed": "2026-11-12", "accn": "a2"}]
    assert rd.outstanding_from_facts(facts) == (12e6, "2026-11-01")
    assert rd.outstanding_from_facts([]) == (None, None)


def test_source_states_and_board_state():
    now = 1_000_000.0
    h = rd.Health(clock=lambda: now)
    h.ok("quotes")
    h.fail("halts", "HTTPError: 503")
    states = {s["key"]: s for s in rd.source_states(h.dump(), session="regular", now=now + 5)}
    assert states["quotes"]["state"] == "live"
    assert states["halts"]["state"] == "failed" and "503" in states["halts"]["error"]
    assert states["news_stream"]["state"] == "missing"
    assert rd.source_states(h.dump(), session="regular", now=now + 1000)[0]["state"] == "stale"
    assert rd.source_states(h.dump(), session="closed", now=now + 5)[0]["state"] == "closed"
    off = {s["key"]: s["state"] for s in rd.source_states({}, session="regular", configured={"news_stream": False})}
    assert off["news_stream"] == "off"
    fri = et(2026, 12, 11, 20, 0).timestamp()
    b = rd.board_state({"full_at": fri, "hot_at": fri}, session="closed", now=fri + 40 * 3600)
    assert b["state"] == "closed" and b["text"] == "Market closed · last quotes Fri Dec 11, 8:00 PM ET"
    assert rd.board_state({"full_at": now, "hot_at": now}, session="regular", now=now + 900)["state"] == "stale"
    assert rd.board_state({}, session="regular")["state"] == "missing"
