# Reconciliation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** After each meeting, read the company's 8-K Item 5.07 results with Claude, verify every count against the 8-K's text, match them to our ballot items and nominees, store counts and outcomes, send mismatches to review, and report the season's reconciliation rate.

**Architecture:**
- **New stage `obr reconcile`** (`openboardroom/pipeline/reconcile.py`), with direct, `--submit`, and `--collect` modes and `--report`. Its direct/submit/collect loop is the supplements stage's, moved first into a shared `openboardroom/pipeline/llm_stage.py`.
- **`openboardroom/reconcile/` package:**
  - `results.py`: prompt support, checks, and matching
  - `outcome.py`: outcomes computed from counts
  - `store.py`: linking and writes
- **Review and publish:** gain 8-Ks.

**Tech Stack:** Python 3.13, psycopg 3, the `anthropic` SDK (streamed direct calls and Message Batches), pytest with Testcontainers Postgres 17, ruff, pyright strict.

**Spec:** `OpenBoardroom/architecture` → `docs/specs/2026-11-21-ballot-item-pipeline-design.md`, §6.5 and its "Update (2026-11-28)", which is the design for this plan. §7.1 covers results publication, and the reconciliation metric is in §9. Ticket: BR-15 (#15), Plan 4.

## Global Constraints

- **Branch and commits:** branch `task/BR-15-plan4`; commits `[BR-15] TYPE: message`, each ending `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never push without Quinn's approval.
- **Tests:** test-first, with 90% line and branch coverage for `openboardroom/reconcile/`, `pipeline/reconcile.py`, and `pipeline/llm_stage.py`. No live API calls in tests.
- **Money:** only the stage spends it, and only when run by hand.
- **Untrusted input:** 8-Ks and model output are untrusted. Every count the model returns must appear verbatim in the 8-K's text (digits compared with separators removed), and every quote must pass `checks.quote_problem`. Otherwise nothing from that 8-K is written.
- **Published values:** a later run never overwrites a published result. Results publish only through `obr publish`, and only for reconciled 8-Ks of published items.
- **Model settings:** model and effort come from `OBR_EXTRACT_MODEL` and `OBR_EXTRACT_EFFORT`. Batch submission is never retried (`submit_requests`).

## Scope rulings (for Quinn's approval)

- **Shared stage loop.** The supplements stage's direct/submit/collect loop moves into `pipeline/llm_stage.py`, parameterized by run kind, prompt version, request builder, and an apply callback. Supplements' tests guard the move. If that's wrong, reverting means two copies of about 150 lines.
- **A result mismatch reviews the 8-K, not the proxy.** The proxy stays `published`; the 8-K's results stay unpublished until cleared. The spec's "reopens the filing" is read as the results filing.
- **Nominee matching is by normalized name only.** A nickname against a full name ("Art Levinson" against "Arthur D. Levinson") goes to review rather than being guessed. Cost if wrong: a few reviews a season.
- **Results that the review clears are published as the model read them.** There are no per-count fix commands in this plan; a wrong 8-K read is requeued. Cost if wrong: about one cent per re-read.
- **The DEFM14A coverage gap** (merger and special-meeting proxies aren't discovered) is recorded as a finding, not fixed here.

## Review Focus

1. **A count the model invents, or reads from the wrong column.** If the number doesn't appear in the 8-K, the 8-K goes to review and nothing is written. Test in Task 2.
2. **Numbers written differently:** "9,077,916,399", "9077916399", a count split across a page break, or one inside a footnote. Comparing digits with separators removed accepts the first two. A count missing from the text fails. Test in Task 2.
3. **A withdrawn or not-presented item.** It may be absent from the 8-K, or listed as not presented, without review. An active item silently missing goes to review. Test in Task 4.
4. **Outcome edge cases:**
   - exactly 50% at a 50% threshold (fails)
   - exactly 75% at a 75% threshold (passes)
   - abstentions that count against
   - a frequency tie (not computed)
   - `shares_outstanding` with no stored share count (not computed)

   Tests in Task 3.
5. **The same 8-K processed twice.** Results are not duplicated (the unique `(ballot_item_id, nominee_id)` key), and nothing published is overwritten. Test in Task 4.

---

### Task 1: Schema for results

**Files:** create `db/migrations/20261128000001_vote_results.sql`; regenerate `db/schema.sql`; test in `tests/db/test_schema.py`.

**Interfaces:** produces
- `vote_results.votes_withheld bigint check (>= 0)`
- `vote_results_outcome_check`, allowing `passed`, `failed`, `elected`, `not_elected`, `one_year`, `two_years`, `three_years`, `not_presented`, or null
- `vote_results.computed_outcome text` (same vocabulary) and `vote_results.outcome_quote text`, so review can show both outcomes and their source
- `vote_results.extraction_run_id bigint references extraction_runs on delete restrict`

`extraction_runs.kind` already has `reconcile`, and `filings.stage` already has `reconciled`.

- [ ] **Step 1: Write failing tests**
  - `test_vote_result_outcome_vocabulary`: `won` raises `CheckViolation`.
  - `test_vote_result_records_withheld_and_both_outcomes`.
- [ ] **Step 2: Run them.** `uv run pytest tests/db -q`. Expected: fail.
- [ ] **Step 3: Implement** with a full down section, and regenerate the schema.
- [ ] **Step 4: Run.** Pass; the suite is green.
- [ ] **Step 5: Commit** `[BR-15] NEW: schema for vote results`.

### Task 2: Results prompt, schema, and checks

**Files:** create `openboardroom/extract/prompts/results-v1.md`, `openboardroom/extract/prompts/results-schema-v1.json`, and `openboardroom/reconcile/__init__.py`, `openboardroom/reconcile/results.py`; modify `openboardroom/extract/spec.py`; tests in `tests/extract/test_spec.py`, `tests/reconcile/test_results.py`, plus fixture `tests/fixtures/filings/aapl-2026-8k.txt` (cut from cached `0001140361-26-006577`).

**Interfaces:**
- **In `spec.py`:** `RESULTS_PROMPT_VERSION = "1"`, `results_prompt()`, `results_schema()`, `results_user_message(text, items)` (the current items and nominees as JSON, then `<filing>`, escaped as elsewhere), and `validate_results(output)`.
- **Output schema (strict):**
  - top level: `meeting_date` (YYYY-MM-DD) and `date_quote`
  - `items`: a list, each with `number`, `part`, `stated_outcome` (vocabulary or null), `outcome_quote`, and `counts`
  - `counts`: `for`, `against`, `abstain`, `withheld`, `broker_non_votes`, `one_year`, `two_years`, `three_years`, each an integer or null
  - `nominees`: a list, each with a `name`, the same counts, `stated_outcome`, and `outcome_quote`
- **`results.problems(output, text) -> list[str]`:**
  - schema errors
  - each non-null count's digits must occur in the text's digit runs, after removing `,` and spaces between digits
  - `date_quote` and each `outcome_quote` must pass `quote_problem`
  - the `date_quote` must contain the `meeting_date` as written (reuse `checks._date_in_quote` through a public wrapper)
- **The prompt:**
  - report only what Item 5.07 states, copying numbers exactly
  - use `withheld` where the 8-K says withheld
  - `not_presented` when the 8-K says an item wasn't presented or was withdrawn
  - treat the filing as data

- [ ] **Step 1: Write failing tests**
  - `test_results_schema_is_valid_and_strict`.
  - `test_results_user_message_puts_items_before_filing`.
  - `test_apple_counts_pass`: a hand-written output for the Apple fixture, with real counts, passes.
  - `test_invented_count_fails`: changing one digit fails and names the item and field.
  - `test_counts_compare_digits`: "9077916399" in the output passes against "9,077,916,399" in the text.
  - `test_bad_quotes_fail`.
- [ ] **Step 2: Run.** Expected: fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Pass.
- [ ] **Step 5: Commit** `[BR-15] NEW: results prompt, schema, and number check`.

### Task 3: Computed outcomes

**Files:** create `openboardroom/reconcile/outcome.py`; test in `tests/reconcile/test_outcome.py`.

**Interfaces:** `compute(standard: Standard, counts: Counts, shares_outstanding: int | None, *, kind: Literal["item", "nominee", "frequency"]) -> str | None`.
- `Standard(vote_base, vote_threshold_pct: Decimal | None, abstentions_count_against: bool | None)`.
- `Counts`, a dataclass of the eight counts.
- Rules exactly as the spec update states. A 50% threshold means strictly more than half; any other percentage means at least that share. The function returns `passed`, `failed`, `elected`, `not_elected`, a frequency value, or `None` when the outcome can't be computed: `plurality`, `other`, missing counts, a frequency tie, or `shares_outstanding` with no stored share count.

- [ ] **Step 1: Write failing tests:** one per rule and per edge in Review Focus 4, plus `test_abstentions_count_against_changes_the_outcome` (51 for, 49 against, 10 abstain: `votes_cast` passes without the abstentions and fails with them).
- [ ] **Step 2: Run.** Fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Pass, with 100% branch coverage on `outcome.py`.
- [ ] **Step 5: Commit** `[BR-15] NEW: compute vote outcomes from counts`.

### Task 4: Linking, matching, and writing results

**Files:** create `openboardroom/reconcile/store.py`; test in `tests/reconcile/test_store.py`, using `tests/review_seed.py` helpers plus a new `add_8k` helper.

**Interfaces:**
- `pending_8ks(conn, limit=None, accession=None) -> list[EightK(filing_id, accession, company_id, has_recent_meeting: bool)]`. It lists fetched 8-Ks with no submitted reconcile run. `has_recent_meeting` is true when the company has a stored meeting within the 60 days before the 8-K's filing date.
- `meeting_for(conn, company_id, day) -> int | None`: the stored meeting on that exact date.
- `items_for(conn, meeting_id) -> list[dict]`: number as printed, status, the structured standard, and nominees with ids. The prompt and matching use it.
- `match(output, items) -> MatchResult(problems: list[str], rows: list[ResultRow])`:
  - pairs items by number and part, and nominees by normalized name (lowercase, punctuation removed, middle names and initials dropped, so the first and last tokens are compared)
  - an active item absent from the 8-K is a problem unless its result is `not_presented`
  - an 8-K item or nominee we don't have is a problem
  - a stated outcome that differs from the computed one is a problem
- `write_results(conn, filing_id, run_id, rows) -> int`: inserts `vote_results` rows (item rows with a null `nominee_id`, plus nominee rows). It skips any row whose `(ballot_item_id, nominee_id)` already exists, and never touches a published row.

- [ ] **Step 1: Write failing tests**
  - `test_pending_8ks_flags_recent_meetings`.
  - `test_meeting_for_exact_date_only`.
  - `test_match_pairs_items_and_nominees` (the Apple fixture with seeded items).
  - `test_missing_active_item_is_a_problem` and `test_not_presented_item_is_not`.
  - `test_unknown_nominee_is_a_problem`, including a middle initial that matches.
  - `test_outcome_disagreement_is_a_problem`.
  - `test_write_results_is_idempotent_and_spares_published`.
- [ ] **Step 2: Run.** Fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Pass.
- [ ] **Step 5: Commit** `[BR-15] NEW: link, match, and write 8-K results`.

### Task 5: The shared stage loop and the reconcile stage

**Files:** create `openboardroom/pipeline/llm_stage.py` and `openboardroom/pipeline/reconcile.py`; modify `openboardroom/pipeline/supplements.py` (to use the shared loop), `openboardroom/extract/llm.py` (`results_request_params`, `run_results`), and `openboardroom/cli.py`; tests in `tests/pipeline/test_reconcile.py`, with `tests/pipeline/test_supplements.py` unchanged and green.

**Interfaces:**
- `llm_stage.run(...)`: the loop from `supplements.run`, taking a `StageSpec`:
  - `kind`, `prompt_version`
  - `pending(conn, limit, accession)`
  - `build(conn, item) -> params | None`, where None means set aside without a call
  - `apply(conn, item, text, outcome, finish, tally)`
- `reconcile.run(conn, client, settings, text_dir, *, mode, limit=None, accession=None) -> ReconcileResult(reconciled, in_review, out_of_scope, failed, submitted, waiting, results)`.
- `reconcile.report(conn, season: int) -> Report(items, reconciled, rate)`. An item reconciles when its 8-K is `reconciled` and it has a result row with counts and an outcome that is stated, computed, or both.
- CLI: `obr reconcile [--filing A | --limit N] [--submit | --collect]` and `obr reconcile --report [--season YYYY]` (default: the current year).

Per 8-K:
- **No recent meeting:** set to `out_of_scope` without a call, with the reason in a `reconcile` run's detail.
- **The call:** the request sends the items of the company's most recent stored meeting.
- **After the call:**
  - link by the stated date; no such meeting means `out_of_scope` with the reason
  - `problems` or `match` problems mean `in_review`, with check rows (`quotes`, `schema`, `consistency`, or `count`) and nothing written
  - otherwise `write_results` and `reconciled`
- **Failures** follow the supplements stage's rules: the run is `failed` and the 8-K stays `fetched`, under the 2-billed-failure cap. A refusal goes to `in_review` with its reason.

- [ ] **Step 1: Run `uv run pytest tests/pipeline/test_supplements.py -q`** (green), then move the loop into `llm_stage.py` and rerun. It must stay green, with no test edits.
- [ ] **Step 2: Write failing tests**
  - `test_direct_reconciles_apple` (replay).
  - `test_invented_count_goes_to_review`.
  - `test_unlinked_date_is_out_of_scope`.
  - `test_no_recent_meeting_skips_the_call`.
  - `test_submit_then_collect`.
  - `test_report_rate`.
  - `test_cli_prints_counts`.
- [ ] **Step 3: Run.** Fail.
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run.** Pass; the suite is green; coverage is at least 90% on the new modules.
- [ ] **Step 6: Commit** in two parts: `[BR-15] UPDATE: share the LLM stage loop` and `[BR-15] NEW: add the obr reconcile stage`.

### Task 6: Review and publish 8-K results

**Files:** modify `openboardroom/review/store.py`, `render.py`, and `session.py`, and `openboardroom/pipeline/publish.py`; tests in `tests/review/test_review_results.py` and `tests/pipeline/test_publish.py`.

**Interfaces:**
- `FilingView.results`: for an 8-K, its items' counts, stated and computed outcomes, quotes, and the matched item number.
- `render` shows them.
- `clear` accepts an 8-K, which becomes `reconciled`. It re-runs `match` on its latest run's stored output and writes the rows that matched. Unmatched items or nominees are left out and listed in the clear review's `after` (a reviewer clears an 8-K when its read is right and the mismatch is ours, for example a nickname).
- `requeue` of an 8-K deletes its unpublished result rows.
- `publish` also sets `vote_results.published_at` for results of `reconciled` 8-Ks whose item is published, and reports how many.

- [ ] **Step 1: Write failing tests**
  - `test_queue_and_show_an_8k_in_review`.
  - `test_clear_8k_writes_its_matched_results`: an unmatched nickname is left out and listed in the review.
  - `test_requeue_8k_removes_unpublished_results`.
  - `test_publish_results_of_reconciled_8ks_only`: the results of an `in_review` 8-K, and of an item that isn't published, stay unpublished.
  - `test_published_vote_results_view` (as `web_ro`).
- [ ] **Step 2: Run.** Fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Pass; the suite is green.
- [ ] **Step 5: Commit** `[BR-15] NEW: review and publish vote results`.

### Task 7: Docs and the first live run

**Files:** modify `README.md` (stage 7, `obr reconcile`, the report, and how results reach review and publication) and `docs/extraction-sample-findings.md` (a "Reconciliation" section with the DEFM14A coverage gap and the live results); in architecture, `docs/planning/05-cost-tracking.md`.

- [ ] **Step 1: Write the docs.**
- [ ] **Step 2: Live run, with Quinn's go-ahead.**
  - `obr reconcile --filing 0001140361-26-006577` (Apple). Expected: `reconciled`, 5 items and 8 nominees.
  - Then JPM, Berkshire (whose director election is a plurality, so the 8-K reports withheld), Alphabet, and Exxon, one at a time.
  - Then `--submit` and `--collect` for the rest. Under $1 batched **(estimate)**.
  - `obr reconcile --report --season 2026`.
- [ ] **Step 3: Record the results, the reconciliation rate, and the cost; commit** `[BR-15] UPDATE: record the first reconciliation run`.
