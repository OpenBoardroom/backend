"""Supplements stage: read each fetched DEFA14A for ballot changes (spec §6.3 item 3, §7.1).

Withdrawals and recommendation changes apply at once when their quote
verifies; other changes wait for a reviewer as pending changes. The direct,
submit, and collect loop is shared with other LLM stages (``llm_stage``).
"""

import argparse
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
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
from openboardroom.extract import supplement as supp
from openboardroom.extract.checks import CheckResult
from openboardroom.extract.llm import LlmSettings, supplement_request_params
from openboardroom.extract.spec import SUPPLEMENT_PROMPT_VERSION
from openboardroom.extract.supplement import Supplement
from openboardroom.pipeline import llm_stage
from openboardroom.pipeline.llm_stage import Mode, SetAside, Tally


@dataclass(frozen=True)
class SupplementResult:
    """What one supplements run did.

    Attributes:
        checked: Supplements whose changes were written (or that changed nothing).
        in_review: Supplements sent to review: a change failed its checks, or
            the model refused.
        out_of_scope: Supplements no meeting links to.
        failed: Supplements left ``fetched``: the call failed or the text is missing.
        submitted: Supplements sent in a batch (``submit``).
        waiting: Supplements whose batch hasn't ended or couldn't be read (``collect``).
        applied: Automatic changes recorded as applied.
        pending: Changes waiting for a reviewer.
        errors: One message per failure, capped supplement, or unreadable batch.
    """

    checked: int = 0
    in_review: int = 0
    out_of_scope: int = 0
    failed: int = 0
    submitted: int = 0
    waiting: int = 0
    applied: int = 0
    pending: int = 0
    errors: list[str] = field(default_factory=lambda: [])


def _checks(found: list[str]) -> list[CheckResult]:
    """Sort a supplement's problems into the schema, quotes, and consistency checks."""
    groups: dict[str, list[str]] = {"schema": [], "quotes": [], "consistency": []}
    for problem in found:
        name = (
            "schema"
            if not problem.startswith("change ")
            else "quotes"
            if "source_quote" in problem
            else "consistency"
        )
        groups[name].append(problem)
    return [
        CheckResult(cast(Any, name), not items, "; ".join(items) or None)
        for name, items in groups.items()
    ]


def _prepare(
    conn: psycopg.Connection, supplement: Supplement
) -> list[dict[str, object]] | SetAside:
    if supplement.meeting_id is None:
        return SetAside()
    return supp.meeting_items(conn, supplement.meeting_id)


def _params(settings: LlmSettings, text: str, items: list[dict[str, object]]) -> dict[str, object]:
    return supplement_request_params(settings, text, items)


def _apply(
    conn: psycopg.Connection,
    supplement: Supplement,
    items: list[dict[str, object]],
    text: str,
    output: dict[str, Any],
    run_id: int,
    tally: Tally,
) -> None:
    found = supp.problems(output, text, items)
    if found:
        store.insert_check_results(conn, run_id, _checks(found))
        store.set_stage(conn, supplement.filing_id, "in_review")
        tally.add("in_review", supplement.accession)
        return
    counts = supp.write_changes(conn, supplement, run_id, output["changes"], datetime.now(UTC))
    store.set_stage(conn, supplement.filing_id, "checked")
    tally.counts["applied"] += counts.applied
    tally.counts["pending"] += counts.pending
    tally.add("checked", supplement.accession)


SPEC = llm_stage.StageSpec(
    name="supplements",
    kind="supplement",
    prompt_version=SUPPLEMENT_PROMPT_VERSION,
    pending=lambda conn, accession: supp.pending_supplements(conn, None, accession),
    relink=supp.linked,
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
) -> SupplementResult:
    """Process fetched supplements.

    Args:
        conn: Connection with write access, in autocommit mode outside tests.
        client: Anthropic client.
        settings: Model settings (``OBR_EXTRACT_MODEL`` and ``OBR_EXTRACT_EFFORT``).
        text_dir: Directory of ``{accession}.txt`` files from the fetch stage.
        mode: ``direct`` calls now; ``submit`` sends a batch; ``collect``
            applies ended batches.
        limit: At most this many supplements with text (direct and submit).
        accession: Only this supplement (direct).

    Returns:
        Counts and failure messages.
    """
    tally = llm_stage.run(
        conn, client, settings, text_dir, SPEC, mode=mode, limit=limit, accession=accession
    )
    names = ("checked", "in_review", "out_of_scope", "failed", "submitted", "waiting",
             "applied", "pending")  # fmt: skip
    return SupplementResult(**{n: tally.counts[n] for n in names}, errors=tally.errors)


def _run(args: argparse.Namespace) -> int:
    if args.collect and (args.limit is not None or args.filing is not None):
        args.parser.error("--collect takes no --limit or --filing")
    if args.submit and args.filing is not None:
        args.parser.error("--filing works only in direct mode, not with --submit")
    mode: Mode = "collect" if args.collect else "submit" if args.submit else "direct"
    try:
        settings = extract_settings_from_env()
        text_dir = cache_dir_from_env() / "text"
        # Autocommit: each supplement's writes commit on their own.
        with psycopg.connect(database_url_from_env(), autocommit=True) as conn:
            # The SDK reads ANTHROPIC_API_KEY itself; this code never touches it.
            result = run(
                conn, anthropic.Anthropic(), settings, text_dir, mode=mode,
                limit=args.limit, accession=args.filing,
            )  # fmt: skip
    except ConfigError as error:
        print(f"supplements: {error}", file=sys.stderr)
        return 1
    for error in result.errors:
        print(f"supplements failed: {error}", file=sys.stderr)
    print(
        f"supplements: {result.checked} checked, {result.in_review} in review, "
        f"{result.out_of_scope} out of scope, {result.failed} failed, "
        f"{result.submitted} submitted, {result.waiting} waiting; "
        f"{result.applied} changes applied, {result.pending} pending"
    )
    return 1 if result.failed or result.errors else 0


def _positive(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return value


def register(subparsers: SubParsers) -> None:
    """Add the `supplements` command to the `obr` parser.

    Args:
        subparsers: The object returned by the top-level `add_subparsers`.
    """
    parser = subparsers.add_parser(
        "supplements",
        help="Read fetched proxy supplements (DEFA14A) for ballot changes with Claude.",
        description=(
            "With no mode flag, read supplements now with direct calls. "
            "--submit sends them as one message batch; --collect applies ended batches."
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--submit", action="store_true", help="send supplements as one batch")
    mode.add_argument("--collect", action="store_true", help="apply the results of ended batches")
    parser.add_argument("--limit", type=_positive, help="at most this many supplements")
    parser.add_argument("--filing", metavar="ACCESSION", help="only this supplement (direct mode)")
    parser.set_defaults(func=_run, parser=parser)
