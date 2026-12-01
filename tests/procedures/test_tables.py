"""Tests for rebuilding a proxy's vote-counting tables with merged cells repeated (BR-45)."""

from pathlib import Path

from openboardroom.procedures.tables import vote_tables

FILINGS = Path(__file__).parents[1] / "fixtures" / "filings"


def _rows(name: str) -> list[str]:
    return vote_tables((FILINGS / name).read_bytes()).splitlines()


def test_merged_cells_repeat_on_every_row_they_cover() -> None:
    # Intel 2026: items 3-8 share item 2's cells through rowspan.
    rows = _rows("intc-2026-vote-table.htm")
    say_on_pay = next(r for r in rows if r.startswith("3. Advisory vote on executive compensation"))
    assert say_on_pay.endswith(
        "| Majority of shares present or represented.*** | Counted as vote. Same effect as votes "
        "against. | No effect."
    )
    election = next(r for r in rows if r.startswith("1. Election of directors"))
    assert election.endswith("| Majority of votes cast.** | No effect. | No effect.")


def test_a_single_treatment_cell_covers_every_item() -> None:
    # GE 2026: one treatment cell for all items, written with U+2011 hyphens.
    rows = _rows("ge-2026-vote-table.htm")
    assert any("BROKER NON‑VOTES" in r for r in rows)
    say_on_pay = next(r for r in rows if r.startswith("Say‑on‑Pay"))
    assert say_on_pay.endswith("| Not counted as votes cast and therefore no effect, if any")


def test_other_tables_are_left_out() -> None:
    html = b"<table><tr><td>Revenue</td><td>100</td></tr></table>"
    assert vote_tables(html) == ""
