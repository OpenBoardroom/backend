"""Tests for the obr quality commands (BR-35)."""

import io
from datetime import date
from pathlib import Path

import psycopg
import pytest
from review_seed import add_8k, seed_filing

from openboardroom.cli import main
from openboardroom.quality import cli as quality_cli
from openboardroom.quality.run import RunResult, run_checks
from openboardroom.quality.store import review_state

TODAY = date(2026, 11, 30)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, role_urls: dict[str, str],
        tmp_path: Path) -> pytest.MonkeyPatch:  # fmt: skip
    monkeypatch.setenv("OBR_DATABASE_URL", role_urls["pipeline_rw"])
    monkeypatch.setenv("OBR_REVIEWER", "quinn")
    monkeypatch.setenv("OBR_CACHE_DIR", str(tmp_path))
    return monkeypatch


def test_check_prints_a_summary(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[int] = []

    def fake(conn: object, season: int, *_: object) -> RunResult:
        seen.append(season)
        return RunResult(new=3, unchanged=1, changed=0,
                         by_outcome={"meets": 2, "misses": 1, "unclear": 1})  # fmt: skip

    env.setattr("openboardroom.quality.cli.run_checks", fake)

    assert main(["quality", "check", "--season", "2026"]) == 0
    assert seen == [2026]
    assert capsys.readouterr().out.strip() == (
        "quality check: 3 new, 1 unchanged, 0 changed; "
        "meets 2, misses 1, not_applicable 0, unclear 1"
    )


def test_review_needs_a_reviewer(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.delenv("OBR_REVIEWER")
    assert main(["quality", "review"]) == 1
    assert "OBR_REVIEWER" in capsys.readouterr().err


def test_review_session(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 2, 24))
    conn.execute("update ballot_items set published_at = now(), vote_standard_text = null")
    add_8k(conn, "0001140361-26-006577", "2026-02-25")
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")
    first, second = (
        r
        for (r,) in conn.execute(
            "select id from disclosure_checks where check_id = 'vote_required_stated' order by id"
        ).fetchall()
    )
    script = iter(["c", "not in the proxy", "d", " ", "d", "in the Q&A section"] + ["q"] * 20)
    out = io.StringIO()

    decided = quality_cli.review_session(
        conn,
        "quinn",
        lambda prompt: next(script),
        out,
        season=2026,
        only="vote_required_stated",
    )

    assert decided == 2
    assert review_state(conn, first) == "confirmed"
    assert review_state(conn, second) == "dismissed"
    text = out.getvalue()
    assert "No vote standard stated for item 1" in text
    assert "a reason is required" in text


def test_review_session_decides_a_meeting(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 2, 24))
    conn.execute("update ballot_items set published_at = now(), vote_standard_text = null")
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")
    script = iter(["m", "y", "c", "no vote standards anywhere"] + ["q"] * 20)

    decided = quality_cli.review_session(
        conn,
        "quinn",
        lambda prompt: next(script),
        io.StringIO(),
        season=2026,
        only="vote_required_stated",
    )

    assert decided == 2


def test_show_and_report_commands(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["quality", "show", "NOPE", "--season", "2026"]) == 1
    assert "no results for NOPE" in capsys.readouterr().err
    assert main(["quality", "report", "--season", "2026"]) == 0
    assert "Required disclosures" in capsys.readouterr().out


def test_review_session_skips_quits_and_rejects_bad_choices(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=date(2026, 2, 24))
    conn.execute("update ballot_items set published_at = now(), vote_standard_text = null")
    run_checks(conn, 2026, TODAY, tmp_path / "text", tmp_path / "raw")
    # skip the first; on the second, a bad meeting choice, then a blank reason, then quit.
    script = iter(["s", "m", "n", "m", "y", "x", "m", "y", "c", " ", "q"])
    out = io.StringIO()

    decided = quality_cli.review_session(
        conn,
        "quinn",
        lambda prompt: next(script),
        out,
        season=2026,
        only="vote_required_stated",
    )

    assert decided == 0
    assert "a reason is required" in out.getvalue()


def test_review_command_runs_the_session(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[object] = []

    def fake(conn: object, reviewer: str, ask: object, out: object, **kwargs: object) -> int:
        seen.append((reviewer, kwargs))
        return 3

    env.setattr("openboardroom.quality.cli.review_session", fake)

    assert main(["quality", "review", "--season", "2026", "--check", "results_tagged"]) == 0
    assert seen == [("quinn", {"season": 2026, "only": "results_tagged"})]
    assert "3 decisions recorded" in capsys.readouterr().out


def test_dispute_commands(env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    seen: list[tuple[object, ...]] = []

    def fake_open(conn: object, finding: int, raised_by: str, summary: str, reviewer: str) -> int:
        seen.append(("open", finding, raised_by, summary, reviewer))
        return 7

    def fake_close(conn: object, dispute: int, outcome: str, reviewer: str, reason: str) -> None:
        seen.append(("close", dispute, outcome, reviewer, reason))

    env.setattr("openboardroom.quality.cli.open_dispute", fake_open)
    env.setattr("openboardroom.quality.cli.close_dispute", fake_close)

    assert main(["quality", "dispute", "open", "3", "--raised-by", "company",
                 "--summary", "Stated on page 90"]) == 0  # fmt: skip
    assert "dispute 7 opened on finding 3" in capsys.readouterr().out
    assert main(["quality", "dispute", "close", "7", "--outcome", "withdrawn",
                 "--reason", "It is stated on page 90"]) == 0  # fmt: skip
    assert "dispute 7 closed: withdrawn" in capsys.readouterr().out
    assert seen == [
        ("open", 3, "company", "Stated on page 90", "quinn"),
        ("close", 7, "withdrawn", "quinn", "It is stated on page 90"),
    ]


def test_dispute_commands_refuse(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from openboardroom.quality.findings import FindingError

    def refuse(*_: object) -> int:
        raise FindingError("a summary is required")

    env.setattr("openboardroom.quality.cli.open_dispute", refuse)
    assert main(["quality", "dispute", "open", "3", "--raised-by", "company",
                 "--summary", " "]) == 1  # fmt: skip
    assert "a summary is required" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["quality", "dispute", "open", "3", "--raised-by", "lawyer", "--summary", "x"])
    env.delenv("OBR_REVIEWER")
    assert main(["quality", "dispute", "close", "7", "--outcome", "upheld", "--reason", "r"]) == 1


def test_public_text_is_flagged(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["quality", "dispute", "open", "--help"])
    assert "shown publicly" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["quality", "dispute", "close", "--help"])
    assert "shown publicly" in capsys.readouterr().out
