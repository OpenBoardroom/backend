"""Tests for running the checks and versioning their results (BR-35)."""

from datetime import date
from pathlib import Path

import psycopg
from review_seed import add_8k, seed_filing

from openboardroom.quality.checks import CHECKS
from openboardroom.quality.run import run_checks

TODAY = date(2026, 11, 30)


def _seed(conn: psycopg.Connection) -> None:
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 2, 24))
    conn.execute("update ballot_items set published_at = now()")
    add_8k(conn, "0001140361-26-006577", "2026-02-25")


def _run(conn: psycopg.Connection, tmp_path: Path):  # noqa: ANN202
    return run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")


def _live(conn: psycopg.Connection) -> int:
    row = conn.execute(
        "select count(*) from disclosure_checks where superseded_at is null"
    ).fetchone()
    assert row is not None
    return row[0]


def test_run_records_every_check_for_every_subject(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _seed(conn)
    per_subject = {kind: sum(c.subject == kind for c in CHECKS)
                   for kind in ("meeting", "proxy", "item", "filing")}  # fmt: skip

    result = _run(conn, tmp_path)

    expected = (
        per_subject["meeting"]
        + per_subject["proxy"]
        + 2 * per_subject["item"]
        + per_subject["filing"]
    )
    assert result.new == expected == _live(conn)
    assert sum(result.by_outcome.values()) == expected
    assert conn.execute(
        "select distinct season, tier in ('required', 'practice') from disclosure_checks"
    ).fetchall() == [(2026, True)]


def test_rerun_unchanged_keeps_rows_and_reviews(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn)
    first = _run(conn, tmp_path)
    row = conn.execute(
        "select id from disclosure_checks where outcome = 'misses' order by id limit 1"
    ).fetchone()
    assert row is not None
    conn.execute(
        "insert into disclosure_check_reviews (disclosure_check_id, decision, reviewer, reason) "
        "values (%s, 'confirmed', 'quinn', 'checked the proxy')",
        (row[0],),
    )

    again = _run(conn, tmp_path)

    assert (again.new, again.changed, again.unchanged) == (0, 0, first.new)
    assert conn.execute(
        "select superseded_at is null from disclosure_checks where id = %s", (row[0],)
    ).fetchone() == (True,)


def test_changed_result_supersedes(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn)
    conn.execute("update ballot_items set vote_standard_text = null")
    _run(conn, tmp_path)
    old = conn.execute(
        "select id from disclosure_checks where check_id = 'vote_required_stated' "
        "and outcome = 'misses' order by id limit 1"
    ).fetchone()
    assert old is not None
    conn.execute(
        "insert into disclosure_check_reviews (disclosure_check_id, decision, reviewer, reason) "
        "values (%s, 'confirmed', 'quinn', 'not in the proxy')",
        (old[0],),
    )
    conn.execute("update ballot_items set vote_standard_text = 'A majority of votes cast.'")

    again = _run(conn, tmp_path)

    assert again.changed == 2
    assert conn.execute(
        "select superseded_at is not null from disclosure_checks where id = %s", (old[0],)
    ).fetchone() == (True,)
    assert conn.execute(
        "select count(*) from disclosure_check_reviews where disclosure_check_id = %s", (old[0],)
    ).fetchone() == (1,)
    assert conn.execute(
        "select outcome from disclosure_checks where check_id = 'vote_required_stated' "
        "and superseded_at is null order by id"
    ).fetchall() == [("meets",), ("meets",)]


def test_subjects_that_leave_scope_are_superseded(conn: psycopg.Connection, tmp_path: Path) -> None:
    _seed(conn)
    _run(conn, tmp_path)
    before = _live(conn)
    conn.execute("update meetings set meeting_date = '2025-06-01'")  # out of the season

    _run(conn, tmp_path)

    assert before > 0 and _live(conn) == 0


def test_upcoming_meetings_get_proxy_checks_only(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 12, 20))
    conn.execute("update ballot_items set published_at = now()")

    _run(conn, tmp_path)

    checks = {c for (c,) in conn.execute(
        "select distinct check_id from disclosure_checks where superseded_at is null"
    ).fetchall()}  # fmt: skip
    assert checks == {c.id for c in CHECKS if c.phase == "proxy"}
