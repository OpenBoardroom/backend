"""Tests for the 11 vote-disclosure checks (BR-35). Values follow the 2026 cases."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import psycopg
import pytest
from review_seed import add_8k, seed_filing

from openboardroom.quality import scope
from openboardroom.quality.checks import BANNED_WORDS, CHECKS, CheckContext, by_id
from openboardroom.quality.notes import record_note

TODAY = date(2026, 11, 30)
MEETING = date(2026, 2, 24)


def _ctx(tmp_path: Path, today: date = TODAY) -> CheckContext:
    (tmp_path / "text").mkdir(exist_ok=True)
    (tmp_path / "raw").mkdir(exist_ok=True)
    return CheckContext(today=today, text_dir=tmp_path / "text", raw_dir=tmp_path / "raw")


def _seed(conn: psycopg.Connection, day: date = MEETING) -> scope.Meeting:
    seeded = seed_filing(conn, "0000320193-26-000001", stage="published", meeting_date=day)
    conn.execute("update ballot_items set published_at = now()")
    del seeded
    [meeting] = scope.meetings(conn, 2026, TODAY)
    return meeting


def _items(conn: psycopg.Connection) -> list[scope.Item]:
    return scope.items(conn, 2026, TODAY)


def _eval(
    conn: psycopg.Connection, check_id: str, subject: object, ctx: CheckContext
) -> tuple[str, str]:
    result = by_id(check_id).evaluate(conn, subject, ctx)
    return result.outcome, result.evidence


def test_registry_matches_the_spec() -> None:
    assert [(c.id, c.tier) for c in CHECKS] == [
        ("results_timely", "required"),
        ("results_filed", "required"),
        ("frequency_decision_disclosed", "required"),
        ("vote_required_stated", "required"),
        ("vote_counting_stated", "required"),
        ("results_machine_readable", "practice"),
        ("vote_standard_plain", "practice"),
        ("proxy_searchable", "practice"),
        ("results_tagged", "practice"),
        ("results_standalone", "practice"),
        ("outcome_stated", "practice"),
    ]


def test_results_timely(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    meeting = _seed(conn)
    assert _eval(conn, "results_timely", meeting, ctx)[0] == "not_applicable"

    add_8k(conn, "0001140361-26-006577", "2026-02-24")
    assert _eval(conn, "results_timely", meeting, ctx) == (
        "meets",
        "Results filed 2026-02-24 (0 business days after the 2026-02-24 meeting)",
    )


def test_results_timely_late_and_first_of_two(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    meeting = _seed(conn, date(2026, 2, 26))
    final = add_8k(conn, "0000320193-26-000102", "2026-03-20")
    add_8k(conn, "0000320193-26-000101", "2026-03-05")  # preliminary, 5 business days
    items = _items(conn)
    conn.execute(
        "insert into vote_results (ballot_item_id, votes_for, outcome, source_filing_id) "
        "values (%s, 1, 'passed', %s)",
        (items[1].ballot_item_id, final),
    )
    assert _eval(conn, "results_timely", meeting, ctx) == (
        "misses",
        "Results filed 2026-03-05 (5 business days after the 2026-02-26 meeting)",
    )


def test_results_filed(conn: psycopg.Connection, tmp_path: Path) -> None:
    meeting = _seed(conn)
    assert _eval(conn, "results_filed", meeting, _ctx(tmp_path, date(2026, 3, 10)))[0] == "unclear"
    record_note(conn, "results_missing", meeting.company_id, "searched",
                meeting_id=meeting.meeting_id)  # fmt: skip
    assert _eval(conn, "results_filed", meeting, _ctx(tmp_path)) == (
        "misses",
        "No results filing found by 2026-03-26; searched 8-K and 8-K/A from 2026-02-24",
    )
    add_8k(conn, "0001140361-26-006577", "2026-02-25")
    assert _eval(conn, "results_filed", meeting, _ctx(tmp_path))[0] == "meets"


def _covered(conn: psycopg.Connection, through: date, since: date = date(2026, 1, 1)) -> None:
    conn.execute(
        "insert into discovery_coverage (company_id, polled_from, polled_through) "
        "select id, %s, %s from companies on conflict (company_id) do update "
        "set polled_from = excluded.polled_from, polled_through = excluded.polled_through",
        (since, through),
    )


def _add_filing(conn: psycopg.Connection, form: str, accession: str, filed: str) -> None:
    conn.execute(
        "insert into filings (accession, company_id, cik, form, filed_at, source_url, stage) "
        "select %s, id, cik, %s, %s, 'https://www.sec.gov/Archives/q.htm', 'fetched' "
        "from companies where cik = '0000320193'",
        (accession, form, filed),
    )


DECISION = (
    "In light of the vote, the Board determined to hold an advisory vote on executive "
    "compensation every year.\n"
)


def _frequency_meeting(conn: psycopg.Connection, *, covered: bool = True) -> scope.Meeting:
    meeting = _seed(conn)
    conn.execute("update ballot_items set category = 'say_on_pay_frequency' where number = '2'")
    if covered:
        _covered(conn, date(2026, 11, 30))
        conn.execute("update meetings set frequency_searched_through = '2026-11-30'")
    return meeting


def test_frequency_decision_disclosed(conn: psycopg.Connection, tmp_path: Path) -> None:
    meeting = _seed(conn)
    assert _eval(conn, "frequency_decision_disclosed", meeting, _ctx(tmp_path))[0] == (
        "not_applicable"
    )
    conn.execute("update ballot_items set category = 'say_on_pay_frequency' where number = '2'")
    _covered(conn, date(2026, 11, 30))
    conn.execute("update meetings set frequency_searched_through = '2026-11-30'")
    add_8k(conn, "0001140361-26-006577", "2026-02-25")
    ctx = _ctx(tmp_path)
    text = ctx.text_dir / "0001140361-26-006577.txt"
    text.write_text("Item 5.07\nThe vote on frequency was ...\n", encoding="utf-8")

    assert _eval(
        conn, "frequency_decision_disclosed", meeting, _ctx(tmp_path, date(2026, 6, 3))
    ) == (
        "unclear",
        "The limit, 2026-07-24, hasn't passed",
    )
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx)[0] == "misses"
    text.write_text("Item 5.07\n" + DECISION, encoding="utf-8")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx)[0] == "meets"


def test_frequency_found_in_a_10q(conn: psycopg.Connection, tmp_path: Path) -> None:
    meeting = _frequency_meeting(conn)
    _add_filing(conn, "10-Q", "0000320193-26-000301", "2026-05-01")
    ctx = _ctx(tmp_path)
    (ctx.text_dir / "0000320193-26-000301.txt").write_text("Part II, Item 5.\n" + DECISION,
                                                           encoding="utf-8")  # fmt: skip
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx) == (
        "meets",
        "Decision on say-on-pay frequency disclosed in 0000320193-26-000301 (2026-05-01)",
    )


def test_frequency_limit_uses_the_proposal_deadline(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    meeting = _frequency_meeting(conn)
    conn.execute(
        "update meetings set proposal_deadline = '2026-06-15', "
        "proposal_deadline_quote = 'by June 15, 2026 for inclusion in our proxy statement'"
    )
    _add_filing(conn, "10-Q", "0000320193-26-000301", "2026-05-01")
    ctx = _ctx(tmp_path)
    (ctx.text_dir / "0000320193-26-000301.txt").write_text(DECISION, encoding="utf-8")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx) == (
        "misses",
        "No decision on say-on-pay frequency found in no filings (the 8-Ks, 8-K/As, 10-Qs, 10-Ks "
        "and proxies stored for 2026-02-24..2026-04-16, the earlier of 150 days and 60 days "
        "before the proposal deadline)",
    )
    _add_filing(conn, "8-K", "0000320193-26-000302", "2026-04-10")
    (ctx.text_dir / "0000320193-26-000302.txt").write_text(DECISION, encoding="utf-8")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx)[0] == "meets"


def test_frequency_unclear_while_coverage_short(conn: psycopg.Connection, tmp_path: Path) -> None:
    # Review Focus 5: our own search falling short is never a miss.
    meeting = _frequency_meeting(conn, covered=False)
    ctx = _ctx(tmp_path)
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx) == (
        "unclear",
        "Discovery has no record of searching this company",
    )
    _covered(conn, date(2026, 6, 30))
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx) == (
        "unclear",
        "Discovery has searched this company only for 2026-01-01..2026-06-30",
    )
    _covered(conn, date(2026, 11, 30), since=date(2026, 3, 1))
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx)[0] == "unclear"


def test_frequency_miss_lists_every_filing_read_and_the_limit(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    meeting = _frequency_meeting(conn)
    add_8k(conn, "0001140361-26-006577", "2026-02-25")
    _add_filing(conn, "10-Q", "0000320193-26-000301", "2026-05-01")
    _add_filing(conn, "DEF 14A", "0000320193-26-000303", "2026-06-01")
    ctx = _ctx(tmp_path)
    for accession in ("0001140361-26-006577", "0000320193-26-000301", "0000320193-26-000303"):
        (ctx.text_dir / f"{accession}.txt").write_text("Nothing here.\n", encoding="utf-8")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx) == (
        "misses",
        "No decision on say-on-pay frequency found in 0001140361-26-006577, "
        "0000320193-26-000301, 0000320193-26-000303 (the 8-Ks, 8-K/As, 10-Qs, 10-Ks and proxies "
        "stored for 2026-02-24..2026-07-24, 150 days; no proposal deadline stored)",
    )


def test_vote_required_stated(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _seed(conn)
    conn.execute(
        "update ballot_items set vote_standard_text = null, title = "
        "'Advisory Vote on Executive Compensation', number = '3' where number = '2'"
    )
    conn.execute("update ballot_items set vote_standard_text = 'A majority of votes cast.'")
    conn.execute("update ballot_items set vote_standard_text = null where number = '3'")
    election, say_on_pay = _items(conn)
    assert _eval(conn, "vote_required_stated", election, ctx)[0] == "meets"
    assert _eval(conn, "vote_required_stated", say_on_pay, ctx) == (
        "misses",
        "No vote standard stated for item 3 (Advisory Vote on Executive Compensation)",
    )
    auditor = replace(say_on_pay, category="auditor_ratification")
    assert _eval(conn, "vote_required_stated", auditor, ctx)[0] == "not_applicable"
    withdrawn = replace(say_on_pay, status="withdrawn")
    assert _eval(conn, "vote_required_stated", withdrawn, ctx)[0] == "not_applicable"


def _procedures(
    conn: psycopg.Connection, item: scope.Item, abstentions: str | None, broker: str | None,
    withheld: str | None = None,
) -> None:  # fmt: skip
    def quote(effect: str | None) -> str | None:
        return None if effect in (None, "not_stated") else "As the proxy states."

    conn.execute(
        "insert into item_vote_procedures (ballot_item_id, abstentions_effect, abstentions_quote, "
        "broker_non_votes_effect, broker_non_votes_quote, withheld_effect, withheld_quote) "
        "values (%s, %s, %s, %s, %s, %s, %s)",
        (item.ballot_item_id, abstentions, quote(abstentions), broker, quote(broker), withheld,
         quote(withheld)),
    )  # fmt: skip


def test_counting_meets_when_every_applicable_part_is_stated(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    ctx = _ctx(tmp_path)
    _seed(conn)
    [_, proposal] = _items(conn)
    _procedures(conn, proposal, "counted_against", "no_effect")
    assert _eval(conn, "vote_counting_stated", proposal, ctx) == (
        "meets",
        "Treatment of abstentions and broker non-votes stated for item 2",
    )


def test_counting_misses_names_what_is_missing(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _seed(conn)
    [_, proposal] = _items(conn)
    _procedures(conn, proposal, "counted_against", "not_stated")
    say_on_pay = replace(proposal, number="3", title="Advisory Vote on Executive Compensation")
    assert _eval(conn, "vote_counting_stated", say_on_pay, ctx) == (
        "misses",
        "No treatment of broker non-votes stated for item 3 "
        "(Advisory Vote on Executive Compensation)",
    )


def test_plurality_election_parts(conn: psycopg.Connection, tmp_path: Path) -> None:
    # Review Focus 2: no abstain option; withheld votes and broker non-votes apply.
    ctx = _ctx(tmp_path)
    _seed(conn)
    [election, _] = _items(conn)
    election = replace(election, vote_base="plurality", category="director_election")
    _procedures(conn, election, None, "no_effect", "no_effect")
    assert _eval(conn, "vote_counting_stated", election, ctx) == (
        "meets",
        "Treatment of broker non-votes and withheld votes stated for item 1",
    )
    conn.execute("update item_vote_procedures set withheld_effect = 'not_stated', "
                 "withheld_quote = null")  # fmt: skip
    assert _eval(conn, "vote_counting_stated", election, ctx) == (
        "misses",
        "No treatment of withheld votes stated for item 1 (Election of Directors)",
    )
    # A majority election needs abstentions, which this read left unanswered.
    majority = replace(election, vote_base="votes_cast")
    assert _eval(conn, "vote_counting_stated", majority, ctx) == (
        "unclear",
        "The voting-procedures read for item 1 doesn't cover abstentions",
    )


def test_routine_broker_not_applicable(conn: psycopg.Connection, tmp_path: Path) -> None:
    # Review Focus 3: brokers may vote on the auditor, quoted.
    ctx = _ctx(tmp_path)
    _seed(conn)
    [_, item] = _items(conn)
    auditor = replace(item, category="auditor_ratification")
    _procedures(conn, auditor, "counted_against", "not_applicable")
    assert _eval(conn, "vote_counting_stated", auditor, ctx)[0] == "meets"


def test_no_read_is_unclear(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _seed(conn)
    [item, _] = _items(conn)
    assert _eval(conn, "vote_counting_stated", item, ctx) == (
        "unclear",
        "No voting-procedures read for item 1",
    )


def test_vote_standard_plain(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _seed(conn)
    [item, _] = _items(conn)
    assert _eval(conn, "vote_standard_plain", replace(item, vote_base="other"), ctx)[0] == "misses"
    plain = replace(item, vote_base="votes_cast", vote_threshold_pct=50)
    assert _eval(conn, "vote_standard_plain", plain, ctx)[0] == "meets"
    assert _eval(conn, "vote_standard_plain", replace(plain, vote_threshold_pct=None),
                 ctx)[0] == "misses"  # fmt: skip


def _filing(conn: psycopg.Connection, meeting: scope.Meeting) -> scope.ResultsFiling:
    found = scope.first_results_filing(conn, meeting)
    assert found is not None
    return found


def test_results_machine_readable_and_tagged(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    meeting = _seed(conn)
    add_8k(conn, "0001108524-26-000131", "2026-02-25", stage="in_review")
    filing = _filing(conn, meeting)
    assert _eval(conn, "results_machine_readable", filing, ctx)[0] == "unclear"
    assert _eval(conn, "results_machine_readable", replace(filing, stage="reconciled"),
                 ctx)[0] == "meets"  # fmt: skip
    assert _eval(conn, "results_tagged", filing, ctx)[0] == "unclear"
    assert _eval(conn, "results_tagged", replace(filing, edgar_items="5.02,9.01"), ctx) == (
        "misses",
        "EDGAR item tag: 5.02,9.01",
    )
    assert _eval(conn, "results_tagged", replace(filing, edgar_items="5.07,9.01"),
                 ctx)[0] == "meets"  # fmt: skip


def test_proxy_searchable(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    meeting = _seed(conn)
    assert _eval(conn, "proxy_searchable", meeting, ctx)[0] == "unclear"
    (ctx.raw_dir / "0000320193-26-000001.htm").write_bytes(b"x" * 10240)
    (ctx.text_dir / "0000320193-26-000001.txt").write_text("word " * 300, encoding="utf-8")
    assert _eval(conn, "proxy_searchable", meeting, ctx)[0] == "meets"
    # Tuned on the 2026 proxies: the lowest text proxy has 61 words per 10 KB.
    (ctx.text_dir / "0000320193-26-000001.txt").write_text("word " * 25, encoding="utf-8")
    assert _eval(conn, "proxy_searchable", meeting, ctx)[0] == "meets"
    (ctx.text_dir / "0000320193-26-000001.txt").write_text("word " * 10, encoding="utf-8")
    assert _eval(conn, "proxy_searchable", meeting, ctx)[0] == "misses"


def test_results_standalone(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    meeting = _seed(conn)
    amendment = add_8k(conn, "0001193125-26-161599", "2026-02-27")
    filing = _filing(conn, meeting)
    assert _eval(conn, "results_standalone", filing, ctx)[0] == "meets"

    conn.execute("update filings set form = '8-K/A' where id = %s", (amendment,))
    amended = replace(filing, form="8-K/A")
    assert _eval(conn, "results_standalone", amended, ctx)[0] == "unclear"  # no text
    (ctx.text_dir / "0001193125-26-161599.txt").write_text(
        "This Current Report on Form 8-K/A amends the Current Report on Form 8-K filed with "
        "the Securities and Exchange Commission on December 11, 2025, to disclose ...",
        encoding="utf-8",
    )
    assert _eval(conn, "results_standalone", amended, ctx) == (
        "misses",
        "Results filed in an amendment to the 8-K filed 2025-12-11; "
        "no results filing from that date is stored",
    )
    add_8k(conn, "0000320193-25-000999", "2025-12-11", stage="reconciled")
    conn.execute("update filings set edgar_items = '5.07' where accession = '0000320193-25-000999'")
    assert _eval(conn, "results_standalone", amended, ctx)[0] == "meets"


def test_outcome_stated(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    meeting = _seed(conn)
    [_, item] = _items(conn)
    assert _eval(conn, "outcome_stated", item, ctx)[0] == "unclear"
    filing = add_8k(conn, "0001140361-26-006577", "2026-02-25", stage="reconciled")
    conn.execute(
        "insert into vote_results (ballot_item_id, votes_for, outcome, source_filing_id) "
        "values (%s, 1, null, %s)",
        (item.ballot_item_id, filing),
    )
    assert _eval(conn, "outcome_stated", item, ctx) == ("misses", "No outcome stated for item 2")
    conn.execute("update vote_results set outcome = 'passed'")
    assert _eval(conn, "outcome_stated", item, ctx) == ("meets", "Outcome stated for item 2")
    conn.execute("update vote_results set outcome = 'not_presented'")
    assert _eval(conn, "outcome_stated", item, ctx)[0] == "not_applicable"
    del meeting


@pytest.mark.parametrize("check", CHECKS, ids=lambda c: c.id)
def test_evidence_never_judges(check: object) -> None:
    from openboardroom.quality.checks import Check

    assert isinstance(check, Check)
    for template in check.templates:
        for word in BANNED_WORDS:
            assert word not in template.lower(), (check.id, template)


def test_withdrawn_items_and_competing_filings(conn: psycopg.Connection, tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _seed(conn)
    seed_filing(conn, "0000320193-26-000002", stage="published", meeting_date=date(2026, 3, 1))
    conn.execute("update ballot_items set published_at = now()")
    add_8k(conn, "0000320193-26-000101", "2026-03-02")
    first = scope.meetings(conn, 2026, TODAY)[0]
    assert _eval(conn, "results_timely", first, ctx)[0] == "unclear"

    withdrawn = replace(_items(conn)[0], status="withdrawn")
    for check_id in ("vote_counting_stated", "vote_standard_plain", "outcome_stated"):
        assert _eval(conn, check_id, withdrawn, ctx)[0] == "not_applicable", check_id


def test_unknown_check_id() -> None:
    with pytest.raises(KeyError):
        by_id("no_such_check")


# --- Final-review fixes -------------------------------------------------------------


def test_director_terms_are_not_a_frequency_decision(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    meeting = _frequency_meeting(conn)
    add_8k(conn, "0001104659-26-111970", "2026-02-25")
    (tmp_path / "text").mkdir(exist_ok=True)
    (tmp_path / "text" / "0001104659-26-111970.txt").write_text(
        "Item 5.07\nThe stockholders elected the directors, each of whom will hold office until "
        "the annual meeting of stockholders in 2027.\n",
        encoding="utf-8",
    )
    assert _eval(conn, "frequency_decision_disclosed", meeting, _ctx(tmp_path))[0] == "misses"


def test_frequency_evidence_names_what_was_read(conn: psycopg.Connection, tmp_path: Path) -> None:
    meeting = _frequency_meeting(conn)
    add_8k(conn, "0001140361-26-006577", "2026-02-25")
    add_8k(conn, "0001140361-26-006578", "2026-03-02")
    ctx = _ctx(tmp_path)
    (ctx.text_dir / "0001140361-26-006577.txt").write_text("Item 5.07\nvotes\n", encoding="utf-8")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx)[0] == "unclear"  # no text
    (ctx.text_dir / "0001140361-26-006578.txt").write_text("Item 8.01\n", encoding="utf-8")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx) == (
        "misses",
        "No decision on say-on-pay frequency found in 0001140361-26-006577, "
        "0001140361-26-006578 (the 8-Ks, 8-K/As, 10-Qs, 10-Ks and proxies stored for "
        "2026-02-24..2026-07-24, 150 days; no proposal deadline stored)",
    )


def test_timely_evidence_links_the_filing_it_dates(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    meeting = _seed(conn, date(2026, 2, 26))
    final = add_8k(conn, "0000320193-26-000102", "2026-03-20")
    add_8k(conn, "0000320193-26-000101", "2026-03-05")
    conn.execute("update filings set source_url = 'https://x/prelim' "
                 "where accession = '0000320193-26-000101'")  # fmt: skip
    conn.execute(
        "insert into vote_results (ballot_item_id, votes_for, outcome, source_filing_id) "
        "values (%s, 1, 'passed', %s)",
        (_items(conn)[1].ballot_item_id, final),
    )
    result = by_id("results_timely").evaluate(conn, meeting, _ctx(tmp_path))
    assert result.source_url == "https://x/prelim"


def test_amendment_dates_in_capitals_and_impossible_dates(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    ctx = _ctx(tmp_path)
    meeting = _seed(conn)
    amendment = add_8k(conn, "0001193125-26-161599", "2026-02-27")
    conn.execute("update filings set form = '8-K/A' where id = %s", (amendment,))
    amended = replace(_filing(conn, meeting), form="8-K/A")
    text = ctx.text_dir / "0001193125-26-161599.txt"
    text.write_text("THIS FORM 8-K/A AMENDS THE CURRENT REPORT ON FORM 8-K FILED ON DECEMBER 11, "
                    "2025.", encoding="utf-8")  # fmt: skip
    assert _eval(conn, "results_standalone", amended, ctx)[0] == "misses"
    text.write_text("amends the Current Report on Form 8-K filed on February 30, 2026.",
                    encoding="utf-8")  # fmt: skip
    assert _eval(conn, "results_standalone", amended, ctx)[0] == "unclear"


@pytest.mark.parametrize(
    ("sentence", "decided"),
    [
        # Real 2026 8-Ks: Uber, ServiceNow, GM.
        (
            "the Company has determined to hold annual advisory votes on executive compensation.",
            True,
        ),
        (
            "the Board has determined that it will hold future advisory votes on executive "
            "compensation annually.",
            True,
        ),
        (
            "the Board has determined to hold an advisory vote to approve the compensation of GM's "
            "named executive officers every year.",
            True,
        ),
        # A 2025 8-K: a pay decision, then the next sentence mentions an annual preference.
        (
            "the Committee decided to maintain that approach to executive compensation for the "
            "2024 compensation program. At the 2023 Annual Meeting, our shareholders indicated a "
            "preference for an annual vote.",
            False,
        ),
        ("the directors, each of whom will hold office until the annual meeting.", False),
        # Real 2026 8-K: Qualcomm (BR-45; a false miss before "will continue to hold").
        (
            "Based on these results, and consistent with the Company’s recommendation and past "
            "practice, the Company will continue to hold an advisory vote on executive "
            "compensation annually.",
            True,
        ),
        ("the Company intends to hold say-on-pay votes every year.", True),
        (
            "The Company will hold its 2027 annual meeting, at which an advisory vote on "
            "executive compensation will be held.",
            False,
        ),
    ],
)
def test_frequency_decision_wording(sentence: str, decided: bool) -> None:
    from openboardroom.quality.checks import _FREQUENCY  # pyright: ignore[reportPrivateUsage]

    assert (_FREQUENCY.search(sentence) is not None) is decided


def test_each_check_has_a_phase() -> None:
    assert {c.id for c in CHECKS if c.phase == "proxy"} == {
        "vote_required_stated", "vote_counting_stated", "vote_standard_plain", "proxy_searchable",
    }  # fmt: skip
    assert all(c.phase in ("proxy", "results") for c in CHECKS)


def test_frequency_unclear_until_periodic_reports_searched(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    # Final review: company coverage from a run made before the meeting was
    # stored didn't look for its 10-Qs; only a search for the meeting counts.
    meeting = _frequency_meeting(conn)
    ctx = _ctx(tmp_path)
    conn.execute("update meetings set frequency_searched_through = null")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx) == (
        "unclear",
        "Discovery hasn't searched for this meeting's 10-Qs and 10-Ks through 2026-07-24",
    )
    conn.execute("update meetings set frequency_searched_through = '2026-07-23'")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx)[0] == "unclear"
    conn.execute("update meetings set frequency_searched_through = '2026-07-24'")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx)[0] == "misses"


def test_frequency_ignores_a_deadline_too_early_to_use(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    # Final review: a deadline less 60 days before the meeting can't be right;
    # the window falls back to 150 days instead of shrinking to one day.
    meeting = _frequency_meeting(conn)
    conn.execute(
        "update meetings set proposal_deadline = '2026-03-01', "
        "proposal_deadline_quote = 'by March 1, 2026 for inclusion in our proxy statement'"
    )
    add_8k(conn, "0001140361-26-006577", "2026-02-27")
    ctx = _ctx(tmp_path)
    (ctx.text_dir / "0001140361-26-006577.txt").write_text(DECISION, encoding="utf-8")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx)[0] == "meets"
    (ctx.text_dir / "0001140361-26-006577.txt").write_text("Nothing.\n", encoding="utf-8")
    assert _eval(conn, "frequency_decision_disclosed", meeting, ctx)[1].endswith(
        "2026-02-24..2026-07-24, 150 days; the stored proposal deadline less 60 days falls "
        "before the meeting)"
    )


def test_plurality_withheld_null_is_unclear(conn: psycopg.Connection, tmp_path: Path) -> None:
    # Final review: a read that gave no withheld answer for an election that
    # needs one is our gap, not the company's.
    ctx = _ctx(tmp_path)
    _seed(conn)
    [election, _] = _items(conn)
    election = replace(election, vote_base="plurality", category="director_election")
    _procedures(conn, election, None, "no_effect", None)
    assert _eval(conn, "vote_counting_stated", election, ctx) == (
        "unclear",
        "The voting-procedures read for item 1 doesn't cover withheld votes",
    )
