# Vote-Disclosure Checks (BR-35, part A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Check every covered company's vote disclosures against the spec's 11 criteria, in two tiers. Store a result per check and subject, passes included. Have a person confirm every miss, and report tallies per season, with no per-company score.

**Architecture:**
- A migration adds the tables `disclosure_checks` (versioned results) and `disclosure_check_reviews` (only ever added to), plus `filings.edgar_items`.
- A new package, `openboardroom/quality/`, holds:
  - a business-day calendar
  - the season's scope and the meeting↔results-filing link
  - a registry of 11 checks: pure functions from stored data to an outcome and fixed-template evidence
  - a store that versions results and records reviews
  - the `obr quality check | review | show | report` commands
- No API calls. Two checks read cached text.

**Tech Stack:** Python 3.13, psycopg 3, dbmate, pytest with Testcontainers, uv, ruff, pyright strict.

**Spec:** `architecture/docs/specs/2026-11-30-vote-disclosure-checks-design.md` (approved 2026-11-30). Issue: OpenBoardroom/architecture#35.

## Global Constraints

- **Check ids and tiers:**
  - `required`: `results_timely`, `results_filed`, `frequency_decision_disclosed`, `vote_required_stated`, `vote_counting_stated`
  - `practice`: `results_machine_readable`, `vote_standard_plain`, `proxy_searchable`, `results_tagged`, `results_standalone`, `outcome_stated`
- **Outcomes:** `meets`, `misses`, `not_applicable`, `unclear`.
- **Review states:**
  - derived as `not_needed` for `meets` and `not_applicable`
  - otherwise the latest decision (`confirmed` or `dismissed`), or `pending` if there is none
  - only confirmed `misses` count as misses
- **Scope:**
  - meetings with `meeting_date < today` in the season (the meeting's year), special meetings included
  - their published items (`published_at` not null); withdrawn items are `not_applicable`; auditor ratification is `not_applicable` for `vote_required_stated` and `vote_standard_plain`
  - results filings linked to those meetings
  - a covered company with no such meeting is "not checked", with a reason, and is in no denominator
- **The meeting↔results-filing link:**
  1. the 8-K whose `vote_results` are for the meeting's items
  2. otherwise the first 8-K or 8-K/A filed in `[meeting_date, meeting_date + 30]`
  3. `unclear` if that filing also falls in another meeting's window
- **Deadlines:**
  - `results_timely` meets at 4 business days or fewer, excluding weekends and US federal holidays from a fixed table for 2025–2027
  - `frequency_decision_disclosed` allows 150 calendar days; when 150 days haven't passed, the result is `unclear`
- **`proxy_searchable`:** meets at 200 words per 10 KB of raw document or more.
- **Evidence** comes from per-check templates with only facts filled in. Never "violation", "failed to", "non-compliant" or "should".
- **Versioning:** a changed result makes a new row and marks the old one superseded, and reviews stay on the old row. An unchanged result is untouched.
- **Grants:** `pipeline_rw` gets select, insert and update on `disclosure_checks`, and select and insert on `disclosure_check_reviews`. `web_ro` gets nothing.
- **Commits:** `[BR-35] TYPE: message`, on branch `task/BR-35`.

## Review Focus

1. **A meeting with two results 8-Ks**, preliminary then final: `results_timely` uses the first, and nothing else double-counts. Test in Task 3.
2. **A re-run after a reviewer confirmed a miss, with the data unchanged:** no new row, and the confirmation stands. With the data changed: the old row and its review are kept, and the new row is `pending`. Test in Task 4.
3. **Batch review over a meeting where some items `meets`:** only that meeting's pending `misses` or `unclear` rows of that check get decisions. Test in Task 5.
4. **A company with no 2026 meeting stored** (a proxy out of scope): it appears under "not checked" and changes no denominator. Test in Task 6.
5. **Evidence wording:** no template, filled for any company, contains a judgment word. Test in Task 3.

---

### Task 1: Schema, and storing EDGAR's item tag

**Files:**
- Create: `db/migrations/20261130000001_disclosure_checks.sql`
- Modify: `db/schema.sql` (regenerate with `scripts/dump-schema.sh`); `openboardroom/pipeline/edgar_rows.py` (`insert_filing` writes `edgar_items`, and on conflict fills it where it is null); `openboardroom/pipeline/discover.py` (`add_filing` the same)
- Test: `tests/db/test_disclosure_checks_schema.py`, `tests/pipeline/test_discover.py`

**Interfaces:**
- Produces:
  - **`disclosure_checks`:** `id`, `check_id text`, `tier text check in ('required','practice')`, `season int`, `company_id`, `meeting_id`, `ballot_item_id`, `filing_id`, `outcome text check in (the four)`, `evidence text not null <> ''`, `source_url text`, `measured_at`, `superseded_at`
    - exactly one of `meeting_id`, `ballot_item_id` and `filing_id` is set
    - unique on `(check_id, meeting_id, ballot_item_id, filing_id) nulls not distinct where superseded_at is null`
  - **`disclosure_check_reviews`:** `id`, `disclosure_check_id`, `decision text check in ('confirmed','dismissed')`, `reviewer text not null <> ''`, `reason text not null <> ''`, `decided_at`
  - **`filings.edgar_items text`**

- [ ] **Step 1: Write the failing tests**
  - `test_one_subject_per_check_row`: a row with both `meeting_id` and `filing_id` raises `CheckViolation`
  - `test_one_live_row_per_check_and_subject`: a second live row raises `UniqueViolation`; it is allowed once the first has `superseded_at`
  - `test_review_needs_a_reason`: an empty `reason` raises `CheckViolation`
  - `test_web_ro_reads_neither_table`: both raise `InsufficientPrivilege`
  - `test_discover_stores_the_item_tag`: after discovering Apple, the 8-K `0001140361-26-006577` has `edgar_items == "5.07"`. Rerunning over a row with `edgar_items` null fills it in and leaves existing values alone.
- [ ] **Step 2: Run** `uv run pytest -q tests/db/test_disclosure_checks_schema.py tests/pipeline/test_discover.py`. Expected: FAIL.
- [ ] **Step 3: Write the migration** (its down drops both tables and the column), **the insert change, and the regenerated schema.**
- [ ] **Step 4: Run** `uv run pytest -q`, plus `dbmate up`, `down` and `up` locally. Expected: PASS and clean.
- [ ] **Step 5: Commit** `[BR-35] NEW: add disclosure check tables and store EDGAR's item tag`.

### Task 2: Calendar, scope, and the meeting↔filing link

**Files:**
- Create: `openboardroom/quality/calendar.py`, `openboardroom/quality/scope.py`
- Test: `tests/quality/test_calendar.py`, `tests/quality/test_scope.py`

**Interfaces:**
- Produces:
  - `FEDERAL_HOLIDAYS: frozenset[date]`, the observed dates for 2025–2027
  - `business_days_after(start: date, end: date) -> int`: business days in `(start, end]`
  - frozen dataclasses:
    - `Meeting(meeting_id, company_id, ticker, meeting_date, kind, proxy_filing_id, proxy_accession)`
    - `Item(ballot_item_id, meeting_id, company_id, number, title, category, status, vote_base, vote_threshold_pct, abstentions_count_against, vote_standard_text, source_url)`
    - `ResultsFiling(filing_id, company_id, accession, form, filed_at: date, stage, edgar_items, source_url, meeting_id: int | None, competing: bool)`
  - `meetings(conn, season, today) -> list[Meeting]`
  - `items(conn, season, today) -> list[Item]`
  - `results_filings(conn, season, today) -> list[ResultsFiling]`
  - `first_results_filing(conn, meeting: Meeting) -> ResultsFiling | None`
  - `not_checked(conn, season, today) -> list[tuple[str, str]]`: (ticker, reason), where reason is one of "no proxy discovered", "proxy out of scope" or "proxy not extracted"

- [ ] **Step 1: Write the failing tests**
  - `test_business_days`:
    - `business_days_after(date(2026,2,26), date(2026,3,4)) == 4`, and through `3,5` it is 5
    - across Memorial Day: `business_days_after(date(2026,5,22), date(2026,5,29)) == 4`
    - Christmas 2026 (Friday 2026-12-25) is in `FEDERAL_HOLIDAYS`
  - `test_scope_takes_held_meetings_and_published_items`:
    - seed a meeting with `meeting_date` before and one after `today`; only the first is in `meetings(...)`
    - an unpublished item isn't in `items(...)`
  - `test_link_prefers_vote_results_then_date`:
    - an 8-K with `vote_results` on the meeting's items links even when filed 40 days later
    - without results, the first 8-K or 8-K/A in 30 days links
    - when two meetings' windows both contain the filing, `competing is True`
  - `test_not_checked_reasons`:
    - a covered company with an `out_of_scope` 2026 DEF 14A and no meeting gives `("XYZ", "proxy out of scope")`
    - one with no 2026 proxy at all gives `"no proxy discovered"`
- [ ] **Step 2: Run.** Expected: FAIL (no module).
- [ ] **Step 3: Implement.** Write the holiday table by hand from the OPM federal holiday list, as observed dates. It's a small literal, with a comment citing OPM.
- [ ] **Step 4: Run** `uv run pytest -q tests/quality`. Expected: PASS.
- [ ] **Step 5: Commit** `[BR-35] NEW: add the season's scope and a business-day calendar`.

### Task 3: The check registry, with all 11 checks

**Files:**
- Create: `openboardroom/quality/checks.py`
- Test: `tests/quality/test_checks.py`

**Interfaces:**
- Consumes: Task 2's dataclasses, `business_days_after`, and `first_results_filing`.
- Produces:
  - `Outcome = Literal["meets","misses","not_applicable","unclear"]`
  - `CheckResult(outcome: Outcome, evidence: str, source_url: str | None)`
  - `Check(id: str, tier: Literal["required","practice"], subject: Literal["meeting","item","filing","proxy"], basis: str, evaluate: Callable[[psycopg.Connection, Any, CheckContext], CheckResult])`
  - `CheckContext(today: date, text_dir: Path, raw_dir: Path)`
  - `CHECKS: tuple[Check, ...]`, in the Global Constraints order
  - `BANNED_WORDS = ("violation", "failed to", "non-compliant", "should")`
- **Fixed evidence wording (tests pin these):**
  - `results_timely`: `"Results filed {filed} ({n} business days after the {meeting} meeting)"`
  - `results_filed`: `"No results filing found by {date}; searched 8-K and 8-K/A from {start}"`
  - `vote_required_stated`: `"No vote standard stated for item {number} ({title})"`
  - `results_tagged`: `"EDGAR item tag: {edgar_items}"`
  - `outcome_stated`: `"Outcome stated for item {number}"`, or `"No outcome stated for item {number}"`
  - `frequency_decision_disclosed`: `"No decision on say-on-pay frequency found within 150 days of the {meeting} meeting"`

- [ ] **Step 1: Write the failing tests**, one per check, against seeded data. The values come from the 2026 cases:
  - `results_timely`:
    - Apple's meeting 2026-02-24 with 8-K filed 2026-02-24 gives `meets` ("0 business days")
    - a filing on business day 5 gives `misses`
    - preliminary then final results use the first filing (Review Focus 1)
  - `results_filed`: an open `results_missing` note 30+ days old gives `misses`; a stored results filing gives `meets`
  - `frequency_decision_disclosed`:
    - a meeting with a `say_on_pay_frequency` item and 8-K text containing "the Board determined to hold an advisory vote on executive compensation every year" gives `meets`
    - no such text and 151 days passed gives `misses`
    - 100 days passed gives `unclear`
    - a meeting without the item gives `not_applicable`
  - `vote_required_stated`:
    - `vote_standard_text` null on a say-on-pay item gives `misses`, with evidence `"No vote standard stated for item 3 (Advisory Vote on Executive Compensation)"`
    - auditor ratification gives `not_applicable`
    - a withdrawn item gives `not_applicable`
  - `vote_counting_stated`: `abstentions_count_against` null with `vote_base` `votes_cast` gives `misses`; a `plurality` election gives `meets`
  - `results_machine_readable`: stage `reconciled` gives `meets`; `in_review` gives `unclear`
  - `vote_standard_plain`: `vote_base` `other` gives `misses`; `votes_cast` with 50 gives `meets`
  - `proxy_searchable`: cached raw 10 KB with text of 300 words gives `meets`; 50 words gives `misses`
  - `results_tagged`: tag `5.02,9.01` gives `misses`, evidence `"EDGAR item tag: 5.02,9.01"`; tag null gives `unclear`
  - `results_standalone`:
    - an 8-K gives `meets`
    - an 8-K/A whose text says "amends the Current Report on Form 8-K filed with the Securities and Exchange Commission on December 11, 2025" with no results filing on that date gives `misses`
    - an 8-K/A amending the company's earlier results 8-K gives `meets`
  - `outcome_stated`: `vote_results.outcome` null gives `misses`; a `not_presented` item gives `not_applicable`
  - `test_evidence_never_judges` (Review Focus 5): render every template with sample facts; none contains a `BANNED_WORDS` entry, in any case
  - `test_registry_matches_the_spec`: the ids and tiers, in order, as in Global Constraints
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** each `evaluate`. The phrase matches are compiled regexes, case-insensitive, and anything ambiguous returns `unclear`.
- [ ] **Step 4: Run** `uv run pytest -q tests/quality`. Expected: PASS.
- [ ] **Step 5: Commit** `[BR-35] NEW: add the 11 vote-disclosure checks`.

### Task 4: Running the checks, with versioned results

**Files:**
- Create: `openboardroom/quality/store.py`, `openboardroom/quality/run.py`
- Test: `tests/quality/test_run.py`

**Interfaces:**
- Consumes: `CHECKS`, `CheckContext`, and the scope functions.
- Produces:
  - `record(conn, check: Check, season: int, company_id: int, subject_column: str, subject_id: int, result: CheckResult) -> Literal["new","unchanged","changed"]`
  - `run_checks(conn, season: int, today: date, text_dir: Path, raw_dir: Path) -> RunResult(new: int, unchanged: int, changed: int, by_outcome: dict[str, int])`

- [ ] **Step 1: Write the failing tests**
  - `test_run_records_every_check_for_every_subject`: one seeded meeting with 2 items and a results 8-K gives the expected row count, `5 meeting/filing + 2×item checks + 1 proxy`, computed from the registry's subjects
  - `test_rerun_unchanged_keeps_rows_and_reviews` (Review Focus 2): run, confirm one miss (insert a review), run again; `unchanged == total`, and the review is still the latest for that row
  - `test_changed_result_supersedes`: change `vote_standard_text` from null to text and run again; the old row has `superseded_at` and keeps its review, and the new row is `meets` with no review
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Use one transaction per subject. A row counts as "changed" when its outcome, evidence or `source_url` differs.
- [ ] **Step 4: Run** `uv run pytest -q tests/quality`. Expected: PASS.
- [ ] **Step 5: Commit** `[BR-35] NEW: run the checks and version their results`.

### Task 5: Review, decisions, and batch decisions per meeting

**Files:**
- Modify: `openboardroom/quality/store.py`
- Test: `tests/quality/test_review.py`

**Interfaces:**
- Produces:
  - `pending(conn, season: int | None = None) -> list[PendingCheck]`, oldest first
  - `PendingCheck(id, check_id, tier, ticker, subject_label, outcome, evidence, source_url, meeting_id)`
  - `decide(conn, check_row_id: int, decision: Literal["confirmed","dismissed"], reviewer: str, reason: str) -> int`. It raises `QualityError` for a superseded row, or a row whose outcome is `meets` or `not_applicable`.
  - `decide_meeting(conn, meeting_id: int, check_id: str, decision, reviewer, reason) -> int`, returning the number of rows decided
  - `review_state(conn, check_row_id) -> str`

- [ ] **Step 1: Write the failing tests**
  - `test_decide_and_state`: a `misses` row is `pending`, then `confirmed` after `decide`; a later `decide(..., "dismissed")` makes it `dismissed`, and both reviews exist
  - `test_decide_refuses_passes_and_superseded`
  - `test_decide_meeting_only_touches_pending_misses` (Review Focus 3): 3 items, where one `meets` and two `misses`; `decide_meeting` returns 2 and the `meets` row has no review
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q tests/quality`. Expected: PASS.
- [ ] **Step 5: Commit** `[BR-35] NEW: confirm or dismiss check results, one at a time or per meeting`.

### Task 6: The `obr quality` commands and the report

**Files:**
- Create: `openboardroom/quality/cli.py`, `openboardroom/quality/report.py`
- Modify: `openboardroom/cli.py` (register)
- Test: `tests/quality/test_report.py`, `tests/quality/test_quality_cli.py`

**Interfaces:**
- Produces:
  - `tally(conn, season: int, today: date) -> Tally(rows: list[TallyRow], not_checked: list[tuple[str, str]])`
  - `TallyRow(check_id, tier, subjects, companies, meets, confirmed_misses, not_applicable, pending)`
  - **Commands:**
    - `obr quality check [--season YYYY]` prints `quality check: N new, N unchanged, N changed; meets N, misses N, not_applicable N, unclear N`
    - `obr quality review [--season]` is interactive: c confirm, d dismiss, m decide this check for the whole meeting, s skip, q quit. It needs `OBR_REVIEWER`, and the reason is required.
    - `obr quality show TICKER [--season]`
    - `obr quality report --season YYYY [--by-company]`

- [ ] **Step 1: Write the failing tests**
  - `test_tally_counts_only_confirmed_misses`: pending and dismissed misses aren't in `confirmed_misses`
  - `test_not_checked_stays_out_of_denominators` (Review Focus 4): a company with an out-of-scope proxy appears in `not_checked`, and no `TallyRow.companies` count includes it
  - `test_report_has_no_score`: the `--by-company` output has a row per company per check and no total or percent per company
  - CLI tests in the style of `tests/review/test_review_cli.py`:
    - the check summary line
    - review: confirm, then dismiss with a reason, then a blank reason refused, then `m` for a meeting
    - show
    - report
    - missing `OBR_REVIEWER` exits 1
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`, `uv run ruff check`, `uv run ruff format --check`, `uv run pyright`. Expected: all clean, with coverage of `openboardroom/quality` at 90% or more.
- [ ] **Step 5: Commit** `[BR-35] NEW: add the obr quality commands and season report`.

### Task 7: Docs and the 2026 run

**Files:** `README.md` (a "Vote-disclosure checks" section: tiers, outcomes, review, commands); `docs/extraction-sample-findings.md` (a "Vote-disclosure checks, 2026" section).

- [ ] **Step 1: Write the docs.**
- [ ] **Step 2: Run on the local database, with no API cost:**
  - `dbmate up`
  - `uv run obr discover --since 2026-01-01 --until <today>`, which fills in EDGAR item tags and any later 8-K/As (EDGAR only)
  - `uv run obr quality check --season 2026`
  - `uv run obr quality report --season 2026`

  Expected: every check has rows. Apple's results are `meets` for `results_timely`. Disney item 3 is a pending `misses` for `vote_required_stated`. Salesforce is a pending `misses` for `results_tagged`.
- [ ] **Step 3: Record** the counts, the pending reviews waiting for Quinn, and the not-checked list in the findings doc. Commit `[BR-35] UPDATE: record the first vote-disclosure check run`. Review itself is Quinn's.
