"""Tests for the voting-procedures stage: direct, submit, and collect (BR-45)."""

import json
from pathlib import Path
from typing import Any

import psycopg
import pytest
from llm_replay import Recorder, jsonl_response, mock_client, stream_response
from review_seed import SETTINGS, seed_filing
from test_extract import BATCH_ID, batch, result_line

from openboardroom.cli import main
from openboardroom.pipeline import procedures as stage
from openboardroom.pipeline.procedures import ProceduresResult, recheck, run

FIXTURE = Path(__file__).parent.parent / "fixtures" / "filings" / "googl-2026-def14a.txt"
PROXY = "0000320193-26-000001"
ABSTAIN = "If you elect to “ABSTAIN,” the abstention has the same effect as a vote “AGAINST.”"
BROKER = (
    "Broker non-votes (described in Question 18) will not affect the outcome of any item of "
    "business being voted on at the Annual Meeting, assuming that a quorum is obtained."
)
DEADLINE = (
    "For a shareholder proposal to be considered timely for inclusion in our proxy statement for "
    "our 2027 Annual Meeting of Shareholders, the Corporate Secretary must receive the written "
    "proposal at the email address set forth on page 104 of this proxy statement no later than "
    "Friday, December 25, 2026."
)


def _message(output: object) -> dict[str, Any]:
    return {
        "id": "msg_fixture_procedures", "type": "message", "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": json.dumps(output)}],
        "stop_reason": "end_turn", "stop_sequence": None, "stop_details": None,
        "usage": {"input_tokens": 9000, "output_tokens": 400,
                  "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
    }  # fmt: skip


def _read(broker_quote: str = BROKER) -> dict[str, Any]:
    def entry(number: str, withheld: Any) -> dict[str, Any]:
        return {
            "number": number, "part": "",
            "abstentions": {"effect": "counted_against", "quote": ABSTAIN},
            "broker_non_votes": {"effect": "no_effect", "quote": broker_quote},
            "withheld": withheld,
        }  # fmt: skip

    return {
        "items": [entry("1", {"effect": "not_applicable", "quote": ABSTAIN}), entry("2", None)],
        "proposal_deadline": {"date": "2026-12-25", "quote": DEADLINE},
    }


def _setup(conn: psycopg.Connection, tmp_path: Path) -> list[int]:
    seeded = seed_filing(conn, PROXY, stage="published")
    conn.execute("update ballot_items set published_at = now()")
    (tmp_path / f"{PROXY}.txt").write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    return seeded.item_ids


def _stored(conn: psycopg.Connection) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select abstentions_effect, broker_non_votes_effect, withheld_effect "
        "from item_vote_procedures order by ballot_item_id"
    ).fetchall()


def _stage_and_deadline(conn: psycopg.Connection) -> tuple[Any, ...]:
    row = conn.execute(
        "select f.stage, m.proposal_deadline::text from filings f "
        "join meetings m on m.proxy_filing_id = f.id where f.accession = %s",
        (PROXY,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def test_direct_read_writes_rows_and_deadline(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    recorder = Recorder(stream_response(_message(_read())))

    result = run(conn, mock_client(recorder), SETTINGS, tmp_path, mode="direct")

    assert result == ProceduresResult(read=1)
    # Item 1 isn't a plurality election, so its withheld answer isn't stored.
    assert _stored(conn) == [
        ("counted_against", "no_effect", None),
        ("counted_against", "no_effect", None),
    ]
    assert _stage_and_deadline(conn) == ("published", "2026-12-25")
    sent = recorder.body()
    content = sent["messages"][0]["content"]
    assert "Report on Water Use" in content and "Broker non-votes" in content
    assert len(content.split()) < 9000
    assert conn.execute(
        "select status, prompt_version from extraction_runs where kind = 'procedures'"
    ).fetchall() == [("succeeded", "2")]


def test_problem_read_goes_to_review_and_writes_nothing(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _setup(conn, tmp_path)
    bad = _read(broker_quote="Broker non-votes count against everything.")

    result = run(
        conn, mock_client(Recorder(stream_response(_message(bad)))), SETTINGS, tmp_path,
        mode="direct",
    )  # fmt: skip

    assert result.in_review == 1 and result.read == 0
    assert _stored(conn) == []
    # A published proxy stays published: the read's problems never unpublish it.
    assert _stage_and_deadline(conn) == ("published", None)
    failed = conn.execute(
        "select c.check_name, c.detail from check_results c join extraction_runs r "
        "on r.id = c.extraction_run_id where r.kind = 'procedures' and not c.passed"
    ).fetchall()
    assert failed and "broker_non_votes quote not found" in failed[0][1]


def test_refusal_keeps_the_proxy_published(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    details = {"type": "refusal", "category": "x", "explanation": "y"}
    refusal = {**_message(_read()), "stop_reason": "refusal", "stop_details": details}

    result = run(
        conn, mock_client(Recorder(stream_response(refusal))), SETTINGS, tmp_path, mode="direct"
    )

    assert result.in_review == 1
    assert _stage_and_deadline(conn) == ("published", None)


def test_call_failure_retries_then_caps(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    truncated = {**_message(_read()), "stop_reason": "max_tokens"}
    for _ in range(2):
        result = run(
            conn, mock_client(Recorder(stream_response(truncated))), SETTINGS, tmp_path,
            mode="direct",
        )  # fmt: skip
        assert result.failed == 1

    capped = run(conn, mock_client(Recorder()), SETTINGS, tmp_path, mode="direct")

    assert capped.failed == 0 and "needs a person" in capped.errors[0]
    assert _stage_and_deadline(conn) == ("published", None)


def test_submit_then_collect(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)

    submitted = run(
        conn, mock_client(Recorder(batch("in_progress"))), SETTINGS, tmp_path, mode="submit"
    )
    collected = run(
        conn,
        mock_client(Recorder(
            batch("ended"), batch("ended"), jsonl_response([result_line(PROXY, _message(_read()))]),
        )),
        SETTINGS, tmp_path, mode="collect",
    )  # fmt: skip

    assert submitted == ProceduresResult(submitted=1)
    assert collected == ProceduresResult(read=1)
    assert len(_stored(conn)) == 2
    assert conn.execute(
        "select status, batch_id from extraction_runs where kind = 'procedures'"
    ).fetchall() == [("succeeded", BATCH_ID)]


def test_rerun_skips_read_proxies(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    run(conn, mock_client(Recorder(stream_response(_message(_read())))), SETTINGS, tmp_path,
        mode="direct")  # fmt: skip

    again = run(conn, mock_client(Recorder()), SETTINGS, tmp_path, mode="direct")

    assert again == ProceduresResult()


def test_unpublished_and_withdrawn_items_are_not_sent(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    ids = _setup(conn, tmp_path)
    conn.execute("update ballot_items set status = 'withdrawn' where id = %s", (ids[1],))
    one = _read()
    one["items"] = one["items"][:1]
    recorder = Recorder(stream_response(_message(one)))

    result = run(conn, mock_client(recorder), SETTINGS, tmp_path, mode="direct")

    assert result == ProceduresResult(read=1)
    assert "Report on Water Use" not in recorder.body()["messages"][0]["content"]


def test_unpublished_proxy_is_not_pending(conn: psycopg.Connection, tmp_path: Path) -> None:
    seed_filing(conn, PROXY, stage="checked")

    assert run(conn, mock_client(Recorder()), SETTINGS, tmp_path, mode="direct") == (
        ProceduresResult()
    )


def test_cli_prints_counts(
    monkeypatch: pytest.MonkeyPatch,
    role_urls: dict[str, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[tuple[str, int | None, str | None]] = []

    def fake(conn: object, client: object, settings: object, text_dir: Path, **kwargs: Any) -> Any:
        seen.append((kwargs["mode"], kwargs.get("limit"), kwargs.get("accession")))
        return ProceduresResult(read=3, in_review=1, failed=1, errors=["x: bad"])

    monkeypatch.setenv("OBR_DATABASE_URL", role_urls["pipeline_rw"])
    monkeypatch.setenv("OBR_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-a-real-key")
    monkeypatch.setattr(stage, "run", fake)

    assert main(["procedures", "--filing", PROXY]) == 1

    out = capsys.readouterr()
    assert seen == [("direct", None, PROXY)]
    assert "procedures: 3 read, 1 in review, 1 failed, 0 submitted, 0 waiting" in out.out
    assert "x: bad" in out.err
    assert main(["procedures", "--submit", "--limit", "5"]) == 1
    assert seen[-1] == ("submit", 5, None)


def test_deadline_only_problem_keeps_the_items(conn: psycopg.Connection, tmp_path: Path) -> None:
    # Final review: a date stated in its own sentence fails the deadline check;
    # the verified items are still stored and the deadline stays unknown.
    _setup(conn, tmp_path)
    read = _read()
    read["proposal_deadline"] = {
        "date": "2026-12-25",
        "quote": "no later than Friday, December 25, 2026.",
    }

    result = run(
        conn, mock_client(Recorder(stream_response(_message(read)))), SETTINGS, tmp_path,
        mode="direct",
    )  # fmt: skip

    assert result == ProceduresResult(read=1)
    assert len(_stored(conn)) == 2
    assert _stage_and_deadline(conn) == ("published", None)
    failed = conn.execute(
        "select c.detail from check_results c join extraction_runs r "
        "on r.id = c.extraction_run_id where r.kind = 'procedures' and not c.passed"
    ).fetchall()
    assert failed == [("proposal_deadline quote is not the Rule 14a-8 deadline",)]


def test_plurality_election_keeps_its_withheld_answer(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _setup(conn, tmp_path)
    conn.execute("update ballot_items set vote_base = 'plurality' where number = '1'")
    run(conn, mock_client(Recorder(stream_response(_message(_read())))), SETTINGS, tmp_path,
        mode="direct")  # fmt: skip
    assert _stored(conn)[0] == ("counted_against", "no_effect", "not_applicable")


FIXED = "Broker non-votes count as described in our voting section."


def test_recheck_applies_a_stored_read_that_now_passes(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    _setup(conn, tmp_path)
    run(conn, mock_client(Recorder(stream_response(_message(_read(broker_quote=FIXED))))),
        SETTINGS, tmp_path, mode="direct")  # fmt: skip
    assert _stored(conn) == []
    # Nothing changes while the read still fails.
    still = recheck(conn, tmp_path)
    assert (still.read, still.in_review) == (0, 1)
    assert _stored(conn) == []
    text = tmp_path / f"{PROXY}.txt"
    text.write_text(text.read_text(encoding="utf-8") + "\n" + FIXED + "\n", encoding="utf-8")

    result = recheck(conn, tmp_path)

    assert result == ProceduresResult(read=1)
    assert len(_stored(conn)) == 2
    assert _stage_and_deadline(conn) == ("published", "2026-12-25")
    detail = conn.execute("select detail from extraction_runs where kind = 'procedures'").fetchone()
    assert detail is not None and detail[0].startswith("rechecked; earlier: quotes: item 1")
    assert conn.execute(
        "select count(*) from check_results c join extraction_runs r "
        "on r.id = c.extraction_run_id where r.kind = 'procedures' and not c.passed"
    ).fetchone() == (0,)
    # A stored read is never rechecked again.
    assert recheck(conn, tmp_path) == ProceduresResult()


def test_recheck_leaves_deadline_only_reads_alone(conn: psycopg.Connection, tmp_path: Path) -> None:
    _setup(conn, tmp_path)
    read = _read()
    read["proposal_deadline"] = {
        "date": "2026-12-25",
        "quote": "no later than Friday, December 25, 2026.",
    }
    run(conn, mock_client(Recorder(stream_response(_message(read)))), SETTINGS, tmp_path,
        mode="direct")  # fmt: skip
    assert recheck(conn, tmp_path) == ProceduresResult()


def test_cli_recheck(
    monkeypatch: pytest.MonkeyPatch, role_urls: dict[str, str], tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("OBR_DATABASE_URL", role_urls["pipeline_rw"])
    monkeypatch.setenv("OBR_CACHE_DIR", str(tmp_path))

    def fake(conn: object, text_dir: Path, raw_dir: Path) -> ProceduresResult:
        return ProceduresResult(read=2)

    monkeypatch.setattr(stage, "recheck", fake)

    assert main(["procedures", "--recheck"]) == 0
    assert "procedures: 2 read, 0 in review" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["procedures", "--recheck", "--filing", PROXY])


INTEL_ROW = (
    "2. Ratification of selection of independent registered public accounting firm | For, "
    "against or abstain. | Majority of shares present or represented.*** | Counted as vote. Same "
    "effect as votes against. | No effect."
)


def test_vote_tables_are_sent_and_quotable(conn: psycopg.Connection, tmp_path: Path) -> None:
    # A row rebuilt from the proxy's HTML (merged cells repeated) is a valid quote.
    _setup(conn, tmp_path)
    raw = tmp_path / "raw"
    raw.mkdir()
    table = Path(__file__).parent.parent / "fixtures" / "filings" / "intc-2026-vote-table.htm"
    (raw / f"{PROXY}.htm").write_bytes(table.read_bytes())
    read = _read()
    read["items"][1]["broker_non_votes"] = {"effect": "no_effect", "quote": INTEL_ROW}
    recorder = Recorder(stream_response(_message(read)))

    result = run(conn, mock_client(recorder), SETTINGS, tmp_path, mode="direct", raw_dir=raw)

    assert result == ProceduresResult(read=1)
    assert INTEL_ROW in recorder.body()["messages"][0]["content"]


def test_deadline_only_read_keeps_a_stored_deadline(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    # Final review 7: a verified deadline from an earlier read isn't erased.
    _setup(conn, tmp_path)
    conn.execute(
        "update meetings set proposal_deadline = '2026-12-25', proposal_deadline_quote = %s",
        (DEADLINE,),
    )
    read = _read()
    read["proposal_deadline"] = {
        "date": "2026-12-25",
        "quote": "no later than Friday, December 25, 2026.",
    }
    run(conn, mock_client(Recorder(stream_response(_message(read)))), SETTINGS, tmp_path,
        mode="direct")  # fmt: skip
    assert _stage_and_deadline(conn) == ("published", "2026-12-25")
