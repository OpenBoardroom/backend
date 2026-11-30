# Publishing Vote-Disclosure Findings: Backend (BR-35, part C) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give confirmed vote-disclosure misses a public identity and status history (verified, resolved, disputed, withdrawn), add a dispute workflow, and expose public views. Unverified results appear only as anonymous counts. This is the backend half of part C; the frontend pages follow #47.

**Architecture:**
- **A finding** is the check-and-subject pair a person first confirmed, stored in `disclosure_findings` with a stable id.
- **Status changes** are rows in `disclosure_finding_events`, which is only ever added to. The current status is the latest event. The events come from three places:
  - review decisions (`decide`)
  - the check run (resolution)
  - dispute commands
- **Public views** read the findings, the events and the part A results. `web_ro` reads those views only.

**Tech Stack:** Python 3.13, psycopg 3, dbmate, pytest with Testcontainers, uv, ruff, pyright strict.

**Spec:** `architecture/docs/specs/2026-11-30-vote-disclosure-findings-design.md` (approved 2026-11-30); `architecture/docs/adr/0004-publish-verified-vote-disclosure-findings.md` (accepted). Builds on part A, in `openboardroom/quality/`.

## Global Constraints

- **Statuses:** `verified`, `resolved`, `disputed` and `withdrawn`. A result row that was never confirmed is never named.
- **History rules:**
  - A confirmation stands for its check and subject until a person dismisses it (`withdrawn`), or a later result `meets` (`resolved`).
  - A replacement `misses`, `unclear` or `not_applicable` row, or the subject leaving scope, doesn't change the public status.
  - The public evidence is the confirmed row's evidence.
  - A finding can return to `verified`.
  - Every change is an event with a date.
- **Disputes** point at a finding.
  - Their `raised_by` is one of `company`, `public` or `reviewer`.
  - Closing one gives an `outcome` of `upheld` (a `verified` event) or `withdrawn` (a `dismissed` review on the finding's latest confirmed row, plus a `withdrawn` event).
- **Reserved:** `disclosure_reports` (finding, `channel`, `reported_at`), with no command and no view.
- **Public views:** `published_disclosure_findings`, `published_disclosure_finding_events`, `published_disclosure_counts` and `published_disclosure_checks`. `web_ro` gets select on these only.
- **Counts per season and check:**
  - The **partition** is `meets`, `not_applicable`, `awaiting_review`, `dismissed`, `verified` and `disputed`. These are live result rows bucketed by outcome, review state and finding status, and they sum to `subjects`.
  - Beside the partition: `resolved` and `withdrawn` (finding counts) and `companies`.
- **Company pages get no pass counts.** That's frontend, but the views must not offer per-company pass counts.
- **Commits** use `[BR-35] TYPE: message`, on branch `task/BR-35-c`.

## Review Focus

1. **A confirmed row replaced by a new pending `misses` row** (changed wording): the finding stays `verified` and the public evidence is still the confirmed row's. The new row is in the review queue. Test in Task 2.
2. **A miss dismissed without ever being confirmed:** no finding and no name. It's counted under `dismissed`. Test in Task 3.
3. **Resolved, then a new miss confirmed:** the status is `verified` again, and the history lists verified, resolved, verified. Test in Task 2.
4. **A dispute open while the confirmed row is replaced,** then closed as withdrawn: the dispute stays attached, the dismissal goes on the finding's latest confirmed row, and the status is `withdrawn`. Test in Task 2.
5. **The counts partition** sums to `subjects` for every check and season. Test in Task 3.

---

### Task 1: Schema

**Files:**
- Create: `db/migrations/20261130000002_disclosure_findings.sql`
- Modify: `db/schema.sql` (regenerate)
- Test: `tests/db/test_disclosure_findings_schema.py`

**Interfaces:**
- Produces these tables:
  - **`disclosure_findings`:** `id`, `check_id`, `tier`, `season`, `company_id`, `meeting_id`, `ballot_item_id`, `filing_id` (exactly one subject set), `first_verified_at`. Unique on (check, subject), `nulls not distinct`.
  - **`disclosure_finding_events`:** `id`, `finding_id`, `status` (one of the 4), `at`, `disclosure_check_id` (the row whose evidence applies), `reason` (required for `withdrawn` and for `disputed`), `actor` (reviewer, or `pipeline` for a resolution).
  - **`disclosure_disputes`:** `id`, `finding_id`, `raised_by`, `summary` (not blank), `received_at`, `closed_at`, `outcome`, `close_reason`. `outcome` and `closed_at` are both null or both set.
  - **`disclosure_reports`:** `id`, `finding_id`, `channel` (not blank), `reported_at`.
  - **`disclosure_check_definitions`:** `check_id` (primary key), `tier`, `phase`, `subject`, `basis`.
- **Grants:** `pipeline_rw` gets select and insert on all five, plus update on `disclosure_disputes(closed_at, outcome, close_reason)` and on `disclosure_check_definitions`. `web_ro` gets nothing on the tables (views come in Task 3).

- [ ] **Step 1: Write the failing tests**
  - `test_one_finding_per_check_and_subject`: `UniqueViolation`
  - `test_withdrawn_event_needs_a_reason`: `CheckViolation`
  - `test_dispute_outcome_and_close_go_together`: `CheckViolation`
  - `test_web_ro_reads_no_finding_table`: parametrized over the 5 tables, each raising `InsufficientPrivilege`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Write the migration** (its down drops the five tables) **and regenerate `db/schema.sql`.**
- [ ] **Step 4: Run** `uv run pytest -q`, plus `dbmate up`, `down` and `up` locally. Expected: PASS and clean.
- [ ] **Step 5: Commit** `[BR-35] NEW: add tables for public findings, their events, and disputes`.

### Task 2: Finding status: confirmations, dismissals, resolutions, disputes

**Files:**
- Create: `openboardroom/quality/findings.py`
- Modify:
  - `openboardroom/quality/store.py`: `decide` calls `on_decision` inside the same transaction
  - `openboardroom/quality/run.py`: after recording each result, call `on_result`
- Test: `tests/quality/test_findings.py`

**Interfaces:**
- Consumes: `decide`, `record` and `run_checks` (part A).
- Produces:
  - `FindingStatus = Literal["verified", "resolved", "disputed", "withdrawn"]`
  - `on_decision(conn, check_row_id: int, decision: Decision, reviewer: str, reason: str) -> None`:
    - a `confirmed` miss creates the finding if it's new, and adds `verified` unless the latest event is already `verified` on that row
    - a `dismissed` row of a finding whose status isn't `withdrawn` adds `withdrawn` with the reason
    - a `dismissed` row with no finding does nothing
  - `on_result(conn, check: Check, subject_column: SubjectColumn, subject_id: int, outcome: Outcome, check_row_id: int) -> None`: when a finding exists for the check and subject, its status is `verified` or `disputed`, and the outcome is `meets`, it adds `resolved` (actor `pipeline`, evidence row `check_row_id`)
  - `status(conn, finding_id: int) -> FindingStatus`
  - `history(conn, finding_id: int) -> list[tuple[FindingStatus, datetime, str | None]]`
  - `open_dispute(conn, finding_id: int, raised_by: str, summary: str, reviewer: str) -> int`: adds `disputed`, with the summary as the event reason
  - `close_dispute(conn, dispute_id: int, outcome: Literal["upheld","withdrawn"], reviewer: str, reason: str) -> None`
  - `finding_for(conn, check_row_id: int) -> int | None`
  - `FindingError(ValueError)`

- [ ] **Step 1: Write the failing tests**, on seeded part A rows: Disney item 3's `vote_required_stated` miss, and Salesforce's `results_tagged` miss.
  - `test_confirming_creates_a_verified_finding`: `status == "verified"`, `first_verified_at` set, `history` has one entry
  - `test_dismissing_an_unconfirmed_miss_creates_nothing` (Review Focus 2): `finding_for(...) is None`
  - `test_dismissing_a_confirmed_finding_withdraws_it`: the status is `withdrawn` with the reason, and the finding still exists
  - `test_replacement_rows_keep_the_status` (Review Focus 1):
    - change the evidence wording and run again
    - the status is still `verified`, and the latest event's `disclosure_check_id` is the confirmed row
    - the new row is `pending` in `pending()`
  - `test_meets_resolves_and_a_new_miss_reverifies` (Review Focus 3): the history statuses are `["verified", "resolved", "verified"]`
  - `test_dispute_lifecycle`:
    - open gives `disputed`
    - close as `upheld` gives `verified`
    - open again and close as `withdrawn` gives `withdrawn`, with a `dismissed` review on the confirmed row
    - closing a closed dispute raises `FindingError`
  - `test_dispute_survives_row_replacement` (Review Focus 4): open, replace the row through a re-run, then close as `withdrawn`. The dismissal lands on the finding's latest confirmed row.
  - `test_disputes_need_a_live_public_finding`: disputing a `withdrawn` finding raises `FindingError`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS. Part A's tests stay green: `decide` and `run_checks` behave the same where no finding exists.
- [ ] **Step 5: Commit** `[BR-35] NEW: track public finding statuses and disputes`.

### Task 3: Check definitions and public views

**Files:**
- Create: `db/migrations/20261130000003_disclosure_views.sql`
- Modify:
  - `openboardroom/quality/run.py`: upsert `CHECKS` into `disclosure_check_definitions` at the start of a run
  - `tests/contract/views.json`
  - `db/schema.sql`
- Test: `tests/db/test_disclosure_views.py`

**Interfaces:**
- Produces these views, granted to `web_ro`:
  - **`published_disclosure_findings`:** `finding_id`, `season`, `ticker`, `company_name`, `check_id`, `tier`, `subject_label`, `meeting_date`, `accession`, `status`, `status_at`, `status_reason`, `first_verified_at`, `evidence`, `source_url`, `resolution_evidence`.
    - `evidence` comes from the latest confirmed row.
    - `resolution_evidence` comes from the `resolved` event's row, when the status is `resolved`.
  - **`published_disclosure_finding_events`:** `finding_id`, `status`, `at`, `reason`.
  - **`published_disclosure_counts`:** `season`, `check_id`, `tier`, `subjects`, `companies`, `meets`, `not_applicable`, `awaiting_review`, `dismissed`, `verified`, `disputed`, `resolved`, `withdrawn`, `upcoming_meetings`.
  - **`published_disclosure_checks`:** `check_id`, `tier`, `phase`, `subject`, `basis`.

- [ ] **Step 1: Write the failing tests** (as `web_ro`, in the style of `tests/db/test_views.py`):
  - `test_unverified_results_never_named`: seed pending, dismissed-only and `meets` rows for a company. `published_disclosure_findings` has no rows for it.
  - `test_findings_view_shows_status_and_confirmed_evidence`: a verified, a resolved, a disputed and a withdrawn finding appear with the right `status` and `status_reason`. The resolved one has `resolution_evidence`.
  - `test_counts_partition_sums` (Review Focus 2 and 5): for each row of `published_disclosure_counts`, `meets + not_applicable + awaiting_review + dismissed + verified + disputed == subjects`. A dismissed-only miss counts under `dismissed`.
  - `test_counts_offer_no_company_columns`: the column set equals the contract and has no `ticker`
  - `test_definitions_follow_the_registry`: after `run_checks`, `published_disclosure_checks` lists the 11 checks with their `basis`
  - `views.json` adds the four views' columns. The existing contract test then fails until the views exist.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Write the migration** (security-barrier views, as in `20261121000003_published_views.sql`, and a down that drops them), **the upsert, and the regenerated schema.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit** `[BR-35] NEW: publish findings, their history, anonymous counts, and check definitions`.

### Task 4: Dispute commands, docs, and a dry run

**Files:**
- Modify:
  - `openboardroom/quality/cli.py`:
    - `obr quality dispute open FINDING_ID --raised-by company|public|reviewer --summary TEXT`
    - `obr quality dispute close DISPUTE_ID --outcome upheld|withdrawn --reason TEXT`
    - both need `OBR_REVIEWER`
    - `show` prints each finding's id and status
  - `README.md`: findings, statuses and disputes
  - `docs/extraction-sample-findings.md`
- Test: `tests/quality/test_quality_cli.py`

- [ ] **Step 1: Write the failing tests:**
  - `test_dispute_commands`: open, then close through `main([...])`, with the functions faked as in the existing CLI tests. They print `dispute N opened on finding M` and `dispute N closed: withdrawn`.
  - A missing `OBR_REVIEWER` exits 1.
  - A blank `--summary` or `--reason` is refused.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement, then write the docs.**
- [ ] **Step 4: Run** `uv run pytest -q`, `ruff check`, `ruff format --check`, `pyright`. Expected: all clean, with `openboardroom/quality` coverage at 90% or more.
- [ ] **Step 5: Dry run on the local database:** `dbmate up`, `obr quality check --season 2026`, then query the four views as `web_ro`.
  - Expected: no findings yet, since #42 hasn't started.
  - The counts' `awaiting_review` equals the 86 pending.
  - The partition sums.
  - Record this in the findings doc and commit `[BR-35] UPDATE: document public findings and record the dry run`.
