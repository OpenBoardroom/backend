"""Apple's 2026 8-K results for the reconciliation tests: the text, a correct read, a meeting."""

from datetime import date
from pathlib import Path
from typing import Any

import psycopg
from review_seed import seed_filing

TEXT = (Path(__file__).parent / "fixtures" / "filings" / "aapl-2026-8k.txt").read_text(
    encoding="utf-8"
)
ACCESSION = "0001140361-26-006577"


NOMINEES = [
    ("Wanda Austin", 9_077_916_399, 40_654_561, 17_836_844),
    ("Tim Cook", 9_022_191_821, 101_386_531, 12_829_452),
    ("Alex Gorsky", 9_001_470_972, 117_520_533, 17_416_299),
    ("Andrea Jung", 8_607_730_931, 512_347_459, 16_329_414),
    ("Art Levinson", 8_297_337_255, 822_322_806, 16_747_743),
    ("Monica Lozano", 9_077_081_775, 41_951_291, 17_374_738),
    ("Ron Sugar", 8_717_147_160, 401_351_569, 17_909_075),
    ("Sue Wagner", 8_596_360_759, 522_576_019, 17_471_026),
]
BROKER = 2_889_260_668


def _counts(**values: int | None) -> dict[str, int | None]:
    keys = ("for", "against", "abstain", "withheld", "broker_non_votes", "one_year",
            "two_years", "three_years")  # fmt: skip
    return {key: values.get(key) for key in keys}


def apple() -> dict[str, Any]:
    """A correct read of Apple's 2026 8-K, written by hand from the filing."""
    return {
        "meeting_date": "2026-02-24",
        "date_quote": "The 2026 Annual Meeting of Shareholders (the “Annual Meeting”) of Apple "
        "Inc. (“Apple”) was held on February 24, 2026.",
        "items": [
            {
                "number": 1, "part": "", "stated_outcome": None, "outcome_quote": "",
                "counts": _counts(),
                "nominees": [
                    {
                        "name": name, "stated_outcome": "elected",
                        "outcome_quote": "The individuals listed below were elected at the "
                        "Annual Meeting to serve as directors of Apple",
                        "counts": _counts(**{"for": f, "against": a, "abstain": ab,
                                             "broker_non_votes": BROKER}),
                    }
                    for name, f, a, ab in NOMINEES
                ],
            },
            {
                "number": 2, "part": "", "stated_outcome": "passed",
                "outcome_quote": "A management proposal to ratify the appointment of Ernst & "
                "Young LLP as Apple’s independent registered public accounting firm for fiscal "
                "year 2026 was approved.",
                "counts": _counts(**{"for": 11_794_611_709, "against": 202_435_745,
                                     "abstain": 28_621_018}),
                "nominees": [],
            },
            {
                "number": 3, "part": "", "stated_outcome": "passed",
                "outcome_quote": "An advisory resolution to approve executive compensation was "
                "approved.",
                "counts": _counts(**{"for": 8_304_055_118, "against": 781_645_634,
                                     "abstain": 50_707_052, "broker_non_votes": BROKER}),
                "nominees": [],
            },
            {
                "number": 4, "part": "", "stated_outcome": "passed",
                "outcome_quote": "A management proposal to approve the Apple Inc. Non-Employee "
                "Director Stock Plan, as Amended and Restated was approved.",
                "counts": _counts(**{"for": 8_927_137_986, "against": 178_910_631,
                                     "abstain": 30_359_187, "broker_non_votes": BROKER}),
                "nominees": [],
            },
            {
                "number": 5, "part": "", "stated_outcome": "failed",
                "outcome_quote": "A shareholder proposal entitled “China Entanglement Audit” was "
                "not approved.",
                "counts": _counts(**{"for": 129_158_181, "against": 8_939_194_258,
                                     "abstain": 68_055_365, "broker_non_votes": BROKER}),
                "nominees": [],
            },
        ],
    }  # fmt: skip


def seed_apple(conn: psycopg.Connection) -> int:
    """Seed Apple's 2026 meeting as extraction stores it (published); return the filing id."""
    items: list[dict[str, Any]] = [
        {"number": 1, "part": "", "title": "Election of Directors", "type": "management",
         "category": "director_election", "effect": "binding",
         "board_recommendation": "for_each_nominee", "nominees": [n[0] for n in NOMINEES],
         "summary": "Elect eight directors.", "discussion": None, "source_quote": "q"},
        *[
            {"number": n, "part": "", "title": title, "type": kind, "category": category,
             "effect": effect, "board_recommendation": rec, "summary": "S.", "discussion": None,
             "source_quote": "q"}
            for n, title, kind, category, effect, rec in (
                (2, "Ratification of Auditor", "management", "auditor_ratification",
                 "advisory", "for"),
                (3, "Say on Pay", "management", "say_on_pay", "advisory", "for"),
                (4, "Director Stock Plan", "management", "equity_plan", "binding", "for"),
                (5, "China Entanglement Audit", "shareholder", "shareholder_proposal", "precatory",
                 "against"),
            )
        ],
    ]  # fmt: skip
    seeded = seed_filing(conn, "0001308179-26-000008", stage="published",
                         meeting_date=date(2026, 2, 24), item_list=items)  # fmt: skip
    conn.execute(
        "update ballot_items set vote_base = 'votes_cast', vote_threshold_pct = 50, "
        "abstentions_count_against = false, published_at = now()"
    )
    return seeded.filing_id
