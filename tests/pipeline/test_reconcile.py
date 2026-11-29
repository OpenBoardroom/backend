"""Tests for the reconcile stage: direct, submit, collect, and the season report."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
import pytest
from llm_replay import Recorder, jsonl_response, mock_client, stream_response
from results_fixtures import ACCESSION, TEXT, apple, seed_apple
from review_seed import SETTINGS, add_8k
from test_extract import BATCH_ID, batch, result_line

from openboardroom.cli import main
from openboardroom.pipeline import reconcile as stage
from openboardroom.pipeline.reconcile import ReconcileResult, Report, report, run


def _message(output: object) -> dict[str, Any]:
    return {
        "id": "msg_fixture_results", "type": "message", "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": json.dumps(output)}],
        "stop_reason": "end_turn", "stop_sequence": None, "stop_details": None,
        "usage": {"input_tokens": 2500, "output_tokens": 900,
                  "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
    }  # fmt: skip


def _setup(conn: psycopg.Connection, tmp_path: Path, filed_at: str = "2026-02-24") -> int:
    seed_apple(conn)
    filing_id = add_8k(conn, ACCESSION, filed_at)
    (tmp_path / f"{ACCESSION}.txt").write_text(TEXT, encoding="utf-8")
    return filing_id


def _stage(conn: psycopg.Connection) -> str:
    row = conn.execute("select stage from filings where accession = %s", (ACCESSION,)).fetchone()
    assert row is not None
    return row[0]


def _results(conn: psycopg.Connection) -> int:
    row = conn.execute("select count(*) from vote_results").fetchone()
    assert row is not None
    return row[0]


def test_direct_reconciles_apple(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    recorder = Recorder(stream_response(_message(apple())))

    result = run(conn, mock_client(recorder), SETTINGS, tmp_path, mode="direct")

    assert result == ReconcileResult(reconciled=1, results=13)
    assert _stage(conn) == "reconciled"
    rows = conn.execute(
        "select bi.number, vr.outcome, vr.computed_outcome, vr.published_at is null "
        "from vote_results vr join ballot_items bi on bi.id = vr.ballot_item_id "
        "where vr.nominee_id is null order by bi.id"
    ).fetchall()
    assert rows == [
        ("1", None, None, True), ("2", "passed", "passed", True), ("3", "passed", "passed", True),
        ("4", "passed", "passed", True), ("5", "failed", "failed", True),
    ]  # fmt: skip
    sent = recorder.body()["messages"][0]["content"]
    assert "Wanda Austin" in sent and sent.index("Wanda Austin") < sent.index("<filing>")


def test_invented_count_goes_to_review(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    read = apple()
    read["items"][1]["counts"]["against"] = 202_435_746

    result = run(
        conn, mock_client(Recorder(stream_response(_message(read)))), SETTINGS, tmp_path,
        mode="direct",
    )  # fmt: skip

    assert result.in_review == 1 and _stage(conn) == "in_review" and _results(conn) == 0
    assert conn.execute(
        "select check_name, detail from check_results where not passed"
    ).fetchall() == [("count", "item 2: against 202435746 is not in the 8-K")]


def test_mismatch_with_stored_items_goes_to_review(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _setup(conn, tmp_path)
    read = apple()
    read["items"][4]["stated_outcome"] = None  # item 5 now computed only
    conn.execute("update nominees set name = 'Arthur D. Levinson' where name = 'Art Levinson'")

    result = run(
        conn, mock_client(Recorder(stream_response(_message(read)))), SETTINGS, tmp_path,
        mode="direct",
    )  # fmt: skip

    assert result.in_review == 1 and _results(conn) == 0
    detail = conn.execute(
        "select detail from check_results where not passed and check_name = 'consistency'"
    ).fetchone()
    assert detail is not None and "Art Levinson isn't one we stored" in detail[0]


def test_unlinked_date_is_out_of_scope(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    conn.execute("update meetings set meeting_date = '2026-02-20'")

    result = run(
        conn, mock_client(Recorder(stream_response(_message(apple())))), SETTINGS, tmp_path,
        mode="direct",
    )  # fmt: skip

    assert result.out_of_scope == 1 and _stage(conn) == "out_of_scope"
    detail = conn.execute("select detail from extraction_runs where kind = 'reconcile'").fetchone()
    assert detail == ("no stored meeting on 2026-02-24, the date the 8-K states",)


def test_no_recent_meeting_skips_the_call(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path, filed_at="2026-06-01")
    recorder = Recorder()

    result = run(conn, mock_client(recorder), SETTINGS, tmp_path, mode="direct")

    assert result == ReconcileResult(out_of_scope=1)
    assert recorder.requests == []
    assert conn.execute(
        "select detail from extraction_runs where kind = 'reconcile'"
    ).fetchone() == ("no stored meeting in the 60 days before this 8-K",)


def test_submit_then_collect(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)

    submitted = run(conn, mock_client(Recorder(batch("in_progress"))), SETTINGS, tmp_path,
                    mode="submit")  # fmt: skip
    collected = run(
        conn,
        mock_client(Recorder(
            batch("ended"), batch("ended"),
            jsonl_response([result_line(ACCESSION, _message(apple()))]),
        )),
        SETTINGS, tmp_path, mode="collect",
    )  # fmt: skip

    assert submitted == ReconcileResult(submitted=1)
    assert collected == ReconcileResult(reconciled=1, results=13)
    assert conn.execute(
        "select batch_id from extraction_runs where kind = 'reconcile'"
    ).fetchall() == [(BATCH_ID,)]


def test_report_rate(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    assert report(conn, 2026) == Report(items=5, reconciled=0, rate=0.0)
    run(conn, mock_client(Recorder(stream_response(_message(apple())))), SETTINGS, tmp_path,
        mode="direct")  # fmt: skip

    assert report(conn, 2026) == Report(items=5, reconciled=5, rate=1.0)
    assert report(conn, 2025) == Report(items=0, reconciled=0, rate=0.0)


def test_cli_prints_counts_and_report(
    monkeypatch: pytest.MonkeyPatch,
    role_urls: dict[str, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[object] = []

    def fake_run(*args: object, **kwargs: Any) -> ReconcileResult:
        seen.append((kwargs["mode"], kwargs.get("accession")))
        return ReconcileResult(reconciled=2, in_review=1, results=20)

    def fake_report(conn: object, season: int) -> Report:
        seen.append(season)
        return Report(items=50, reconciled=49, rate=0.98)

    monkeypatch.setenv("OBR_DATABASE_URL", role_urls["pipeline_rw"])
    monkeypatch.setenv("OBR_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    monkeypatch.setattr(stage, "run", fake_run)
    monkeypatch.setattr(stage, "report", fake_report)

    assert main(["reconcile", "--filing", ACCESSION]) == 0
    assert main(["reconcile", "--report", "--season", "2026"]) == 0

    out = capsys.readouterr().out
    assert seen == [("direct", ACCESSION), 2026]
    assert "reconcile: 2 reconciled, 1 in review, 0 out of scope, 0 failed" in out
    assert "2026 season: 49 of 50 items reconciled (98.0%)" in out


@pytest.mark.parametrize("check", ["quotes", "schema"])
def test_quote_and_schema_problems_name_their_check(
    conn: psycopg.Connection, tmp_path: Path, check: str
) -> None:
    _setup(conn, tmp_path)
    read = apple()
    if check == "quotes":
        read["date_quote"] = "The meeting was held on a day in February."
    else:
        del read["items"][0]["counts"]

    run(conn, mock_client(Recorder(stream_response(_message(read)))), SETTINGS, tmp_path,
        mode="direct")  # fmt: skip

    assert [c for (c,) in conn.execute(
        "select check_name from check_results where not passed"
    ).fetchall()] == [check]  # fmt: skip


def test_cli_rejects_bad_arguments_and_reports_errors(
    monkeypatch: pytest.MonkeyPatch,
    role_urls: dict[str, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for argv in (["--report", "--limit", "2"], ["--collect", "--limit", "2"],
                 ["--submit", "--filing", ACCESSION], ["--limit", "0"]):  # fmt: skip
        with pytest.raises(SystemExit):
            main(["reconcile", *argv])
    monkeypatch.delenv("OBR_DATABASE_URL", raising=False)
    assert main(["reconcile"]) == 1
    assert "OBR_DATABASE_URL" in capsys.readouterr().err

    monkeypatch.setenv("OBR_DATABASE_URL", role_urls["pipeline_rw"])
    monkeypatch.setenv("OBR_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")

    def failing_run(*args: object, **kwargs: object) -> ReconcileResult:
        return ReconcileResult(failed=1, errors=["x: text file missing"])

    monkeypatch.setattr(stage, "run", failing_run)
    assert main(["reconcile", "--collect"]) == 1
    assert "reconcile failed: x: text file missing" in capsys.readouterr().err


def test_results_already_stored_from_another_8k_go_to_review(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _setup(conn, tmp_path)
    earlier = add_8k(conn, "0001140361-26-006500", "2026-02-24", stage="reconciled")
    item = conn.execute("select id from ballot_items where number = '2'").fetchone()
    assert item is not None
    conn.execute(
        "insert into vote_results (ballot_item_id, votes_for, outcome, source_filing_id) "
        "values (%s, 1, 'passed', %s)",
        (item[0], earlier),
    )

    result = run(
        conn, mock_client(Recorder(stream_response(_message(apple())))), SETTINGS, tmp_path,
        mode="direct",
    )  # fmt: skip

    assert result.in_review == 1 and _results(conn) == 1
    detail = conn.execute(
        "select detail from check_results where not passed and check_name = 'consistency'"
    ).fetchone()
    assert detail == ("item 2 already has results from 0001140361-26-006500",)


def test_report_leaves_out_meetings_not_yet_held(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    run(conn, mock_client(Recorder(stream_response(_message(apple())))), SETTINGS, tmp_path,
        mode="direct")  # fmt: skip
    conn.execute("update meetings set meeting_date = '2026-12-30'")

    assert report(conn, 2026, today=date(2026, 11, 28)) == Report(items=0, reconciled=0, rate=0.0)
    assert report(conn, 2026, today=date(2026, 12, 31)) == Report(items=5, reconciled=5, rate=1.0)
