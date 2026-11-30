# Refining Two Vote-Disclosure Checks (BR-45) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `vote_counting_stated` check every part of Schedule 14A Item 21(b) that applies to each item, and make `frequency_decision_disclosed` search 10-Qs, 10-Ks and proxies against Item 5.07(d)'s real deadline. The first needs a new, small voting-procedures model read; the second needs wider discovery and a record of how far discovery has searched.

**Architecture:**
- **A new LLM stage, `obr procedures`,** on the shared `llm_stage` loop, as supplements and reconcile use. It selects each proxy's vote-counting passages and sends them with the stored items. It stores per-item effects with verified quotes, plus the Rule 14a-8 proposal deadline.
- **The two checks** read those stored rows and the new discovery data.

**Tech Stack:** Python 3.13, psycopg 3, dbmate, the Anthropic SDK (streamed calls and Message Batches), pytest with Testcontainers and `llm_replay`, uv, ruff, pyright strict.

**Spec:** `architecture/docs/specs/2026-11-30-check-refinements-design.md` (approved 2026-11-30). Issue: OpenBoardroom/architecture#45.

## Global Constraints

- **Effects:** `counted_against`, `no_effect`, `not_counted`, `counted_for_quorum_only`, `not_applicable` and `not_stated`. Every effect except `not_stated` carries a quote found word for word in the proxy text.
- **Which parts apply is decided in code:**
  - withheld votes only when `vote_base = 'plurality'`
  - abstentions for every item except plurality elections
  - broker non-votes for every item, where a `not_applicable` must quote the proxy saying brokers may vote
- **The read's items:** published and not withdrawn, each with number, title, category and vote base. Every item sent appears once in the output.
- **The deadline:** the Rule 14a-8 deadline stated in this meeting's proxy. Its quote states the date and contains "14a-8", "proxy statement" or "proxy materials". The 14a-19 and advance-notice deadlines are excluded.
- **Passages:** windows around "broker non-vote", "abstain", "abstention", "withh", "vote required", "votes required", "required vote" and "effect of", plus "shareholder proposal(s)" near "deadline", "must be received" or "14a-8". Overlaps merge, and the total is capped at about 8,000 words.
- **The frequency limit** is the earlier of `meeting_date + 150` and `proposal_deadline − 60`. Without a deadline it is 150 days, and the evidence says so. The search reads 8-K, 8-K/A, 10-Q, 10-K and DEF 14A filed in `[meeting_date, limit]`.
  - It's `unclear` while `today <= limit`, while discovery's `polled_through < limit`, or if a filing in the window has no text.
- **Forms:** `filings.form` adds `10-Q` and `10-K`. Discovery collects them only for meetings with a `say_on_pay_frequency` item, filed within 150 days after the meeting.
- **API calls:** prompt `procedures-v1.md` and schema `procedures-schema-v1.json`, run kind `procedures`. Paid runs need Quinn's go-ahead. The estimate is about $2 per season batched.
- **Commits:** `[BR-45] TYPE: message`, on branch `task/BR-45`.

## Review Focus

1. **A proxy that explains counting once for all proposals,** in a general section: the model must apply it to each item, and each item's quote can be the same general sentence. Test in Task 2, with a single shared quote passing the quote check for several items.
2. **A plurality election with no abstain option:** abstentions don't apply, withheld votes do, and broker non-votes still do. Test in Task 4.
3. **A routine auditor item where the proxy says brokers may vote:** broker non-votes are `not_applicable` with a verified quote, and the item meets. With no such quote, it misses. Test in Task 4.
4. **The proposal deadline quote naming the 14a-19 or advance-notice deadline instead:** rejected by the deadline check, so the read goes to review. Test in Task 2.
5. **A frequency meeting whose company discovery searched only part of the window:** `unclear`, never `misses`. Test in Task 5.

---

### Task 1: Schema

**Files:**
- Create: `db/migrations/20261130000004_vote_procedures.sql`
- Modify: `db/schema.sql` (regenerate)
- Test: `tests/db/test_procedures_schema.py`

**Interfaces:**
- **`filings.form`** adds `10-Q` and `10-K`. The down migration refuses while any exist.
- **`extraction_runs.kind`** adds `procedures`.
- **`item_vote_procedures`:**
  - `ballot_item_id` (unique), `extraction_run_id`
  - `abstentions_effect`, `abstentions_quote`, `broker_non_votes_effect`, `broker_non_votes_quote`, `withheld_effect`, `withheld_quote`
  - A check on the effect values. Each quote is required when its effect is set and isn't `not_stated`. Withheld may be null when it doesn't apply.
- **`meetings`** adds `proposal_deadline date` and `proposal_deadline_quote text`, set together.
- **`discovery_coverage`:** `company_id` (primary key), `polled_through date not null`.
- **Grants:** `pipeline_rw` gets select, insert and update on the new table and columns. `web_ro` gets nothing.

- [ ] **Step 1: Write the failing tests**
  - `test_10q_and_10k_forms_allowed`
  - `test_effect_needs_its_quote`: `CheckViolation`
  - `test_deadline_and_quote_go_together`: `CheckViolation`
  - `test_procedures_run_kind`
  - `test_web_ro_reads_neither`: `InsufficientPrivilege` on `item_vote_procedures` and on `discovery_coverage`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Write the migration and regenerate the schema.**
- [ ] **Step 4: Run** `uv run pytest -q`. Then run, on the local database and chained so it stops on failure: `dbmate up && dbmate down && dbmate up`. Expected: PASS and clean.
- [ ] **Step 5: Commit** `[BR-45] NEW: add tables for voting procedures and discovery coverage`.

### Task 2: Passages, prompt, and output checks

**Files:**
- Create:
  - `openboardroom/procedures/__init__.py`
  - `openboardroom/procedures/passages.py`
  - `openboardroom/procedures/checks.py`
  - `openboardroom/extract/prompts/procedures-v1.md`
  - `openboardroom/extract/prompts/procedures-schema-v1.json`
- Modify: `openboardroom/extract/spec.py` (adding `PROCEDURES_PROMPT_VERSION = "1"`, `procedures_prompt()`, `procedures_schema()`, `procedures_user_message(passages, items)`, `validate_procedures(output)`), `openboardroom/extract/llm.py` (adding `procedures_request_params(settings, passages, items)`)
- Test: `tests/procedures/test_passages.py`, `tests/procedures/test_procedures_checks.py`. The fixture is the cached Alphabet 2026 proxy, `tests/fixtures/filings/googl-2026-def14a.txt`.

**Interfaces:**
- `select_passages(text: str, max_words: int = 8000) -> str`
- `problems(output: object, text: str, items: list[dict[str, object]]) -> list[str]`, which returns:
  - schema errors
  - an effect other than `not_stated` whose quote isn't found
  - an item missing or repeated
  - a deadline quote without the date, or without "14a-8", "proxy statement" or "proxy materials"
  - a deadline quote naming "14a-19" or "advance notice"
- **Output schema:**
  - `items[]`: `number`, `part`, then `abstentions`, `broker_non_votes` and `withheld`, each `{effect, quote}` or null
  - `proposal_deadline`: `{date, quote}` or null

- [ ] **Step 1: Write the failing tests**
  - `test_passages_find_the_voting_sections`: selecting from the Alphabet proxy keeps its "broker non-vote" and abstention sentences and its 14a-8 deadline sentence, and stays at 8,000 words or fewer
  - `test_passages_merge_overlaps_and_cap`: synthetic text with many hits stays under the cap, with no duplicated passage
  - `test_good_read_passes`: a hand-written read with real Alphabet quotes gives `problems(...) == []`
  - `test_shared_general_quote_is_fine` (Review Focus 1): three items quoting the same general sentence give no problems
  - `test_invented_quote_fails`: `"item 2: broker_non_votes quote not found"`
  - `test_missing_and_repeated_items_fail`
  - `test_deadline_must_be_the_14a8_one` (Review Focus 4): a quote that only mentions "advance notice" or "14a-19" gives `"proposal_deadline quote is not the Rule 14a-8 deadline"`, and a quote without the date fails
  - `test_request_params_shape`: `procedures_request_params` has the strict schema and the items in the user message
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, writing the prompt as instructions plus the effect definitions, and the schema as strict.
- [ ] **Step 4: Run** `uv run pytest -q tests/procedures`. Expected: PASS.
- [ ] **Step 5: Commit** `[BR-45] NEW: select voting-procedure passages and check a procedures read`.

### Task 3: The `obr procedures` stage

**Files:**
- Create: `openboardroom/pipeline/procedures.py` (a `StageSpec` for `llm_stage`, `run`, CLI `register`)
- Modify: `openboardroom/cli.py` (register it)
- Test: `tests/pipeline/test_procedures.py`, using `llm_replay` and mocked Message Batches, as `test_supplements.py` does

**Interfaces:**
- `run(conn, client, settings, text_dir, *, mode, limit=None, accession=None) -> ProceduresResult(read, in_review, failed, submitted, waiting, errors)`
- **Pending proxies:** published DEF 14As with no `procedures` run at the current prompt version.
- **A read that passes** writes `item_vote_procedures` rows and the meeting's deadline, and marks the run succeeded. Problems give check rows and send it to review, with nothing written. The filing's stage isn't changed.
- **CLI:** `obr procedures [--filing|--limit] [--submit|--collect]`, which prints `procedures: N read, N in review, N failed, N submitted, N waiting`.

- [ ] **Step 1: Write the failing tests**
  - `test_direct_read_writes_rows_and_deadline`
  - `test_problem_read_goes_to_review_and_writes_nothing`
  - `test_submit_then_collect`
  - `test_refusal_and_billed_failure_cap` (as in supplements)
  - `test_rerun_skips_read_proxies`
  - `test_cli_prints_counts`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement it on `llm_stage`.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit** `[BR-45] NEW: add the obr procedures stage`.

### Task 4: `vote_counting_stated`, new measure

**Files:**
- Modify: `openboardroom/quality/checks.py` (`_vote_counting` reads `item_vote_procedures`; new evidence templates)
- Test: `tests/quality/test_quality_checks.py`

**Interfaces:**
- **New evidence wording:**
  - `"No treatment of {parts} stated for item {number} ({title})"`, where `{parts}` joins the parts that are `not_stated` with "and" (e.g. "broker non-votes and withheld votes")
  - `"Treatment of {parts} stated for item {number}"`
  - `"No voting-procedures read for item {number}"` (unclear)

- [ ] **Step 1: Write the failing tests** (replacing the old abstentions-only test):
  - `test_counting_meets_when_every_applicable_part_is_stated`
  - `test_counting_misses_names_what_is_missing`: broker non-votes `not_stated` gives `"No treatment of broker non-votes stated for item 3 (Advisory Vote on Executive Compensation)"`
  - `test_plurality_election_parts` (Review Focus 2):
    - `vote_base = 'plurality'` with abstentions null, broker non-votes stated and withheld stated meets
    - the same with withheld `not_stated` misses
  - `test_routine_broker_not_applicable` (Review Focus 3): an auditor item with broker non-votes `not_applicable` and a quote meets
  - `test_no_read_is_unclear`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS. The judgment-word test covers the new templates.
- [ ] **Step 5: Commit** `[BR-45] UPDATE: check every part of Item 21(b) that applies`.

### Task 5: Discovery of 10-Qs and 10-Ks, coverage, and the frequency check

**Files:**
- Modify:
  - `openboardroom/pipeline/discover.py`: after the normal pass, for each company's stored meetings with a `say_on_pay_frequency` item, keep its `10-Q` and `10-K` rows filed in `[meeting_date, meeting_date + 150]`, using `insert_filing`. Then upsert `discovery_coverage.polled_through = max(existing, end)` for each company polled.
  - `openboardroom/quality/checks.py`: `_frequency`
- Test: `tests/pipeline/test_discover.py`, `tests/quality/test_quality_checks.py`

**Interfaces:**
- **New evidence wording:**
  - The miss is `"No decision on say-on-pay frequency found in {accessions} (the 8-Ks, 8-K/As, 10-Qs, 10-Ks and proxies stored for {start}..{limit}{limit_note}); …"`, where `limit_note` is `", the earlier of 150 days and 60 days before the proposal deadline"` or `", 150 days; no proposal deadline stored"`.
  - Unclear says `"Discovery has searched this company only through {date}"`.

- [ ] **Step 1: Write the failing tests:**
  - `test_discover_collects_10q_10k_for_frequency_meetings_only`: a company with a frequency meeting gets its 10-Q in the window stored, while one without gets none, and a 10-Q outside the window isn't stored
  - `test_discover_records_coverage`: `polled_through` equals the run's `--until` and never moves backwards
  - `test_frequency_found_in_a_10q`: decision text in a stored 10-Q gives `meets`, naming it
  - `test_frequency_limit_uses_the_proposal_deadline`: with the meeting on 2026-02-24 and a proposal deadline of 2026-06-15, the limit is 2026-04-16, so a decision filed on 2026-05-01 doesn't count
  - `test_frequency_unclear_while_coverage_short` (Review Focus 5)
  - `test_frequency_miss_lists_every_filing_read_and_the_limit`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`, `ruff check`, `ruff format --check`, `pyright`. Expected: all clean, with coverage of `openboardroom/procedures` and `openboardroom/quality` at 90% or more.
- [ ] **Step 5: Commit** `[BR-45] UPDATE: search 10-Qs, 10-Ks and proxies for the frequency decision, within 5.07(d)'s real limit`.

### Task 6: Docs and the 2026 run

**Files:** `README.md` (stage `obr procedures`, the two checks' new measures, `discovery_coverage`); `docs/extraction-sample-findings.md`; in architecture, `docs/planning/05-cost-tracking.md`.

- [ ] **Step 1: Write the docs.**
- [ ] **Step 2: The free part of the 2026 run:**
  - `dbmate up`
  - `obr discover --since 2026-01-01 --until <today>`. Expected: 10-Qs and 10-Ks stored for the 5 frequency meetings, and coverage set.
  - `obr fetch`
- [ ] **Step 3: The paid part, only with Quinn's go-ahead:**
  - `obr procedures --filing` on two proxies first (Apple, and Berkshire, a plurality election).
  - Check the rows by hand against the proxies.
  - Then `--submit` and `--collect` for the rest. About $2 **(estimate)**.
- [ ] **Step 4:** `obr quality check --season 2026` and `obr quality report --season 2026`. Record how `vote_counting_stated` and `frequency_decision_disclosed` changed, the cost, and the read's review queue. Commit `[BR-45] UPDATE: record the procedures read and the refined checks`, plus the cost entry in architecture.
