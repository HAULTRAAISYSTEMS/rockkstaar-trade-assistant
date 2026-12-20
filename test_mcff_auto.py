"""Rules for automatic M.C.F.F. AI research: when it is due and what it may spend."""
from datetime import date, datetime

import mcff_auto as A


def test_due_first_run_new_filing_and_90_days_but_not_otherwise():
    today = date(2026, 12, 20)
    assert A.due(None, "2026-10-29", today) == (True, "first run")
    rec = {"at": "2026-12-01", "filing": "2026-10-29"}
    assert A.due(rec, "2026-10-29", today) == (False, "current")
    assert A.due(rec, "2026-12-15", today) == (True, "new filing")
    assert A.due({"at": "2026-09-01", "filing": "2026-08-06"}, "2026-08-06", today) == (True, "90 days old")
    assert A.due({"failed": "2026-12-20"}, "2026-10-29", today) == (False, "retry tomorrow")
    assert A.due({"failed": "2026-12-19"}, "2026-10-29", today)[0] is True


def test_only_periodic_reports_count_as_a_new_filing():
    ctx = {"documents": [{"form": "8-K", "filed": "2026-12-18"}, {"form": "10-Q", "filed": "2026-10-29"},
                         {"form": "10-K", "filed": "2026-08-06"}, {"form": "DEF 14A", "filed": "2026-09-22"}]}
    assert A.latest_periodic_filing(ctx) == "2026-10-29"
    assert A.latest_periodic_filing({}) is None


def test_monthly_ledger_resets_each_month_and_cap_is_hard():
    dec, jan = datetime(2026, 12, 20), datetime(2027, 1, 2)
    raw = A.add_spend(A.add_spend(None, dec, 0.04), dec, 0.05)
    assert A.spent_this_month(raw, dec) == 0.09 and A.spent_this_month(raw, jan) == 0.0
    assert A.room(9.94, 10.0, 0.05) and not A.room(9.96, 10.0, 0.05)
    assert A.monthly_cap(None) == 10.0 and A.monthly_cap("3") == 3.0 and A.monthly_cap("5000") == 10.0


def test_on_by_default_and_only_zero_turns_it_off():
    assert A.enabled(None) and A.enabled("1") and not A.enabled("0")


def test_picks_holdings_first_without_duplicates_or_junk():
    assert A.pick(["klac", "NVDA"], ["NVDA", "AAPL", "", "TOOLONGSYM", "BRK.B"]) == ["KLAC", "NVDA", "AAPL", "BRK.B"]
