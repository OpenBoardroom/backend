"""Tests for the backup role: reads every table, now and later, and writes nothing (BR-47)."""

import psycopg
import pytest
from conftest import ROLE_PASSWORDS
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from testcontainers.community.postgres import PostgresContainer


def _tables(url: str) -> list[str]:
    with psycopg.connect(url) as conn:
        return [t for (t,) in conn.execute(
            "select tablename from pg_tables where schemaname = 'public' order by 1"
        ).fetchall()]  # fmt: skip


def test_backup_ro_reads_every_table(pg_url: str, role_urls: dict[str, str]) -> None:
    tables = _tables(pg_url)
    assert "disclosure_check_reviews" in tables
    with psycopg.connect(role_urls["backup_ro"]) as backup:
        for table in tables:
            backup.execute(sql.SQL("select count(*) from {}").format(sql.Identifier(table)))


def test_backup_ro_reads_future_tables(pg_url: str, role_urls: dict[str, str]) -> None:
    # A table a later migration adds is covered without a new grant.
    with psycopg.connect(pg_url, autocommit=True) as owner:
        owner.execute("create table later_table (id int)")
    try:
        with psycopg.connect(role_urls["backup_ro"]) as backup:
            assert backup.execute("select count(*) from later_table").fetchone() == (0,)
    finally:
        with psycopg.connect(pg_url, autocommit=True) as owner:
            owner.execute("drop table later_table")


def test_backup_ro_cannot_write(role_urls: dict[str, str]) -> None:
    with (
        psycopg.connect(role_urls["backup_ro"]) as backup,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        backup.execute("insert into companies (cik, ticker, name) values ('1', 'X', 'X Inc.')")


def dump_size(
    pg_container: PostgresContainer, dbname: str, password: str
) -> tuple[int | None, int]:
    """Run pg_dump as backup_ro to a file; return pg_dump's own exit code and the file's size."""
    code, _ = pg_container.exec([
        "sh", "-c",
        f"PGPASSWORD='{password}' pg_dump -Fc -h localhost -U backup_ro -d {dbname} -f /tmp/b.dump",
    ])  # fmt: skip
    _, size = pg_container.exec(["sh", "-c", "wc -c < /tmp/b.dump 2>/dev/null || echo 0"])
    assert isinstance(size, bytes)
    return code, int(size.decode().strip() or 0)


def test_pg_dump_as_backup_ro(pg_container: PostgresContainer, pg_url: str) -> None:
    dbname = str(conninfo_to_dict(pg_url)["dbname"])
    code, size = dump_size(pg_container, dbname, ROLE_PASSWORDS["backup_ro"])
    assert code == 0
    assert size > 1000


def test_pg_dump_failure_is_seen(pg_container: PostgresContainer, pg_url: str) -> None:
    # Final review: pg_dump's own exit code counts, not a pipe's.
    dbname = str(conninfo_to_dict(pg_url)["dbname"])
    del dbname
    code, _ = dump_size(pg_container, "no_such_database", ROLE_PASSWORDS["backup_ro"])
    assert code != 0
