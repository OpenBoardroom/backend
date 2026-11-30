"""Business days for Form 8-K deadlines: weekdays that aren't US federal holidays (BR-35).

The holidays are a fixed table of observed dates, from OPM's federal holiday
lists (opm.gov, "Federal Holidays"), not a network lookup. Extend it a year
at a time; a test checks which years it covers.
"""

from datetime import date, timedelta

FEDERAL_HOLIDAYS: frozenset[date] = frozenset(
    date.fromisoformat(day)
    for day in (
        # 2025
        "2025-01-01", "2025-01-20", "2025-02-17", "2025-05-26", "2025-06-19", "2025-07-04",
        "2025-09-01", "2025-10-13", "2025-11-11", "2025-11-27", "2025-12-25",
        # 2026 (July 4 is a Saturday, observed Friday July 3)
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-05-25", "2026-06-19", "2026-07-03",
        "2026-09-07", "2026-10-12", "2026-11-11", "2026-11-26", "2026-12-25",
        # 2027 (June 19, July 4, December 25, and 2028-01-01 fall on weekends)
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-05-31", "2027-06-18", "2027-07-05",
        "2027-09-06", "2027-10-11", "2027-11-11", "2027-11-25", "2027-12-24", "2027-12-31",
    )
)  # fmt: skip


def business_days_after(start: date, end: date) -> int:
    """Business days in (``start``, ``end``]: the count a "within four business days" rule uses.

    Args:
        start: The event, such as the meeting date (not counted).
        end: The filing date (counted).

    Returns:
        The number of weekdays after ``start`` through ``end`` that aren't
        federal holidays; 0 when ``end`` is on or before ``start``.
    """
    days = 0
    day = start + timedelta(days=1)
    while day <= end:
        if day.weekday() < 5 and day not in FEDERAL_HOLIDAYS:
            days += 1
        day += timedelta(days=1)
    return days
