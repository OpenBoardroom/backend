"""The 11 vote-disclosure checks, in two tiers (BR-35).

Spec: 2026-11-30-vote-disclosure-checks-design.md.

Each check turns stored data into an outcome (``meets``, ``misses``,
``not_applicable``, ``unclear``) and evidence from fixed templates with only
facts filled in, so every company gets the same words. A ``misses`` or
``unclear`` result waits for a person; nothing here judges a company.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

import psycopg

from openboardroom.quality.calendar import business_days_after
from openboardroom.quality.scope import (
    LINK_DAYS,
    Item,
    Meeting,
    ResultsFiling,
    first_results_filing,
)

Outcome = Literal["meets", "misses", "not_applicable", "unclear"]
Tier = Literal["required", "practice"]
Subject = Literal["meeting", "item", "filing", "proxy"]

# Words no evidence may use: findings state facts, never judgments.
BANNED_WORDS = ("violation", "failed to", "non-compliant", "should")
DEADLINE_BUSINESS_DAYS = 4
FREQUENCY_DAYS = 150
# Words of converted text per 10 KB of raw document below which a proxy is
# likely scanned images. Tuned on the 2026 proxies (spec: "so that every text
# proxy meets it"): all 96 are text, the lowest at 61 words per 10 KB (heavy
# markup, 61,192 words); a scanned proxy has almost none.
WORDS_PER_10KB = 20
_NOT_APPLICABLE_CATEGORIES = {"auditor_ratification"}
# A decision, about say on pay, naming a frequency, in either order, within one
# sentence. Each part is required, and "annual" may not be "annual meeting":
# "directors, each of whom will hold office until the annual meeting" is not a
# frequency decision (final review). Tested on the real 2026 wordings.
_SUBJECT = r"(say[\s-]+on[\s-]+pay|advisory\s+votes?|executive\s+compensation|frequency)"
_HOW_OFTEN = (
    r"(every\s+(one|two|three|1|2|3)\s+years?|every\s+year|each\s+year"
    r"|annual(ly)?(?!\s+meetings?))"
)
_SAME_SENTENCE = r"[^.]{0,200}?"
# "Will continue to hold" and "intends to hold" state a decision too: Qualcomm's
# 2026 8-K says "the Company will continue to hold an advisory vote on executive
# compensation annually" (BR-45).
_DECIDED = r"(determined|decided|resolved|will\s+(continue\s+to\s+)?hold|intends\s+to\s+hold)"
_FREQUENCY = re.compile(
    rf"(?is)\b{_DECIDED}\b{_SAME_SENTENCE}"
    rf"(\b{_SUBJECT}\b{_SAME_SENTENCE}\b{_HOW_OFTEN}\b"
    rf"|\b{_HOW_OFTEN}\b{_SAME_SENTENCE}\b{_SUBJECT}\b)"
)
_AMENDS = re.compile(
    r"(?is)amends\s+the\s+current\s+report\s+on\s+form\s+8-k\s+filed\b.{0,120}?\bon\s+"
    r"(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+(\d{1,2}),\s+(\d{4})"
)
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December")  # fmt: skip


@dataclass(frozen=True)
class CheckContext:
    """What every check may read besides the database.

    Attributes:
        today: The day of the run.
        text_dir: ``cache/text``: converted filings.
        raw_dir: ``cache/raw``: raw filings.
    """

    today: date
    text_dir: Path
    raw_dir: Path


@dataclass(frozen=True)
class CheckResult:
    """One check's outcome for one subject."""

    outcome: Outcome
    evidence: str
    source_url: str | None


@dataclass(frozen=True)
class Check:
    """A registered check.

    Attributes:
        id: Stable id, stored with each result.
        tier: ``required`` (a rule requires it) or ``practice``.
        subject: What it's checked against; ``proxy`` takes a ``Meeting`` and
            checks its proxy filing.
        basis: The rule or practice, as the spec states it.
        evaluate: Stored data to an outcome.
        templates: Every evidence template it uses, for the neutrality test.
        phase: ``proxy`` checks run once the proxy is published, before the
            meeting too (spec update 2026-11-30); ``results`` checks wait until
            the meeting is held.
    """

    id: str
    tier: Tier
    subject: Subject
    basis: str
    evaluate: Callable[[psycopg.Connection, Any, CheckContext], CheckResult]
    templates: tuple[str, ...]
    phase: Literal["proxy", "results"] = "results"


def _text(ctx: CheckContext, accession: str) -> str | None:
    path = ctx.text_dir / f"{accession}.txt"
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _active(item: Item) -> bool:
    return item.status != "withdrawn"


# --- Tier 1: required disclosures ---------------------------------------------------


def _earliest_results(conn: psycopg.Connection, meeting: Meeting) -> ResultsFiling | None:
    """The first results filing: preliminary results count (5.07 allows them)."""
    linked = first_results_filing(conn, meeting)
    row = conn.execute(
        "select min(filed_at::date) from filings where company_id = %s "
        "and form in ('8-K', '8-K/A') and filed_at::date between %s and %s",
        (meeting.company_id, meeting.meeting_date, meeting.meeting_date + timedelta(LINK_DAYS)),
    ).fetchone()
    earliest = row[0] if row else None
    if linked is None or earliest is None or earliest >= linked.filed_at:
        return linked
    first = conn.execute(
        "select id, accession, form, stage, edgar_items, source_url from filings "
        "where company_id = %s and form in ('8-K', '8-K/A') and filed_at::date = %s "
        "order by id limit 1",
        (meeting.company_id, earliest),
    ).fetchone()
    assert first is not None
    filing_id, accession, form, stage, items, url = first
    # The earliest filing's own accession and link, so the evidence's date and
    # its source agree (final review).
    return ResultsFiling(filing_id, linked.company_id, accession, form, earliest, stage, items,
                         url, linked.meeting_id, linked.competing)  # fmt: skip


TIMELY = "Results filed {filed} ({days} business days after the {meeting} meeting)"


def _results_timely(conn: psycopg.Connection, meeting: Meeting, ctx: CheckContext) -> CheckResult:
    filing = _earliest_results(conn, meeting)
    if filing is None:
        return CheckResult("not_applicable", "No results filing stored", None)
    if filing.competing:
        return CheckResult(
            "unclear", "Results filing also follows another meeting", filing.source_url
        )
    days = business_days_after(meeting.meeting_date, filing.filed_at)
    outcome: Outcome = "meets" if days <= DEADLINE_BUSINESS_DAYS else "misses"
    evidence = TIMELY.format(filed=filing.filed_at, days=days, meeting=meeting.meeting_date)
    return CheckResult(outcome, evidence, filing.source_url)


FILED_MISSING = "No results filing found by {by}; searched 8-K and 8-K/A from {start}"


def _results_filed(conn: psycopg.Connection, meeting: Meeting, ctx: CheckContext) -> CheckResult:
    filing = first_results_filing(conn, meeting)
    if filing is not None:
        return CheckResult("meets", f"Results filed {filing.filed_at}", filing.source_url)
    by = meeting.meeting_date + timedelta(LINK_DAYS)
    note = conn.execute(
        "select 1 from data_quality_notes where kind = 'results_missing' and meeting_id = %s "
        "and resolved_at is null",
        (meeting.meeting_id,),
    ).fetchone()
    if note is None or ctx.today < by:
        return CheckResult("unclear", "Results not yet searched for", None)
    return CheckResult("misses", FILED_MISSING.format(by=by, start=meeting.meeting_date), None)


# A decision already reported in a 10-Q, 10-K or proxy statement satisfies
# 5.07(d) (Form 8-K General Instruction B.3; Rule 12b-2; verified 2026-11-30,
# #43), so all of them are read. The limit is the earlier of 150 days after the
# meeting and 60 days before the Rule 14a-8 deadline the proxy states (BR-45).
FREQUENCY_MISSING = (
    "No decision on say-on-pay frequency found in {accessions} (the 8-Ks, 8-K/As, 10-Qs, 10-Ks "
    "and proxies stored for {start}..{limit}{limit_note})"
)
FREQUENCY_FOUND = "Decision on say-on-pay frequency disclosed in {accession} ({filed})"
FREQUENCY_WAITING = "The limit, {limit}, hasn't passed"
FREQUENCY_UNCOVERED = "Discovery has searched this company only for {start}..{end}"
FREQUENCY_UNSEARCHED = "Discovery has no record of searching this company"
FREQUENCY_UNREAD = "A filing before the limit isn't in the text cache"
FREQUENCY_UNSEARCHED_PERIODIC = (
    "Discovery hasn't searched for this meeting's 10-Qs and 10-Ks through {limit}"
)
FREQUENCY_NO_VOTE = "No say-on-pay frequency vote at this meeting"
_LIMIT_DEADLINE = ", the earlier of 150 days and 60 days before the proposal deadline"
_LIMIT_DAYS = ", 150 days; no proposal deadline stored"
_LIMIT_EARLY = ", 150 days; the stored proposal deadline less 60 days falls before the meeting"
FREQUENCY_FORMS = ("8-K", "8-K/A", "10-Q", "10-K", "DEF 14A")
PROPOSAL_DEADLINE_DAYS = 60


def _frequency_limit(conn: psycopg.Connection, meeting: Meeting) -> tuple[date, str]:
    """The 5.07(d) limit, and the evidence note saying how it was set."""
    limit = meeting.meeting_date + timedelta(FREQUENCY_DAYS)
    row = conn.execute(
        "select proposal_deadline from meetings where id = %s", (meeting.meeting_id,)
    ).fetchone()
    if row is None or row[0] is None:
        return limit, _LIMIT_DAYS
    by_deadline = row[0] - timedelta(PROPOSAL_DEADLINE_DAYS)
    if by_deadline <= meeting.meeting_date:
        # Can't be this meeting's next-year deadline; a one-day window would
        # make a false miss (final review).
        return limit, _LIMIT_EARLY
    return min(limit, by_deadline), _LIMIT_DEADLINE


def _frequency(conn: psycopg.Connection, meeting: Meeting, ctx: CheckContext) -> CheckResult:
    has_vote = conn.execute(
        "select 1 from ballot_items where meeting_id = %s and category = 'say_on_pay_frequency' "
        "and published_at is not null and status <> 'withdrawn'",
        (meeting.meeting_id,),
    ).fetchone()
    if has_vote is None:
        return CheckResult("not_applicable", FREQUENCY_NO_VOTE, None)
    limit, note = _frequency_limit(conn, meeting)
    filings = conn.execute(
        "select accession, filed_at::date, source_url from filings where company_id = %s "
        "and form = any(%s) and filed_at::date between %s and %s order by filed_at, accession",
        (meeting.company_id, list(FREQUENCY_FORMS), meeting.meeting_date, limit),
    ).fetchall()
    unread = False
    for accession, filed, url in filings:
        text = _text(ctx, accession)
        if text is None:
            unread = True
        elif _FREQUENCY.search(text):
            return CheckResult(
                "meets", FREQUENCY_FOUND.format(accession=accession, filed=filed), url
            )
    if ctx.today <= limit:
        return CheckResult("unclear", FREQUENCY_WAITING.format(limit=limit), None)
    # Our own search must cover the whole window before an absence counts.
    covered = conn.execute(
        "select polled_from, polled_through from discovery_coverage where company_id = %s",
        (meeting.company_id,),
    ).fetchone()
    if covered is None:
        return CheckResult("unclear", FREQUENCY_UNSEARCHED, None)
    if covered[0] > meeting.meeting_date or covered[1] < limit:
        evidence = FREQUENCY_UNCOVERED.format(start=covered[0], end=covered[1])
        return CheckResult("unclear", evidence, None)
    searched = conn.execute(
        "select frequency_searched_through from meetings where id = %s", (meeting.meeting_id,)
    ).fetchone()
    if searched is None or searched[0] is None or searched[0] < limit:
        evidence = FREQUENCY_UNSEARCHED_PERIODIC.format(limit=limit)
        return CheckResult("unclear", evidence, None)
    if unread:
        return CheckResult("unclear", FREQUENCY_UNREAD, None)
    read = ", ".join(accession for accession, _, _ in filings) or "no filings"
    evidence = FREQUENCY_MISSING.format(
        accessions=read, start=meeting.meeting_date, limit=limit, limit_note=note
    )
    return CheckResult("misses", evidence, None)


REQUIRED_MISSING = "No vote standard stated for item {number} ({title})"


def _vote_required(conn: psycopg.Connection, item: Item, ctx: CheckContext) -> CheckResult:
    if not _active(item):
        return CheckResult("not_applicable", f"Item {item.number} was withdrawn", item.source_url)
    if item.category in _NOT_APPLICABLE_CATEGORIES:
        return CheckResult("not_applicable", "Auditor ratification is outside Item 21(a)",
                           item.source_url)  # fmt: skip
    if item.vote_standard_text and item.vote_standard_text.strip():
        return CheckResult("meets", f"Vote standard stated for item {item.number}", item.source_url)
    evidence = REQUIRED_MISSING.format(number=item.number, title=item.title or "untitled")
    return CheckResult("misses", evidence, item.source_url)


COUNTING_MISSING = "No treatment of {parts} stated for item {number} ({title})"
COUNTING_MEETS = "Treatment of {parts} stated for item {number}"
COUNTING_UNREAD = "No voting-procedures read for item {number}"
COUNTING_UNCOVERED = "The voting-procedures read for item {number} doesn't cover {parts}"
_PART_NAMES = {
    "abstentions": "abstentions",
    "broker_non_votes": "broker non-votes",
    "withheld": "withheld votes",
}


def _joined(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _counting_parts(item: Item) -> tuple[str, ...]:
    """The parts of Item 21(b) that apply, decided from stored data (BR-45 spec).

    A plurality director election offers "withhold" instead of "abstain";
    every item can have broker non-votes (on a routine matter, the proxy's
    statement that brokers may vote is the treatment).
    """
    if item.vote_base == "plurality" and item.category == "director_election":
        return ("broker_non_votes", "withheld")
    return ("abstentions", "broker_non_votes")


def _vote_counting(conn: psycopg.Connection, item: Item, ctx: CheckContext) -> CheckResult:
    if not _active(item):
        return CheckResult("not_applicable", f"Item {item.number} was withdrawn", item.source_url)
    row = conn.execute(
        "select abstentions_effect, broker_non_votes_effect, withheld_effect "
        "from item_vote_procedures where ballot_item_id = %s",
        (item.ballot_item_id,),
    ).fetchone()
    if row is None:
        return CheckResult("unclear", COUNTING_UNREAD.format(number=item.number), item.source_url)
    effects: dict[str, str | None] = dict(
        zip(("abstentions", "broker_non_votes", "withheld"), row, strict=True)
    )
    parts = _counting_parts(item)
    # Null: the read gave no answer for a part that applies (it judged the item
    # differently). That's our gap, not a statement missing from the proxy.
    unanswered = [p for p in parts if effects[p] is None]
    if unanswered:
        evidence = COUNTING_UNCOVERED.format(
            number=item.number, parts=_joined([_PART_NAMES[p] for p in unanswered])
        )
        return CheckResult("unclear", evidence, item.source_url)
    missing = [p for p in parts if effects[p] == "not_stated"]
    if missing:
        evidence = COUNTING_MISSING.format(
            parts=_joined([_PART_NAMES[p] for p in missing]), number=item.number,
            title=item.title or "untitled",
        )  # fmt: skip
        return CheckResult("misses", evidence, item.source_url)
    evidence = COUNTING_MEETS.format(
        parts=_joined([_PART_NAMES[p] for p in parts]), number=item.number
    )
    return CheckResult("meets", evidence, item.source_url)


# --- Tier 2: filing practices -------------------------------------------------------


def _machine_readable(
    conn: psycopg.Connection, filing: ResultsFiling, ctx: CheckContext
) -> CheckResult:
    if filing.stage == "reconciled":
        return CheckResult("meets", f"Vote counts read from the text of {filing.accession}",
                           filing.source_url)  # fmt: skip
    return CheckResult("unclear", f"Counts not yet verified in the text of {filing.accession}",
                       filing.source_url)  # fmt: skip


PLAIN_MISSING = "Vote standard for item {number} ({title}) doesn't name a base and threshold"


def _plain(conn: psycopg.Connection, item: Item, ctx: CheckContext) -> CheckResult:
    if not _active(item) or item.category in _NOT_APPLICABLE_CATEGORIES:
        return CheckResult("not_applicable", f"Not checked for item {item.number}", item.source_url)
    named = item.vote_base not in (None, "other") and (
        item.vote_base == "plurality" or item.vote_threshold_pct is not None
    )
    if named:
        return CheckResult(
            "meets", f"Vote standard for item {item.number} names its base and threshold",
            item.source_url,
        )  # fmt: skip
    evidence = PLAIN_MISSING.format(number=item.number, title=item.title or "untitled")
    return CheckResult("misses", evidence, item.source_url)


SEARCHABLE = "Proxy text has {words} words for {kb} KB"


def _searchable(conn: psycopg.Connection, meeting: Meeting, ctx: CheckContext) -> CheckResult:
    raw = ctx.raw_dir / f"{meeting.proxy_accession}.htm"
    text = _text(ctx, meeting.proxy_accession)
    if not raw.is_file() or text is None:
        return CheckResult("unclear", "Proxy not in the cache", None)
    size = raw.stat().st_size
    words = len(text.split())
    kb = max(1, round(size / 1024))
    evidence = SEARCHABLE.format(words=words, kb=kb)
    outcome: Outcome = "meets" if words * 10240 >= WORDS_PER_10KB * size else "misses"
    return CheckResult(outcome, evidence, None)


TAG = "EDGAR item tag: {items}"


def _tagged(conn: psycopg.Connection, filing: ResultsFiling, ctx: CheckContext) -> CheckResult:
    if filing.edgar_items is None:
        return CheckResult("unclear", "EDGAR item tag not stored", filing.source_url)
    tagged = "5.07" in {item.strip() for item in filing.edgar_items.split(",")}
    return CheckResult("meets" if tagged else "misses", TAG.format(items=filing.edgar_items),
                       filing.source_url)  # fmt: skip


STANDALONE_MISSING = (
    "Results filed in an amendment to the 8-K filed {date}; no results filing from that date is "
    "stored"
)


def _standalone(conn: psycopg.Connection, filing: ResultsFiling, ctx: CheckContext) -> CheckResult:
    if filing.form == "8-K":
        return CheckResult("meets", f"Results filed in their own 8-K ({filing.accession})",
                           filing.source_url)  # fmt: skip
    text = _text(ctx, filing.accession)
    found = _AMENDS.search(text) if text else None
    if found is None:
        return CheckResult("unclear", "What the 8-K/A amends isn't stated in a form we read",
                           filing.source_url)  # fmt: skip
    try:
        amended = date(int(found[3]), _MONTHS.index(found[1].title()) + 1, int(found[2]))
    except ValueError:
        return CheckResult("unclear", "The amended filing's date can't be read",
                           filing.source_url)  # fmt: skip
    original = conn.execute(
        """
        select 1 from filings f where f.company_id = %s and f.form in ('8-K', '8-K/A')
          and f.filed_at::date = %s and (f.edgar_items like '%%5.07%%' or exists (
              select 1 from vote_results vr where vr.source_filing_id = f.id))
        """,
        (filing.company_id, amended),
    ).fetchone()
    if original is not None:
        return CheckResult("meets", f"Amends the results 8-K filed {amended}", filing.source_url)
    return CheckResult("misses", STANDALONE_MISSING.format(date=amended), filing.source_url)


def _outcome(conn: psycopg.Connection, item: Item, ctx: CheckContext) -> CheckResult:
    if not _active(item):
        return CheckResult("not_applicable", f"Item {item.number} was withdrawn", item.source_url)
    rows = conn.execute(
        """
        select vr.outcome, f.source_url from vote_results vr
        join filings f on f.id = vr.source_filing_id
        where vr.ballot_item_id = %s and f.stage = 'reconciled'
        """,
        (item.ballot_item_id,),
    ).fetchall()
    if not rows:
        return CheckResult("unclear", f"No results stored for item {item.number}", None)
    outcomes = {outcome for outcome, _ in rows}
    url = rows[0][1]
    if "not_presented" in outcomes:
        return CheckResult("not_applicable", f"Item {item.number} was not presented", url)
    if outcomes - {None}:
        return CheckResult("meets", f"Outcome stated for item {item.number}", url)
    return CheckResult("misses", f"No outcome stated for item {item.number}", url)


CHECKS: tuple[Check, ...] = (
    Check("results_timely", "required", "meeting",
          "Form 8-K Item 5.07: results within four business days of the meeting",
          _results_timely, (TIMELY, "No results filing stored",
                            "Results filing also follows another meeting")),
    Check("results_filed", "required", "meeting", "Form 8-K Item 5.07: results are filed",
          _results_filed, (FILED_MISSING, "Results filed {filed}", "Results not yet searched for")),
    Check("frequency_decision_disclosed", "required", "meeting",
          "Form 8-K Item 5.07(d): the board's decision on say-on-pay frequency, within 150 days "
          "and no later than 60 days before the Rule 14a-8 proposal deadline",
          _frequency, (FREQUENCY_MISSING, FREQUENCY_NO_VOTE, FREQUENCY_UNREAD, FREQUENCY_FOUND,
                       FREQUENCY_WAITING, FREQUENCY_UNCOVERED, FREQUENCY_UNSEARCHED,
                       FREQUENCY_UNSEARCHED_PERIODIC)),
    Check("vote_required_stated", "required", "item",
          "Schedule 14A Item 21(a): the vote required, except for auditor approval",
          _vote_required, (REQUIRED_MISSING, "Vote standard stated for item {number}",
                           "Auditor ratification is outside Item 21(a)",
                           "Item {number} was withdrawn"), phase="proxy"),
    Check("vote_counting_stated", "required", "item",
          "Schedule 14A Item 21(b): how votes are counted, including abstentions, broker "
          "non-votes and, for elections, withheld votes",
          _vote_counting, (COUNTING_MISSING, COUNTING_MEETS, COUNTING_UNREAD, COUNTING_UNCOVERED,
                           "Item {number} was withdrawn"), phase="proxy"),
    Check("results_machine_readable", "practice", "filing", "Vote counts are readable text",
          _machine_readable, ("Vote counts read from the text of {accession}",
                              "Counts not yet verified in the text of {accession}")),
    Check("vote_standard_plain", "practice", "item",
          "The vote required names its base and threshold", _plain,
          (PLAIN_MISSING, "Vote standard for item {number} names its base and threshold",
           "Not checked for item {number}"), phase="proxy"),
    Check("proxy_searchable", "practice", "proxy", "The proxy is searchable text", _searchable,
          (SEARCHABLE, "Proxy not in the cache"), phase="proxy"),
    Check("results_tagged", "practice", "filing", "EDGAR's item tag includes 5.07", _tagged,
          (TAG, "EDGAR item tag not stored")),
    Check("results_standalone", "practice", "filing", "Results are in their own filing",
          _standalone, (STANDALONE_MISSING, "Results filed in their own 8-K ({accession})",
                        "Amends the results 8-K filed {date}",
                        "What the 8-K/A amends isn't stated in a form we read",
                        "The amended filing's date can't be read")),
    Check("outcome_stated", "practice", "item", "Each item's outcome is stated in words",
          _outcome, ("Outcome stated for item {number}", "No outcome stated for item {number}",
                     "No results stored for item {number}", "Item {number} was not presented")),
)  # fmt: skip


def by_id(check_id: str) -> Check:
    """The registered check with ``check_id``.

    Args:
        check_id: A check's id.

    Returns:
        The check.

    Raises:
        KeyError: For an unknown id.
    """
    for check in CHECKS:
        if check.id == check_id:
            return check
    raise KeyError(check_id)
