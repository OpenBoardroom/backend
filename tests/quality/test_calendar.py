"""Tests for the business-day calendar used by results_timely (BR-35)."""

from datetime import date

from openboardroom.quality.calendar import FEDERAL_HOLIDAYS, business_days_after


def test_business_days() -> None:
    assert business_days_after(date(2026, 2, 26), date(2026, 3, 4)) == 4
    assert business_days_after(date(2026, 2, 26), date(2026, 3, 5)) == 5
    assert business_days_after(date(2026, 2, 24), date(2026, 2, 24)) == 0
    # Memorial Day 2026 is Monday 2026-05-25.
    assert business_days_after(date(2026, 5, 22), date(2026, 5, 29)) == 4


def test_holidays_are_the_observed_dates() -> None:
    assert date(2026, 12, 25) in FEDERAL_HOLIDAYS
    assert date(2026, 7, 3) in FEDERAL_HOLIDAYS  # July 4 2026 is a Saturday
    assert date(2027, 12, 31) in FEDERAL_HOLIDAYS  # for Saturday 2028-01-01
    assert all(d.weekday() < 5 for d in FEDERAL_HOLIDAYS)
    assert {d.year for d in FEDERAL_HOLIDAYS} == {2025, 2026, 2027}
