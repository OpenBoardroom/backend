"""Reconcile stage: read each fetched 8-K's Item 5.07 results and match them (spec §6.5).

One Claude call per 8-K reads the counts and stated outcomes; every count must
appear verbatim in the 8-K. The results link to the stored meeting on the date
the 8-K states, match the stored items and nominees, and are written for
publication once the 8-K is ``reconciled``. Anything that doesn't line up
sends the 8-K to review. The direct, submit, and collect loop is shared with
other LLM stages (``llm_stage``).
"""

import argparse
import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import anthropic
import psycopg

from openboardroom.companies import SubParsers
from openboardroom.config import (
    ConfigError,
    cache_dir_from_env,
    database_url_from_env,
    extract_settings_from_env,
)
from openboardroom.extract import store as extract_store
from openboardroom.extract.checks import CheckResult, iso_date
from openboardroom.extract.llm import LlmSettings, results_request_params
from openboardroom.extract.spec import RESULTS_PROMPT_VERSION
from openboardroom.pipeline import llm_stage
from openboardroom.pipeline.llm_stage import Mode, SetAside, Tally
from openboardroom.reconcile import results
from openboardroom.reconcile import store as rstore
from openboardroom.reconcile.store import EightK, MeetingItems


@dataclass(frozen=True)
class ReconcileResult:
    """What one reconcile run did.

    Attributes:
        reconciled: 8-Ks whose results matched and were written.
        in_review: 8-Ks sent to review: a count or quote failed, the results
            didn't match the stored items, or the model refused.
        out_of_scope: 8-Ks for no stored meeting.
        failed: 8-Ks left ``fetched``: the call failed or the text is missing.
        submitted: 8-Ks sent in a batch (``submit``).
        waiting: 8-Ks whose batch hasn't ended or couldn't be read (``collect``).
        results: Result rows written.
        errors: One message per failure, capped 8-K, or unreadable batch.
    """

    reconciled: int = 0
    in_review: int = 0
    out_of_scope: int = 0
    failed: int = 0
    submitted: int = 0
    waiting: int = 0
    results: int = 0
    errors: list[str] = field(default_factory=lambda: [])


@dataclass(frozen=True)
class Report:
    """A season's reconciliation rate (spec §9; the target is above 98%).

    Attributes:
        items: Published, active ballot items at meetings held that year, up to today.
        reconciled: Those with an outcome (stated or computed) from a reconciled
            8-K, and director elections whose every nominee has counts from one.
        rate: ``reconciled / items``, or 0 when there are no items.
    """

    items: int
    reconciled: int
    rate: float


def _prepare(conn: psycopg.Connection, eight_k: EightK) -> MeetingItems | SetAside:
    # A recent meeting means there is one on or before the 8-K to send its items.
    meeting_id = (
        rstore.latest_meeting_before(conn, eight_k.company_id, eight_k.filed_at)
        if eight_k.has_recent_meeting
        else None
    )
    if meeting_id is None:
        return SetAside(f"no stored meeting in the {rstore.RECENT_DAYS} days before this 8-K")
    return rstore.items_for(conn, meeting_id)


def _params(settings: LlmSettings, text: str, meeting: MeetingItems) -> dict[str, object]:
    return results_request_params(settings, text, rstore.prompt_items(meeting))


def _check_name(problem: str) -> str:
    if "quote" in problem:
        return "quotes"
    if "is not in the 8-K" in problem:
        return "count"
    return "schema"


def _to_review(
    conn: psycopg.Connection,
    eight_k: EightK,
    run_id: int,
    found: list[str],
    check: str | None,
    tally: Tally,
) -> None:
    groups: dict[str, list[str]] = {}
    for problem in found:
        groups.setdefault(check or _check_name(problem), []).append(problem)
    extract_store.insert_check_results(
        conn,
        run_id,
        [CheckResult(name, False, "; ".join(items)) for name, items in groups.items()],  # type: ignore[arg-type]
    )
    extract_store.set_stage(conn, eight_k.filing_id, "in_review")
    tally.add("in_review", eight_k.accession)


def _apply(
    conn: psycopg.Connection,
    eight_k: EightK,
    sent: MeetingItems,
    text: str,
    output: dict[str, Any],
    run_id: int,
    tally: Tally,
) -> None:
    found = results.problems(output, text)
    if found:
        _to_review(conn, eight_k, run_id, found, None, tally)
        return
    day = iso_date(output["meeting_date"])
    meeting_id = rstore.meeting_for(conn, eight_k.company_id, day) if day else None
    if meeting_id is None:
        # Appended: a recheck's record of earlier failures stays.
        conn.execute(
            "update extraction_runs set detail = concat_ws('; ', detail, %s::text) where id = %s",
            (f"no stored meeting on {output['meeting_date']}, the date the 8-K states", run_id),
        )
        extract_store.set_stage(conn, eight_k.filing_id, "out_of_scope")
        tally.add("out_of_scope", eight_k.accession)
        return
    meeting = sent if meeting_id == sent.meeting_id else rstore.items_for(conn, meeting_id)
    matched = rstore.match(output, meeting)
    # A second 8-K for the meeting (an amendment, say) needs a person to choose.
    found = matched.problems + rstore.stored_elsewhere(conn, eight_k.filing_id, matched.rows)
    if found:
        _to_review(conn, eight_k, run_id, found, "consistency", tally)
        return
    tally.counts["results"] += rstore.write_results(conn, eight_k.filing_id, run_id, matched.rows)
    extract_store.set_stage(conn, eight_k.filing_id, "reconciled")
    tally.add("reconciled", eight_k.accession)


def _relink(conn: psycopg.Connection, accession: str) -> EightK | None:
    found = rstore.pending_8ks(conn, accession=accession, include_submitted=True)
    return found[0] if found else None


SPEC = llm_stage.StageSpec(
    name="reconcile",
    kind="reconcile",
    prompt_version=RESULTS_PROMPT_VERSION,
    pending=lambda conn, accession: rstore.pending_8ks(conn, accession=accession),
    relink=_relink,
    prepare=_prepare,
    params=_params,
    apply=_apply,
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
) -> ReconcileResult:
    """Reconcile fetched 8-Ks.

    Args:
        conn: Connection with write access, in autocommit mode outside tests.
        client: Anthropic client.
        settings: Model settings (``OBR_EXTRACT_MODEL`` and ``OBR_EXTRACT_EFFORT``).
        text_dir: Directory of ``{accession}.txt`` files from the fetch stage.
        mode: ``direct`` calls now; ``submit`` sends a batch; ``collect``
            applies ended batches.
        limit: At most this many 8-Ks with text (direct and submit).
        accession: Only this 8-K (direct).

    Returns:
        Counts and failure messages.
    """
    tally = llm_stage.run(
        conn, client, settings, text_dir, SPEC, mode=mode, limit=limit, accession=accession
    )
    names = ("reconciled", "in_review", "out_of_scope", "failed", "submitted", "waiting",
             "results")  # fmt: skip
    return ReconcileResult(**{n: tally.counts[n] for n in names}, errors=tally.errors)


def recheck(conn: psycopg.Connection, text_dir: Path) -> ReconcileResult:
    """Re-run the checks on the stored reads of 8-Ks in review, without a call.

    After a fix to the checks or to name matching, a read that went to review
    may now pass. Each 8-K in review whose latest reconcile run has a read is
    checked again as the stage would check it: it is reconciled, set out of
    scope, or stays in review with fresh check results. The run's detail keeps
    the earlier failures. Refused runs (no read) are left alone.

    Args:
        conn: Connection with write access, in autocommit mode outside tests.
        text_dir: Directory of ``{accession}.txt`` files from the fetch stage.

    Returns:
        Counts and failure messages.
    """
    tally = Tally()
    for eight_k in rstore.pending_8ks(conn, stage="in_review"):
        run = conn.execute(
            "select id, output from extraction_runs where filing_id = %s and kind = 'reconcile' "
            "order by id desc limit 1",
            (eight_k.filing_id,),
        ).fetchone()
        if run is None or run[1] is None:
            continue
        text = llm_stage.read_text(text_dir, eight_k.accession)
        if text is None:
            tally.add("failed", eight_k.accession, "text file missing")
            continue
        context = _prepare(conn, eight_k)
        if isinstance(context, SetAside):
            tally.add("failed", eight_k.accession, context.reason)
            continue
        run_id, output = run
        with conn.transaction():
            # Lock the 8-K, and skip it if a reviewer moved it meanwhile.
            locked = conn.execute(
                "select stage from filings where id = %s for update", (eight_k.filing_id,)
            ).fetchone()
            if locked is None or locked[0] != "in_review":
                continue
            earlier = conn.execute(
                "select string_agg(check_name || ': ' || coalesce(detail, ''), '; ' "
                "order by check_name) from check_results "
                "where extraction_run_id = %s and not passed",
                (run_id,),
            ).fetchone()
            conn.execute("delete from check_results where extraction_run_id = %s", (run_id,))
            # The first recheck records why the 8-K was in review; a later one
            # keeps that record rather than its own earlier results.
            conn.execute(
                "update extraction_runs set detail = %s where id = %s "
                "and (detail is null or detail not like 'rechecked;%%')",
                (f"rechecked; earlier: {earlier[0] if earlier else None}", run_id),
            )
            _apply(conn, eight_k, context, text, output, run_id, tally)
    names = ("reconciled", "in_review", "out_of_scope", "failed", "results")
    return ReconcileResult(**{n: tally.counts[n] for n in names}, errors=tally.errors)


def report(conn: psycopg.Connection, season: int, *, today: date | None = None) -> Report:
    """The share of a season's published items whose results reconciled.

    Only meetings already held count: a meeting later in the year has no
    results yet.

    Args:
        conn: Database connection.
        season: The calendar year the meetings were held in.
        today: Meetings after this day are left out; today when None.

    Returns:
        The counts and the rate.
    """
    row = conn.execute(
        """
        select count(*),
               count(*) filter (where exists (
                   select 1 from vote_results vr
                   join filings s on s.id = vr.source_filing_id
                   where vr.ballot_item_id = bi.id and vr.nominee_id is null
                     and s.stage = 'reconciled'
                     and (vr.outcome is not null or vr.computed_outcome is not null)
               ) or (
                   -- An election reconciles by its nominees: each has counts
                   -- from a reconciled 8-K (a plurality has no item outcome).
                   exists (select 1 from nominees n where n.ballot_item_id = bi.id)
                   and not exists (
                       select 1 from nominees n where n.ballot_item_id = bi.id
                       and not exists (
                           select 1 from vote_results vr
                           join filings s on s.id = vr.source_filing_id
                           where vr.nominee_id = n.id and s.stage = 'reconciled'
                             and (vr.votes_for is not null or vr.votes_withheld is not null)
                       )
                   )
               ))
        from ballot_items bi
        join meetings m on m.id = bi.meeting_id
        where bi.published_at is not null and bi.status = 'active'
          and m.meeting_date >= %s and m.meeting_date < %s and m.meeting_date <= %s
        """,
        (date(season, 1, 1), date(season + 1, 1, 1), today or datetime.now(UTC).date()),
    ).fetchone()
    items, reconciled = row if row else (0, 0)
    return Report(items, reconciled, reconciled / items if items else 0.0)


def _run(args: argparse.Namespace) -> int:
    if args.report and (args.collect or args.submit or args.filing or args.limit):
        args.parser.error("--report takes only --season")
    if args.recheck and (args.filing or args.limit):
        args.parser.error("--recheck takes no --limit or --filing")
    if args.collect and (args.limit is not None or args.filing is not None):
        args.parser.error("--collect takes no --limit or --filing")
    if args.submit and args.filing is not None:
        args.parser.error("--filing works only in direct mode, not with --submit")
    try:
        if args.report:
            with psycopg.connect(database_url_from_env()) as conn:
                found = report(conn, args.season)
            print(
                f"{args.season} season: {found.reconciled} of {found.items} items "
                f"reconciled ({found.rate:.1%})"
            )
            return 0
        if args.recheck:
            # No call: the API key isn't needed.
            with psycopg.connect(database_url_from_env(), autocommit=True) as conn:
                result = recheck(conn, cache_dir_from_env() / "text")
            return _print(result)
        mode: Mode = "collect" if args.collect else "submit" if args.submit else "direct"
        settings = extract_settings_from_env()
        text_dir = cache_dir_from_env() / "text"
        # Autocommit: each 8-K's writes commit on their own.
        with psycopg.connect(database_url_from_env(), autocommit=True) as conn:
            # The SDK reads ANTHROPIC_API_KEY itself; this code never touches it.
            result = run(
                conn, anthropic.Anthropic(), settings, text_dir, mode=mode,
                limit=args.limit, accession=args.filing,
            )  # fmt: skip
    except ConfigError as error:
        print(f"reconcile: {error}", file=sys.stderr)
        return 1
    return _print(result)


def _print(result: ReconcileResult) -> int:
    for error in result.errors:
        print(f"reconcile failed: {error}", file=sys.stderr)
    print(
        f"reconcile: {result.reconciled} reconciled, {result.in_review} in review, "
        f"{result.out_of_scope} out of scope, {result.failed} failed, "
        f"{result.submitted} submitted, {result.waiting} waiting; {result.results} results"
    )
    return 1 if result.failed or result.errors else 0


def _positive(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return value


def register(subparsers: SubParsers) -> None:
    """Add the `reconcile` command to the `obr` parser.

    Args:
        subparsers: The object returned by the top-level `add_subparsers`.
    """
    parser = subparsers.add_parser(
        "reconcile",
        help="Read fetched 8-K vote results with Claude and match them to ballot items.",
        description=(
            "With no mode flag, read 8-Ks now with direct calls. --submit sends them as one "
            "message batch; --collect applies ended batches; --recheck checks the stored "
            "reads of 8-Ks in review again, without a call; --report prints the season's "
            "reconciliation rate."
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--submit", action="store_true", help="send 8-Ks as one batch")
    mode.add_argument("--collect", action="store_true", help="apply the results of ended batches")
    mode.add_argument(
        "--report", action="store_true", help="print the season's reconciliation rate"
    )
    mode.add_argument(
        "--recheck",
        action="store_true",
        help="check the stored reads of 8-Ks in review again (no API call)",
    )
    parser.add_argument("--limit", type=_positive, help="at most this many 8-Ks")
    parser.add_argument("--filing", metavar="ACCESSION", help="only this 8-K (direct mode)")
    parser.add_argument(
        "--season", type=int, default=datetime.now(UTC).year, help="the season for --report"
    )
    parser.set_defaults(func=_run, parser=parser)
