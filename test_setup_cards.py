"""Setup cards: plan, 30-point score, decision and freshness."""
from datetime import datetime, timezone
from pathlib import Path

import setup_cards as sc

ROOT = Path(__file__).parent
NOW = datetime(2026, 11, 28, 18, 0, tzinfo=timezone.utc)


def _d(**kw):
    base = {"entry_zone_low": 100, "entry_zone_high": 104, "stop_level": 96, "target_1": 112, "target_2": 120,
            "risk_reward": 2.44, "catalyst_score": 8, "swing_score": 9, "rel_volume": 2.1,
            "swing_status": "READY — LEVEL HOLDS", "swing_data_fetched_at": "2026-11-28T16:00:00"}
    base.update(kw)
    return base


def test_volume_rubric():
    assert [sc.volume_score(x) for x in (3.5, 2.0, 1.6, 1.25, 1.0, 0.9, 0.6, 0.2, None)] == [10, 9, 7, 6, 5, 4, 2, 1, None]


def test_full_card_enter_when_high_and_confirmed():
    c = sc.build_card(_d(), NOW)
    assert c["has_plan"] and c["dir"] == 1 and c["rr"] == 2.4
    assert (c["cat"], c["setup"], c["vol"], c["total"]) == (8, 9, 9, 26)
    assert c["decision"] == "ENTER" and c["age"] == "scanned 2h ago" and not c["stale"]


def test_no_confirmation_means_wait_and_weak_means_avoid():
    assert sc.build_card(_d(swing_status="PRE-CONFIRMATION"), NOW)["decision"] == "WAIT"
    assert sc.build_card(_d(catalyst_score=2, swing_score=4, rel_volume=0.6), NOW)["decision"] == "AVOID"
    assert sc.build_card(_d(swing_status="WAIT"), NOW)["decision"] == "AVOID"


def test_short_plan_direction_and_missing_fields():
    c = sc.build_card(_d(entry_zone_low=104, entry_zone_high=100, stop_level=108, target_1=94, target_2=90), NOW)
    assert c["dir"] == -1 and (c["lo"], c["hi"]) == (100, 104)
    bare = sc.build_card({}, NOW)
    assert bare["has_plan"] is False and bare["total"] is None and bare["decision"] == "WAIT" and bare["age"] is None


def test_stale_after_a_day():
    c = sc.build_card(_d(swing_data_fetched_at="2026-11-25T10:00:00"), NOW)
    assert c["stale"] and c["age"] == "scanned 3d ago"


def test_page_wiring():
    tpl = (ROOT / "templates/liquidity.html").read_text(encoding="utf-8")
    assert "data-sx " in tpl and "js/setup_cards.js" in tpl and 'id="sx-gate"' in tpl
    js = (ROOT / "static/js/setup_cards.js").read_text(encoding="utf-8")
    assert "var BAR = { 'CAUTION': 22, 'RISK-OFF': 27 };" in js and "'GATED'" in js
    cc = (ROOT / "static/js/command_center_picture.js").read_text(encoding="utf-8")
    assert "new CustomEvent('cmd27:gameplan'" in cc
