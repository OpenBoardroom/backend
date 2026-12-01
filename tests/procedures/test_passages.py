"""Tests for selecting a proxy's voting-procedure passages (BR-45)."""

from pathlib import Path

from openboardroom.procedures.passages import select_passages

PROXY = (Path(__file__).parents[1] / "fixtures" / "filings" / "googl-2026-def14a.txt").read_text(
    encoding="utf-8"
)


def test_passages_find_the_voting_sections() -> None:
    passages = select_passages(PROXY)

    assert "the abstention has the same effect as a vote “AGAINST.”" in passages
    assert "Broker non-votes (described in Question 18) will not affect the outcome" in passages
    assert "no later than Friday, December 25, 2026" in passages
    assert len(passages.split()) <= 8000


def test_passages_merge_overlaps_and_cap() -> None:
    text = "\n".join(
        f"Line {i}: broker non-votes and abstentions count as described." for i in range(5000)
    )

    passages = select_passages(text, max_words=500)

    assert len(passages.split()) <= 500
    lines = [line for line in passages.splitlines() if line.startswith("Line ")]
    assert len(lines) == len(set(lines))


def test_no_voting_text_gives_nothing() -> None:
    assert select_passages("A letter to shareholders about our year.") == ""


def test_non_breaking_hyphens_match() -> None:
    text = "Intro.\nTREATMENT OF ABSTENTIONS & BROKER NON‑VOTES\nUnrelated.\n"
    assert "BROKER NON‑VOTES" in select_passages(
        "A.\nB.\nC.\n" + text.replace("ABSTENTIONS & ", "")
    )
