"""Tests for finding results the EDGAR item tag leaves out (BR-34).

Salesforce's 2026 results 8-K (``0001108524-26-000131``) has an Item 5.07
section but is tagged ``5.02,9.01``; its documents are real, downloaded
2026-11-29. ``mention-507.htm`` is synthetic.
"""

from datetime import date
from pathlib import Path

import psycopg
import pytest
from review_seed import seed_filing
from test_discover import EDGAR, HEADER, SEASON, FakeEdgar, load, run

from openboardroom.companies import sync_companies
from openboardroom.edgar import EdgarError
from openboardroom.pipeline.discover import discover
from openboardroom.pipeline.results_gaps import has_results_heading
from openboardroom.quality.notes import open_missing

RESULTS = "0001108524-26-000131"
OTHER = "0001108524-26-000138"
MEETING = date(2026, 5, 28)


def _salesforce(conn: psycopg.Connection, tmp_path: Path) -> int:
    path = tmp_path / "companies_crm.csv"
    path.write_text(HEADER + '0001108524,CRM,"Salesforce, Inc.",sp100,2026-01-01,,false\n')
    sync_companies(conn, path)
    seed_filing(conn, "0001108524-26-000085", stage="published", filed_at="2026-04-16",
                meeting_date=MEETING, cik="0001108524", ticker="CRM")  # fmt: skip
    row = conn.execute("select id from meetings where meeting_date = %s", (MEETING,)).fetchone()
    assert row is not None
    return row[0]


def _edgar(*, results: bytes | int | None = None, other: bytes | int | None = None) -> FakeEdgar:
    files: dict[str, object] = {"CIK0001108524.json": load("submissions_crm.json")}
    if results is not None:
        files["crm-20260528.htm"] = results
    if other is not None:
        files["crm-20260527.htm"] = other
    return FakeEdgar(files)


RESULTS_DOC = (EDGAR / "crm-20260528.htm").read_bytes()
OTHER_DOC = (EDGAR / "crm-20260527.htm").read_bytes()


def _discover(conn: psycopg.Connection, edgar: FakeEdgar, today: date) -> dict[str, int]:
    with edgar.client() as client:
        return discover(conn, client, *SEASON, today=today).notes


def _notes(conn: psycopg.Connection) -> list[tuple[str, str, bool]]:
    rows = conn.execute(
        "select kind, evidence, resolved_at is not null from data_quality_notes order by id"
    ).fetchall()
    return [tuple(r) for r in rows]


def test_heading_detection() -> None:
    assert has_results_heading(
        "Intro\nItem 5.07    Submission of Matters to a Vote of Security Holders.\n"
    )
    assert has_results_heading("ITEM 5.07. SUBMISSION OF MATTERS TO A VOTE")
    assert not has_results_heading(
        "On June 1 the Company, as reported under Item 5.07 of the Current Report, decided."
    )
    mention = (EDGAR / "mention-507.htm").read_bytes()
    from openboardroom.text import to_text

    assert not has_results_heading(to_text(mention))


def test_untagged_results_8k_is_collected_with_a_note(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _salesforce(conn, tmp_path)

    notes = _discover(conn, _edgar(results=RESULTS_DOC, other=OTHER_DOC), date(2026, 6, 10))

    assert notes == {"results_untagged": 1}
    stored = conn.execute(
        "select form, stage from filings where accession = %s", (RESULTS,)
    ).fetchone()
    assert stored == ("8-K", "discovered")
    assert conn.execute("select 1 from filings where accession = %s", (OTHER,)).fetchone() is None
    [(kind, evidence, _)] = _notes(conn)
    assert kind == "results_untagged"
    assert "5.02,9.01" in evidence and "Item 5.07" in evidence


def test_meeting_with_nothing_found_gets_a_missing_note(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _salesforce(conn, tmp_path)

    notes = _discover(conn, _edgar(other=OTHER_DOC), date(2026, 6, 10))

    assert notes == {"results_missing": 1}
    assert _notes(conn) == [
        ("results_missing", "searched 8-K and 8-K/A filed 2026-05-28..2026-06-10", False)
    ]


def test_rerun_adds_nothing_and_resolves(conn: psycopg.Connection, tmp_path: Path) -> None:
    meeting_id = _salesforce(conn, tmp_path)
    _discover(conn, _edgar(other=OTHER_DOC), date(2026, 6, 10))
    assert open_missing(conn) == {meeting_id}

    second = _discover(conn, _edgar(results=RESULTS_DOC, other=OTHER_DOC), date(2026, 6, 20))
    assert second == {"results_untagged": 1}
    assert open_missing(conn) == set()

    edgar = _edgar(results=RESULTS_DOC, other=OTHER_DOC)
    assert _discover(conn, edgar, date(2026, 6, 30)) == {}
    assert not [name for name in edgar.requested if name.endswith(".htm")]
    assert [k for k, _, _ in _notes(conn)] == ["results_missing", "results_untagged"]


def test_recent_or_already_found_meetings_are_skipped(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _salesforce(conn, tmp_path)
    edgar = _edgar(results=RESULTS_DOC, other=OTHER_DOC)
    assert _discover(conn, edgar, date(2026, 6, 3)) == {}  # 6 days after the meeting
    assert not [name for name in edgar.requested if name.endswith(".htm")]

    company = conn.execute("select id from companies where cik = '0001108524'").fetchone()
    assert company is not None
    conn.execute(
        "insert into filings (accession, company_id, cik, form, filed_at, source_url) "
        "values ('0001108524-26-000999', %s, '0001108524', '8-K', '2026-06-01', 'https://x')",
        (company[0],),
    )
    edgar = _edgar(results=RESULTS_DOC, other=OTHER_DOC)
    assert _discover(conn, edgar, date(2026, 6, 20)) == {}
    assert not [name for name in edgar.requested if name.endswith(".htm")]
    assert _notes(conn) == []


def test_missing_document_is_skipped_other_errors_stop(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _salesforce(conn, tmp_path)
    # No results document served: a 404, skipped; the run finishes.
    assert _discover(conn, _edgar(other=OTHER_DOC), date(2026, 6, 10)) == {"results_missing": 1}

    with pytest.raises(EdgarError):
        _discover(conn, _edgar(results=403, other=OTHER_DOC), date(2026, 6, 20))


def test_plain_discover_run_still_works(conn: psycopg.Connection, tmp_path: Path) -> None:
    _salesforce(conn, tmp_path)
    result = run(conn, _edgar(results=RESULTS_DOC, other=OTHER_DOC), *SEASON)
    assert result.new >= 1


def _with_row(change: dict[str, str]) -> FakeEdgar:
    submissions = load("submissions_crm.json")
    recent = submissions["filings"]["recent"]
    index = recent["accessionNumber"].index(RESULTS)
    for key, value in change.items():
        recent[key][index] = value
    return FakeEdgar({"CIK0001108524.json": submissions, "crm-20260528.htm": RESULTS_DOC,
                      "crm-20260527.htm": OTHER_DOC})  # fmt: skip


def test_missing_note_resolves_when_a_tagged_8k_arrives(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    meeting_id = _salesforce(conn, tmp_path)
    _discover(conn, _edgar(other=OTHER_DOC), date(2026, 6, 10))
    assert _discover(conn, _edgar(other=OTHER_DOC), date(2026, 6, 11)) == {}  # no second note

    tagged = _with_row({"items": "5.02,5.07,9.01"})
    assert _discover(conn, tagged, date(2026, 6, 12)) == {}
    assert open_missing(conn) == set()
    assert meeting_id not in open_missing(conn)


def test_untagged_amendment_gets_both_notes(conn: psycopg.Connection, tmp_path: Path) -> None:
    _salesforce(conn, tmp_path)

    notes = _discover(conn, _with_row({"form": "8-K/A"}), date(2026, 6, 10))

    assert notes == {"results_untagged": 1, "results_in_amendment": 1}


def test_candidate_without_a_document_is_skipped(conn: psycopg.Connection, tmp_path: Path) -> None:
    _salesforce(conn, tmp_path)

    notes = _discover(conn, _with_row({"primaryDocument": ""}), date(2026, 6, 10))

    assert notes == {"results_missing": 1}


def test_tagged_filings_and_filings_after_the_window_are_left_alone(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _salesforce(conn, tmp_path)
    tagged = _with_row({"items": "5.02,5.07,9.01"})
    with tagged.client() as client:
        # A backfill window ending before the results 8-K: the main pass skips it,
        # and gap detection mustn't collect it (or note a properly tagged filing).
        result = discover(conn, client, date(2026, 1, 1), date(2026, 5, 31),
                          today=date(2026, 11, 29))  # fmt: skip

    assert conn.execute("select 1 from filings where accession = %s", (RESULTS,)).fetchone() is None
    assert [k for k, _, _ in _notes(conn)] == ["results_missing"]
    assert _notes(conn)[0][1] == "searched 8-K and 8-K/A filed 2026-05-28..2026-05-31"
    assert result.notes == {"results_missing": 1}


def test_a_mention_split_by_a_line_break_isnt_a_heading() -> None:
    assert not has_results_heading("as previously reported in\nItem 5.07 of the Current Report")
    assert not has_results_heading("Exhibit index\nItem 5.07\n99.1 Press release")
    assert has_results_heading("Item 5.07 Submission of Matters to a Vote of Security Holders.")
    assert has_results_heading("ITEM 5.07. SUBMISSION OF MATTERS TO A VOTE OF SECURITY HOLDERS")
    assert has_results_heading("Item 5.07 – Submission of Matters to a Vote")


def test_candidate_documents_are_cached(conn: psycopg.Connection, tmp_path: Path) -> None:
    _salesforce(conn, tmp_path)
    cache = tmp_path / "cache"
    first = _edgar(other=OTHER_DOC)
    with first.client() as client:
        discover(conn, client, *SEASON, today=date(2026, 6, 10), cache_dir=cache)
    assert "crm-20260527.htm" in first.requested
    assert (cache / "candidates" / f"{OTHER}.htm").read_bytes() == OTHER_DOC

    second = _edgar(other=OTHER_DOC)
    with second.client() as client:
        discover(conn, client, *SEASON, today=date(2026, 6, 11), cache_dir=cache)
    assert "crm-20260527.htm" not in second.requested


def test_rerun_fills_the_tag_of_a_stored_untagged_filing(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _salesforce(conn, tmp_path)
    _discover(conn, _edgar(results=RESULTS_DOC, other=OTHER_DOC), date(2026, 6, 10))
    conn.execute("update filings set edgar_items = null where accession = %s", (RESULTS,))

    _discover(conn, _edgar(results=RESULTS_DOC, other=OTHER_DOC), date(2026, 6, 20))

    assert conn.execute(
        "select edgar_items from filings where accession = %s", (RESULTS,)
    ).fetchone() == ("5.02,9.01",)
