"""Tests for parsing and matching nominee names as 8-Ks and proxies print them."""

import pytest

from openboardroom.reconcile.names import compatible, parse


@pytest.mark.parametrize(
    ("read", "stored"),
    [
        ("Ann Lee", "Ann B. Lee"),
        ("Dr. Wanda M. Austin", "Wanda M. Austin"),
        ("Mr. Robert A. Bradway", "Robert A. Bradway"),
        ("Victoria E. Ossadnik", "Dr. Victoria E. Ossadnik"),
        ("Gay Huey Evans", "Gay Huey Evans CBE"),
        ("Henry Samueli, Ph.D.", "Henry Samueli"),
        ("Deepak L. Bhatt, M.D., M.P.H., M.B.A.", "Deepak L. Bhatt"),
        ("Allen, B. Marc", "B. Marc Allen"),
        ("M.C. Brown", "Marianne C. Brown"),
        ("M. C. Beckerle", "Mary C. Beckerle"),
        ("Maggie Wilderotter", "Mary Agnes (Maggie) Wilderotter"),
        ("Geoffrey S. Martha", "Geoff Martha"),
        ("Brant Bonin Bough", "Bonin Bough"),
        ("Debra Reed-Klages", "Debra L. Reed-Klages"),
        ("Michael G. O’Grady", "Michael G. O'Grady"),
        ("John Smith Jr.", "John Smith"),
        ("Albert Bourla", "Albert Bourla, DVM, Ph.D."),
        ("Jane Doe, Ed.D.", "Jane Doe, PharmD"),
    ],
)
def test_compatible_names(read: str, stored: str) -> None:
    assert compatible(parse(read), parse(stored))


@pytest.mark.parametrize(
    ("read", "stored"),
    [
        ("Bob Chen", "Bo Chen"),
        ("Ann Lee", "Ann Leeds"),
        ("J. Smith", "K. Smith"),
        ("Gregory Abel", "Howard Abel"),
    ],
)
def test_incompatible_names(read: str, stored: str) -> None:
    assert not compatible(parse(read), parse(stored))


def test_parse_keeps_the_printed_surname() -> None:
    assert parse("Debra L. Reed-Klages").printed_last == "reed-klages"
    assert parse("Michael G. O’Grady").printed_last == "o'grady"
    assert parse("Allen, B. Marc").printed_last == "allen"
    assert parse("Henry Samueli, Ph.D.").printed_last == "samueli"


def test_edge_names() -> None:
    assert parse(" .. ") == parse("Dr.") == parse("")
    assert not compatible(parse(" .. "), parse(" .. "))
    assert compatible(parse("Buffett"), parse("Warren E. Buffett"))
    assert parse("Smith, Jr.").last == "smith"
