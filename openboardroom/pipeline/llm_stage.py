"""The direct, submit, and collect loop shared by LLM stages over one filing at a time.

A stage (supplements, reconcile) supplies four hooks: which filings are
pending, what to prepare before the call (or to set the filing aside without
one), how to build the request, and what to do with a successful output. The
loop handles the rest the same way for every stage: the billed-failure cap,
failed calls (the filing stays ``fetched``), refusals (to review, with the
reason recorded), one batch per submit that is never retried, and collect,
which retries a refused, errored, or expired result once directly.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from typing import Any, Literal, Protocol, cast

import anthropic
import httpx2
import psycopg

from openboardroom.extract import store
from openboardroom.extract.checks import CheckResult
from openboardroom.extract.llm import (
    LlmSettings,
    Outcome,
    batch_outcomes,
    batch_status,
    run_params,
    submit_requests,
)

Mode = Literal["direct", "submit", "collect"]
_API_ERRORS = (anthropic.APIError, httpx2.HTTPError)
# As for proxies: two billed failures at the current version need a person.
MAX_BILLED_FAILURES = 2


class Filing(Protocol):
    """What the loop needs from a pending filing."""

    @property
    def filing_id(self) -> int:
        """The filing's id."""
        ...

    @property
    def accession(self) -> str:
        """The filing's accession number."""
        ...


class Tally:
    """Counts by result name, and one message per failure."""

    def __init__(self) -> None:
        """Start with no counts and no errors."""
        self.counts: Counter[str] = Counter()
        self.errors: list[str] = []

    def add(self, result: str, accession: str, detail: str | None = None) -> None:
        """Count one filing's result, recording ``detail`` as an error when given."""
        self.counts[result] += 1
        if detail is not None:
            self.errors.append(f"{accession}: {detail}")


@dataclass(frozen=True)
class SetAside:
    """A filing set ``out_of_scope`` without a call.

    Attributes:
        reason: Recorded in a run's detail when given; None records no run.
    """

    reason: str | None = None


# The hooks take Any for the filing and the prepared context: each stage
# passes its own types, and the loop only hands them back.
Prepare = Callable[[psycopg.Connection, Any], Any]
Params = Callable[[LlmSettings, str, Any], dict[str, object]]
Apply = Callable[[psycopg.Connection, Any, Any, str, dict[str, Any], int, Tally], None]


@dataclass(frozen=True)
class StageSpec:
    """One LLM stage's hooks and versions.

    Attributes:
        name: The stage, for messages.
        kind: Its ``extraction_runs.kind``.
        prompt_version: Recorded as the run's prompt and schema version.
        pending: Fetched filings to process, optionally one accession.
        relink: The filing again at collect time, or None when it no longer qualifies.
        prepare: The context the request and ``apply`` need, or ``SetAside``.
        params: The request parameters for a filing's text and context.
        apply: What to do with a successful output, inside the run's transaction.
            It sets the filing's stage and counts the result.
        refuse_stage: The filing's stage after a refusal, or None to leave it
            (a published proxy read for procedures stays published; BR-45).
    """

    name: str
    kind: str
    prompt_version: str
    pending: Callable[[psycopg.Connection, str | None], list[Any]]
    relink: Callable[[psycopg.Connection, str], Any | None]
    prepare: Prepare
    params: Params
    apply: Apply
    refuse_stage: str | None = "in_review"


def _now() -> datetime:
    return datetime.now(UTC)


def read_text(text_dir: Path, accession: str) -> str | None:
    """A filing's cached text, or None when the fetch stage hasn't written it."""
    path = text_dir / f"{accession}.txt"
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _capped(conn: psycopg.Connection, spec: StageSpec, filing_id: int) -> bool:
    row = conn.execute(
        "select count(*) from extraction_runs where filing_id = %s and kind = %s "
        "and status = 'failed' and input_tokens is not null and prompt_version = %s",
        (filing_id, spec.kind, spec.prompt_version),
    ).fetchone()
    return bool(row and row[0] >= MAX_BILLED_FAILURES)


def _record(
    conn: psycopg.Connection,
    spec: StageSpec,
    filing_id: int,
    settings: LlmSettings,
    outcome: Outcome | None,
    started: datetime,
    batch_id: str | None = None,
) -> int:
    return store.insert_llm_run(
        conn, filing_id, settings, outcome, started, batch_id, kind=spec.kind,
        prompt_version=spec.prompt_version, schema_version=spec.prompt_version,
    )  # fmt: skip


def _finish(
    conn: psycopg.Connection,
    spec: StageSpec,
    filing: Filing,
    context: Any,
    text: str,
    outcome: Outcome,
    finish: Callable[[Outcome], int],
    tally: Tally,
) -> None:
    """Record one filing's outcome and act on it, in one transaction."""
    with conn.transaction():
        run_id = finish(outcome)
        if outcome.status == "failed":
            tally.add("failed", filing.accession, outcome.detail)
            return
        if outcome.status == "refused":
            # Record why, so review shows the reason (no other check ran).
            store.insert_check_results(
                conn, run_id, [CheckResult("consistency", False, outcome.detail or "refused")]
            )
            if spec.refuse_stage is not None:
                store.set_stage(conn, filing.filing_id, spec.refuse_stage)
            tally.add("in_review", filing.accession)
            return
        output = cast(dict[str, Any], outcome.output)
        spec.apply(conn, filing, context, text, output, run_id, tally)


def _set_aside(
    conn: psycopg.Connection,
    spec: StageSpec,
    filing: Filing,
    settings: LlmSettings,
    aside: SetAside,
    tally: Tally,
) -> None:
    with conn.transaction():
        if aside.reason is not None:
            run_id = _record(conn, spec, filing.filing_id, settings, None, _now())
            conn.execute(
                "update extraction_runs set status = 'succeeded', detail = %s, "
                "finished_at = now() where id = %s",
                (aside.reason, run_id),
            )
        store.set_stage(conn, filing.filing_id, "out_of_scope")
    tally.add("out_of_scope", filing.accession)


def _ready(
    conn: psycopg.Connection,
    spec: StageSpec,
    settings: LlmSettings,
    text_dir: Path,
    tally: Tally,
    limit: int | None,
    accession: str | None,
) -> list[tuple[Filing, Any, str]]:
    """Filings ready for a call: under the cap, not set aside, with text."""
    ready: list[tuple[Filing, Any, str]] = []
    for filing in spec.pending(conn, accession):
        if limit is not None and len(ready) >= limit:
            break
        if _capped(conn, spec, filing.filing_id):
            tally.errors.append(
                f"{filing.accession}: skipped: {MAX_BILLED_FAILURES} billed failed "
                f"{spec.kind} runs at prompt version {spec.prompt_version}; needs a person"
            )
            continue
        context = spec.prepare(conn, filing)
        if isinstance(context, SetAside):
            _set_aside(conn, spec, filing, settings, context, tally)
            continue
        text = read_text(text_dir, filing.accession)
        if text is None:
            tally.add("failed", filing.accession, "text file missing")
            continue
        ready.append((filing, context, text))
    return ready


def _direct(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    settings: LlmSettings,
    spec: StageSpec,
    item: tuple[Filing, Any, str],
    tally: Tally,
) -> None:
    filing, context, text = item
    # An earlier filing in this run may have changed the context (a withdrawal).
    fresh = spec.prepare(conn, filing)
    if not isinstance(fresh, SetAside):
        context = fresh
    started = _now()
    outcome = run_params(client, spec.params(settings, text, context))

    def record(result: Outcome) -> int:
        return _record(conn, spec, filing.filing_id, settings, result, started)

    _finish(conn, spec, filing, context, text, outcome, record, tally)


def _submit(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    settings: LlmSettings,
    spec: StageSpec,
    ready: list[tuple[Filing, Any, str]],
    tally: Tally,
) -> None:
    if not ready:
        return
    requests = [(f.accession, spec.params(settings, text, ctx)) for f, ctx, text in ready]
    started = _now()
    try:
        batch_id = submit_requests(client, requests)
    except _API_ERRORS as error:
        tally.counts["failed"] += len(requests)
        tally.errors.append(f"batch submit failed: {type(error).__name__}")
        return
    with conn.transaction():
        for filing, _, _ in ready:
            _record(conn, spec, filing.filing_id, settings, None, started, batch_id)
    tally.counts["submitted"] += len(ready)


def _collect_one(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    settings: LlmSettings,
    spec: StageSpec,
    text_dir: Path,
    run: store.SubmittedRun,
    result: Any,
    tally: Tally,
) -> None:
    accession = run.filing.accession
    filing = spec.relink(conn, accession)
    context = spec.prepare(conn, filing) if filing is not None else None
    text = read_text(text_dir, accession)
    if filing is None or isinstance(context, SetAside) or text is None:
        why = "text file missing" if text is None else "no longer linked to a meeting"
        with conn.transaction():
            store.finish_llm_run(conn, run.run_id, replace(result.outcome, status="failed",
                                                           detail=why))  # fmt: skip
        tally.add("failed", accession, why)
        return

    def finish(outcome: Outcome) -> int:
        store.finish_llm_run(conn, run.run_id, outcome)
        return run.run_id

    if not result.retry:
        _finish(conn, spec, filing, context, text, result.outcome, finish, tally)
        return
    batch_final = replace(result.outcome, detail=f"{result.outcome.detail}; retried directly")
    started = _now()
    outcome = run_params(client, spec.params(settings, text, context))

    def supersede(direct: Outcome) -> int:
        store.finish_llm_run(conn, run.run_id, batch_final)
        return _record(conn, spec, filing.filing_id, settings, direct, started)

    _finish(conn, spec, filing, context, text, outcome, supersede, tally)


def _collect(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    settings: LlmSettings,
    spec: StageSpec,
    text_dir: Path,
    tally: Tally,
) -> None:
    runs_by_batch = groupby(store.submitted_runs(conn, spec.kind), key=lambda r: r.batch_id)
    for batch_id, group in runs_by_batch:
        runs = list(group)
        try:
            if batch_status(client, batch_id) != "ended":
                tally.counts["waiting"] += len(runs)
                continue
            results = batch_outcomes(client, batch_id, [r.filing.accession for r in runs])
        except _API_ERRORS as error:
            tally.counts["waiting"] += len(runs)
            tally.errors.append(f"batch {batch_id}: {type(error).__name__}")
            continue
        for run in runs:
            _collect_one(
                conn, client, settings, spec, text_dir, run, results[run.filing.accession], tally
            )


def run(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    settings: LlmSettings,
    text_dir: Path,
    spec: StageSpec,
    *,
    mode: Mode,
    limit: int | None = None,
    accession: str | None = None,
) -> Tally:
    """Run one LLM stage in direct, submit, or collect mode.

    Args:
        conn: Connection with write access, in autocommit mode outside tests.
        client: Anthropic client.
        settings: Model settings.
        text_dir: Directory of ``{accession}.txt`` files from the fetch stage.
        spec: The stage's hooks.
        mode: ``direct`` calls now; ``submit`` sends one batch; ``collect``
            applies ended batches.
        limit: At most this many filings with text (direct and submit).
        accession: Only this filing (direct).

    Returns:
        The counts and failure messages.
    """
    tally = Tally()
    if mode == "collect":
        _collect(conn, client, settings, spec, text_dir, tally)
        return tally
    ready = _ready(conn, spec, settings, text_dir, tally, limit, accession)
    if mode == "submit":
        _submit(conn, client, settings, spec, ready, tally)
    else:
        for item in ready:
            _direct(conn, client, settings, spec, item, tally)
    return tally
