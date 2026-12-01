"""Procedures stage: read each published proxy's vote-counting passages (BR-45).

For every published, non-withdrawn item it records how abstentions, broker
non-votes and withheld votes are counted (Schedule 14A Item 21(b)), and for the
meeting the Rule 14a-8 proposal deadline the proxy states (Form 8-K Item
5.07(d)'s 60-day limit). Every recorded effect carries a quote verified against
the proxy. A read with any problem is kept with its failing checks and writes
nothing, except that a read whose only problem is the deadline keeps its items
and leaves the deadline unknown. The proxy's stage never changes, so a
published proxy stays published.
The direct, submit and collect loop is shared (``llm_stage``).
"""

import argparse
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

import anthropic
import psycopg

from openboardroom.companies import SubParsers
from openboardroom.config import (
    ConfigError,
    cache_dir_from_env,
    database_url_from_env,
    extract_settings_from_env,
)
from openboardroom.extract import store
from openboardroom.extract.checks import CheckResult
from openboardroom.extract.llm import LlmSettings, procedures_request_params
from openboardroom.extract.spec import PROCEDURES_PROMPT_VERSION
from openboardroom.pipeline import llm_stage
from openboardroom.pipeline.llm_stage import Mode, Tally
from openboardroom.procedures.checks import PARTS, deadline_only, problems, withheld_applies
from openboardroom.procedures.passages import select_passages
from openboardroom.procedures.tables import vote_tables


@dataclass(frozen=True)
class Proxy:
    """A published proxy whose items need a procedures read."""

    filing_id: int
    accession: str


@dataclass(frozen=True)
class ProceduresResult:
    """What one procedures run did.

    Attributes:
        read: Proxies whose read passed every check and was stored.
        in_review: Proxies whose read failed a check or was refused; nothing stored.
        failed: Proxies whose call failed or whose text is missing.
        submitted: Proxies sent in a batch (``submit``).
        waiting: Proxies whose batch hasn't ended or couldn't be read (``collect``).
        errors: One message per failure, capped proxy, or unreadable batch.
    """

    read: int = 0
    in_review: int = 0
    failed: int = 0
    submitted: int = 0
    waiting: int = 0
    errors: list[str] = field(default_factory=lambda: [])


_PUBLISHED = """
    f.form = 'DEF 14A' and exists (
        select 1 from meetings m join ballot_items bi on bi.meeting_id = m.id
        where m.proxy_filing_id = f.id and bi.published_at is not null
          and bi.status <> 'withdrawn')
"""


def pending(conn: psycopg.Connection, accession: str | None) -> list[Proxy]:
    """Published proxies with no submitted, refused or stored read at this prompt version.

    A failed call stays pending, under the shared billed-failure cap.
    """
    rows = conn.execute(
        f"select f.id, f.accession from filings f where {_PUBLISHED} "  # noqa: S608
        "and (%(acc)s::text is null or f.accession = %(acc)s) "
        "and not exists (select 1 from extraction_runs r where r.filing_id = f.id "
        "  and r.kind = 'procedures' and r.prompt_version = %(v)s and r.status <> 'failed') "
        "order by f.filed_at, f.id",
        {"acc": accession, "v": PROCEDURES_PROMPT_VERSION},
    ).fetchall()
    return [Proxy(i, a) for i, a in rows]


def _relink(conn: psycopg.Connection, accession: str) -> Proxy | None:
    row = conn.execute(
        f"select f.id, f.accession from filings f where {_PUBLISHED} and f.accession = %s",  # noqa: S608
        (accession,),
    ).fetchone()
    return Proxy(row[0], row[1]) if row else None


def _items(conn: psycopg.Connection, proxy: Proxy) -> list[dict[str, object]]:
    """The proxy's published, non-withdrawn items, with their ids for writing."""
    rows = conn.execute(
        "select bi.id, bi.number, bi.title, bi.category, bi.vote_base from ballot_items bi "
        "join meetings m on m.id = bi.meeting_id where m.proxy_filing_id = %s "
        "and bi.published_at is not null and bi.status <> 'withdrawn' order by bi.id",
        (proxy.filing_id,),
    ).fetchall()
    return [
        {"id": i, "number": n, "title": t, "category": c, "vote_base": v} for i, n, t, c, v in rows
    ]


@dataclass(frozen=True)
class _Context:
    """A proxy's items, and its vote tables rebuilt from the raw HTML ("" without one)."""

    items: list[dict[str, object]]
    tables: str


def _tables(raw_dir: Path | None, accession: str) -> str:
    path = raw_dir / f"{accession}.htm" if raw_dir is not None else None
    return vote_tables(path.read_bytes()) if path is not None and path.is_file() else ""


def _source(text: str, context: _Context) -> str:
    """What quotes are checked against: the proxy's text and its rebuilt table rows."""
    return f"{text}\n{context.tables}" if context.tables else text


def _params(settings: LlmSettings, text: str, context: _Context) -> dict[str, object]:
    sent = [{k: v for k, v in item.items() if k != "id"} for item in context.items]
    return procedures_request_params(settings, select_passages(text), sent, context.tables)


def _checks(found: list[str]) -> list[CheckResult]:
    """Sort a read's problems into the schema, quotes, and consistency checks."""
    groups: dict[str, list[str]] = {"schema": [], "quotes": [], "consistency": []}
    for problem in found:
        if not problem.startswith(("item ", "proposal_deadline")):
            groups["schema"].append(problem)
        elif "not found" in problem:
            groups["quotes"].append(problem)
        else:
            groups["consistency"].append(problem)
    return [
        CheckResult(cast(Any, name), not items, "; ".join(items) or None)
        for name, items in groups.items()
    ]


def _write(
    conn: psycopg.Connection, proxy: Proxy, items: list[dict[str, object]],
    read: dict[str, Any], run_id: int, *, keep_deadline: bool = False,
) -> None:  # fmt: skip
    """Store a checked read; with ``keep_deadline``, leave the meeting's deadline as it is."""
    by_number = {str(item["number"]): item for item in items}
    for entry in read["items"]:
        item = by_number[f"{entry['number']}{entry['part']}"]
        values: list[object] = [item["id"], run_id]
        for part in PARTS:
            treatment = entry[part]
            # An answer for a part that doesn't apply is neither checked nor stored.
            if treatment is None or (part == "withheld" and not withheld_applies(item)):
                values += [None, None]
            else:
                values += [treatment["effect"], treatment["quote"] or None]
        conn.execute(
            "insert into item_vote_procedures (ballot_item_id, extraction_run_id, "
            "abstentions_effect, abstentions_quote, broker_non_votes_effect, "
            "broker_non_votes_quote, withheld_effect, withheld_quote) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s) on conflict (ballot_item_id) do update set "
            "extraction_run_id = excluded.extraction_run_id, "
            "abstentions_effect = excluded.abstentions_effect, "
            "abstentions_quote = excluded.abstentions_quote, "
            "broker_non_votes_effect = excluded.broker_non_votes_effect, "
            "broker_non_votes_quote = excluded.broker_non_votes_quote, "
            "withheld_effect = excluded.withheld_effect, withheld_quote = excluded.withheld_quote",
            values,
        )
    if keep_deadline:
        # A deadline that failed its check never replaces a stored, verified one.
        return
    deadline = read["proposal_deadline"]
    conn.execute(
        "update meetings set proposal_deadline = %s, proposal_deadline_quote = %s "
        "where proxy_filing_id = %s",
        (deadline and deadline["date"], deadline and deadline["quote"], proxy.filing_id),
    )


def _apply(
    conn: psycopg.Connection,
    proxy: Proxy,
    context: _Context,
    text: str,
    output: dict[str, Any],
    run_id: int,
    tally: Tally,
) -> None:
    items = context.items
    rows = context.tables.splitlines()
    found = problems(output, _source(text, context), items, rows)
    if deadline_only(found):
        # Every item verified; only the deadline failed (often a date stated in a
        # sentence of its own). Store the items; the deadline stays unknown, so
        # the frequency check falls back to 150 days (final review).
        store.insert_check_results(conn, run_id, _checks(found))
        _write(conn, proxy, items, output, run_id, keep_deadline=True)
        tally.add("read", proxy.accession)
        return
    if found:
        store.insert_check_results(conn, run_id, _checks(found))
        tally.add("in_review", proxy.accession, "; ".join(found))
        return
    store.insert_check_results(conn, run_id, _checks([]))
    _write(conn, proxy, items, output, run_id)
    tally.add("read", proxy.accession)


def _spec(raw_dir: Path | None) -> llm_stage.StageSpec:
    def prepare(conn: psycopg.Connection, proxy: Proxy) -> _Context:
        return _Context(_items(conn, proxy), _tables(raw_dir, proxy.accession))

    return replace(SPEC, prepare=prepare)


SPEC = llm_stage.StageSpec(
    name="procedures",
    kind="procedures",
    prompt_version=PROCEDURES_PROMPT_VERSION,
    pending=pending,
    relink=_relink,
    prepare=lambda conn, proxy: _Context(_items(conn, proxy), ""),
    params=_params,
    apply=_apply,
    refuse_stage=None,
)


def run(
    conn: psycopg.Connection,
    client: anthropic.Anthropic,
    settings: LlmSettings,
    text_dir: Path,
    *,
    mode: Mode,
    limit: int | None = None,
    accession: str | None = None,
    raw_dir: Path | None = None,
) -> ProceduresResult:
    """Read published proxies' voting procedures.

    Args:
        conn: Connection with write access, in autocommit mode outside tests.
        client: Anthropic client.
        settings: Model settings (``OBR_EXTRACT_MODEL`` and ``OBR_EXTRACT_EFFORT``).
        text_dir: Directory of ``{accession}.txt`` files from the fetch stage.
        mode: ``direct`` calls now; ``submit`` sends a batch; ``collect``
            applies ended batches.
        limit: At most this many proxies with text (direct and submit).
        accession: Only this proxy (direct).
        raw_dir: Directory of ``{accession}.htm`` raw filings, for the vote
            tables; without it, none are sent.

    Returns:
        Counts and failure messages.
    """
    tally = llm_stage.run(
        conn, client, settings, text_dir, _spec(raw_dir), mode=mode, limit=limit,
        accession=accession,
    )  # fmt: skip
    names = ("read", "in_review", "failed", "submitted", "waiting")
    return ProceduresResult(**{n: tally.counts[n] for n in names}, errors=tally.errors)


def recheck(
    conn: psycopg.Connection, text_dir: Path, raw_dir: Path | None = None
) -> ProceduresResult:
    """Re-run the checks on stored reads that went to review, without a call.

    After a fix to the checks, a read that went to review may now pass. Each
    published proxy whose latest procedures run at this prompt version has a
    read, failed a check and stored nothing is checked again as the stage would
    check it. The run's detail keeps the earlier failures. Refused runs (no
    read) and reads already stored are left alone.

    Args:
        conn: Connection with write access, in autocommit mode outside tests.
        text_dir: Directory of ``{accession}.txt`` files from the fetch stage.
        raw_dir: Directory of raw filings, for the vote tables.

    Returns:
        Counts and failure messages.
    """
    tally = Tally()
    runs = conn.execute(
        """
        select r.id, r.output, f.accession from extraction_runs r
        join filings f on f.id = r.filing_id
        where r.kind = 'procedures' and r.prompt_version = %s and r.status = 'succeeded'
          and r.output is not null
          and r.id = (select max(r2.id) from extraction_runs r2
                      where r2.filing_id = r.filing_id and r2.kind = 'procedures')
          and exists (select 1 from check_results c where c.extraction_run_id = r.id
                      and not c.passed)
          and not exists (select 1 from item_vote_procedures p where p.extraction_run_id = r.id)
        order by r.id
        """,
        (PROCEDURES_PROMPT_VERSION,),
    ).fetchall()
    for run_id, output, accession in runs:
        proxy = _relink(conn, accession)
        text = llm_stage.read_text(text_dir, accession)
        if proxy is None or text is None:
            tally.add("failed", accession, "text file missing" if text is None else "not published")
            continue
        context = _Context(_items(conn, proxy), _tables(raw_dir, accession))
        with conn.transaction():
            earlier = conn.execute(
                "select string_agg(check_name || ': ' || coalesce(detail, ''), '; ' "
                "order by check_name) from check_results "
                "where extraction_run_id = %s and not passed",
                (run_id,),
            ).fetchone()
            conn.execute("delete from check_results where extraction_run_id = %s", (run_id,))
            # The first recheck records why the read was in review.
            conn.execute(
                "update extraction_runs set detail = %s where id = %s "
                "and (detail is null or detail not like 'rechecked;%%')",
                (f"rechecked; earlier: {earlier[0] if earlier else None}", run_id),
            )
            _apply(conn, proxy, context, text, output, run_id, tally)
    names = ("read", "in_review", "failed", "submitted", "waiting")
    return ProceduresResult(**{n: tally.counts[n] for n in names}, errors=tally.errors)


def _run(args: argparse.Namespace) -> int:
    if (args.collect or args.recheck) and (args.limit is not None or args.filing is not None):
        args.parser.error("--collect and --recheck take no --limit or --filing")
    if args.submit and args.filing is not None:
        args.parser.error("--filing works only in direct mode, not with --submit")
    mode: Mode = "collect" if args.collect else "submit" if args.submit else "direct"
    try:
        if args.recheck:
            with psycopg.connect(database_url_from_env(), autocommit=True) as conn:
                cache = cache_dir_from_env()
                result = recheck(conn, cache / "text", cache / "raw")
            return _print(result)
        settings = extract_settings_from_env()
        cache = cache_dir_from_env()
        # Autocommit: each proxy's writes commit on their own.
        with psycopg.connect(database_url_from_env(), autocommit=True) as conn:
            # The SDK reads ANTHROPIC_API_KEY itself; this code never touches it.
            result = run(
                conn, anthropic.Anthropic(), settings, cache / "text", mode=mode,
                limit=args.limit, accession=args.filing, raw_dir=cache / "raw",
            )  # fmt: skip
    except ConfigError as error:
        print(f"procedures: {error}", file=sys.stderr)
        return 1
    return _print(result)


def _print(result: ProceduresResult) -> int:
    for error in result.errors:
        print(f"procedures failed: {error}", file=sys.stderr)
    print(
        f"procedures: {result.read} read, {result.in_review} in review, {result.failed} failed, "
        f"{result.submitted} submitted, {result.waiting} waiting"
    )
    return 1 if result.failed or result.errors else 0


def _positive(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return value


def register(subparsers: SubParsers) -> None:
    """Add the `procedures` command to the `obr` parser.

    Args:
        subparsers: The object returned by the top-level `add_subparsers`.
    """
    parser = subparsers.add_parser(
        "procedures",
        help="Read published proxies' vote-counting rules and proposal deadline with Claude.",
        description=(
            "With no mode flag, read proxies now with direct calls. "
            "--submit sends them as one message batch; --collect applies ended batches; "
            "--recheck checks the stored reads in review again, without a call."
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--submit", action="store_true", help="send proxies as one batch")
    mode.add_argument("--collect", action="store_true", help="apply the results of ended batches")
    mode.add_argument(
        "--recheck", action="store_true", help="check stored reads in review again (no API call)"
    )
    parser.add_argument("--limit", type=_positive, help="at most this many proxies")
    parser.add_argument("--filing", metavar="ACCESSION", help="only this proxy (direct mode)")
    parser.set_defaults(func=_run, parser=parser)
