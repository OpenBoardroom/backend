"""Tests for reader reports: an insert-only public role and a bound on open reports (BR-74)."""

from collections.abc import Iterator

import psycopg
import pytest
from conftest import Dbmate, with_credentials
from psycopg.conninfo import conninfo_to_dict
from review_seed import seed_filing

INSERT = (
    "insert into reader_reports (ballot_item_id, part, body, source_url) "
    "values (%s, 'summary', 'The summary misstates the vote.', 'https://www.sec.gov/x')"
)
DB = "reader_reports_test"


@pytest.fixture(scope="module")
def urls(pg_url: str, dbmate: Dbmate) -> Iterator[dict[str, str]]:
    """A scratch database with the migrations applied, so committed seeds stay out of others."""
    parts = conninfo_to_dict(pg_url)
    admin = with_credentials(pg_url, str(parts["user"]), str(parts["password"]), DB)
    with psycopg.connect(pg_url, autocommit=True) as server:
        server.execute(f"create database {DB}")
    try:
        dbmate(admin, "up")
        out = {"admin": admin}
        for role, password in {
            "web_report": "web_report_test",
            "pipeline_rw": "pipeline_rw_test",
            "web_ro": "web_ro_test",
        }.items():
            out[role] = with_credentials(pg_url, role, password, DB)
        yield out
    finally:
        with psycopg.connect(pg_url, autocommit=True) as server:
            server.execute(f"drop database {DB} with (force)")


@pytest.fixture(scope="module")
def item_ids(urls: dict[str, str]) -> list[int]:
    """Ids of 101 published items: two real ones and 99 bare ones on the same meeting."""
    with psycopg.connect(urls["admin"]) as conn:
        seeded = seed_filing(conn, stage="published")
        conn.execute("update ballot_items set published_at = now()")
        conn.execute(
            "insert into ballot_items (meeting_id, number, extraction_run_id, published_at) "
            "select meeting_id, 'x' || g, extraction_run_id, now() "
            "from (select * from ballot_items limit 1) b, generate_series(1, 99) g"
        )
        rows = conn.execute("select id from ballot_items order by id").fetchall()
        conn.commit()
    assert seeded.item_ids
    return [i for (i,) in rows]


@pytest.fixture(autouse=True)
def clean(urls: dict[str, str]) -> Iterator[None]:
    yield
    with psycopg.connect(urls["admin"], autocommit=True) as conn:
        conn.execute("delete from reader_reports")


def _report(url: str, item: int) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(INSERT, (item,))


def test_web_report_inserts_a_report(urls: dict[str, str], item_ids: list[int]) -> None:
    _report(urls["web_report"], item_ids[0])
    with psycopg.connect(urls["admin"]) as conn:
        row = conn.execute("select status, received_at is not null from reader_reports").fetchone()
    assert row == ("open", True)


@pytest.mark.parametrize(
    "statement",
    [
        "select * from reader_reports",
        "update reader_reports set status = 'spam'",
        "delete from reader_reports",
        "insert into reader_reports (ballot_item_id, part, body) "
        "values ({item}, 'facts', 'Ten chars or more.') returning id",
        "insert into reader_reports (ballot_item_id, part, body, status) "
        "values ({item}, 'facts', 'Ten chars or more.', 'spam')",
        "select * from item_texts",
        "select * from published_item_texts",
    ],
)
def test_web_report_cannot_read_or_change(
    urls: dict[str, str], item_ids: list[int], statement: str
) -> None:
    with (
        psycopg.connect(urls["web_report"], autocommit=True) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute(statement.format(item=item_ids[0]))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("part", "body", "url"),
    [
        ("summary", "x" * 9, None),
        ("summary", "x" * 2001, None),
        ("other", "x" * 10, None),
        ("summary", "x" * 10, "http://x.example"),
        ("summary", "x" * 10, "https://" + "x" * 493),
    ],
)
def test_report_field_bounds(
    urls: dict[str, str], item_ids: list[int], part: str, body: str, url: str | None
) -> None:
    with (
        psycopg.connect(urls["web_report"], autocommit=True) as conn,
        pytest.raises(psycopg.errors.CheckViolation),
    ):
        conn.execute(
            "insert into reader_reports (ballot_item_id, part, body, source_url) "
            "values (%s, %s, %s, %s)",
            (item_ids[0], part, body, url),
        )


def test_flood_bound_per_item(urls: dict[str, str], item_ids: list[int]) -> None:
    for _ in range(20):
        _report(urls["web_report"], item_ids[0])
    with pytest.raises(psycopg.errors.RaiseException, match="report limit reached") as err:
        _report(urls["web_report"], item_ids[0])
    assert err.value.sqlstate == "P0001"
    with psycopg.connect(urls["admin"], autocommit=True) as conn:
        conn.execute(
            "update reader_reports set status = 'spam', resolved_at = now(), "
            "resolved_by = 'quinn' where id = (select min(id) from reader_reports)"
        )
    _report(urls["web_report"], item_ids[0])


def test_flood_bound_overall(urls: dict[str, str], item_ids: list[int]) -> None:
    with psycopg.connect(urls["admin"], autocommit=True) as conn:
        conn.execute(
            "insert into reader_reports (ballot_item_id, part, body) "
            "select item_ids.id, 'facts', 'Ten chars or more.' "
            "from unnest(%s::bigint[]) as item_ids(id), generate_series(1, 20)",
            (item_ids[:100],),
        )
        count = conn.execute("select count(*) from reader_reports").fetchone()
    assert count == (2000,)
    with pytest.raises(psycopg.errors.RaiseException, match="report limit reached"):
        _report(urls["web_report"], item_ids[100])


def test_resolution_consistency(urls: dict[str, str], item_ids: list[int]) -> None:
    _report(urls["web_report"], item_ids[0])
    with (
        psycopg.connect(urls["admin"], autocommit=True) as conn,
        pytest.raises(psycopg.errors.CheckViolation),
    ):
        conn.execute("update reader_reports set status = 'fixed'")


def test_pipeline_rw_reads_and_resolves(urls: dict[str, str], item_ids: list[int]) -> None:
    _report(urls["web_report"], item_ids[0])
    with psycopg.connect(urls["pipeline_rw"], autocommit=True) as conn:
        assert conn.execute("select count(*) from reader_reports").fetchone() == (1,)
        conn.execute(
            "update reader_reports set status = 'fixed', resolved_at = now(), "
            "resolved_by = 'quinn', note = 'Corrected.'"
        )
        assert conn.execute("select status from reader_reports").fetchone() == ("fixed",)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("delete from reader_reports")


def test_web_ro_cannot_read_reports(urls: dict[str, str]) -> None:
    with (
        psycopg.connect(urls["web_ro"], autocommit=True) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute("select * from reader_reports")


def test_temp_table_cannot_shadow_the_count(urls: dict[str, str], item_ids: list[int]) -> None:
    # Every role may create temp tables, and pg_temp is searched first unless the trigger
    # function qualifies its table.
    with psycopg.connect(urls["web_report"], autocommit=True) as conn:
        conn.execute("create temp table reader_reports (ballot_item_id bigint, status text)")
        for _ in range(20):
            conn.execute(
                INSERT.replace("into reader_reports", "into public.reader_reports"), (item_ids[0],)
            )
        with pytest.raises(psycopg.errors.RaiseException, match="report limit reached"):
            conn.execute(
                INSERT.replace("into reader_reports", "into public.reader_reports"), (item_ids[0],)
            )
