# Finding Every Results Filing (BR-34) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Discovery collects vote results filed as 8-K/As or under a wrong EDGAR item tag. It records each such find as an internal data-quality note, and a manual fallback adds one filing by accession.

**Architecture:**
- A migration lets `filings.form` hold `8-K/A` and adds an internal `data_quality_notes` table.
- A new `openboardroom/quality/notes.py` writes and resolves notes.
- A new `openboardroom/pipeline/results_gaps.py` finds a held meeting's untagged results by reading candidate 8-Ks from the submissions rows discovery already reads.
- `discover` calls it after its normal pass, and gains a `--filing ACCESSION --company TICKER` mode.
- Reconcile and review treat `8-K/A` like `8-K`.

**Tech Stack:** Python 3.13, psycopg 3, dbmate, pytest with Testcontainers, httpx MockTransport for EDGAR.

**Spec:** `architecture/docs/specs/2026-11-29-results-discovery-gaps-design.md` (approved 2026-11-29). Issue: OpenBoardroom/architecture#34.

## Global Constraints

- Results forms: `8-K` and `8-K/A`, kept when the item tag lists `5.07`.
- Gap detection applies to a stored meeting with `meeting_date <= today − 7 days` and no stored 8-K or 8-K/A filed within 30 days after it. Candidates: the company's 8-K and 8-K/A filings dated `[meeting_date, meeting_date + 14 days]` and not yet stored.
- A candidate is kept when its text has an Item 5.07 heading: a line starting with "Item 5.07" in any case and with flexible spacing (`(?im)^\s*item\s*5\.07\b`).
- Note kinds: `results_untagged`, `results_in_amendment`, `results_missing`. Unique per kind and subject. A `results_missing` note is resolved by setting `resolved_at`, never deleted.
- `data_quality_notes` is internal: no grant to `web_ro`, and it appears in no view. `tests/contract/views.json` is unchanged.
- Notes state facts and evidence and never characterize. No "violation", "failed to", or "non-compliant" in any note text.
- EDGAR etiquette is unchanged: every request goes through `EdgarClient` (rate limit, configured User-Agent). An EDGAR 403, 429, or unreachable error still stops the run.
- Commits: `[BR-34] TYPE: message`; branch `bug/BR-34`.

## Review Focus

1. **A candidate 8-K that only mentions Item 5.07** in passing ("as reported under Item 5.07 of our 8-K filed …") is not collected. Only a line-start heading counts. Test in Task 3.
2. **A later 8-K/A for a meeting whose results are already reconciled** (a frequency decision or a correction) goes to review and never overwrites results. Test in Task 2.
3. **A candidate whose document returns 404** is skipped and the run continues. Any other EDGAR error still stops the run. Test in Task 3.
4. **Rerunning discovery** adds no duplicate notes, and resolves a `results_missing` note once the filing is stored. Test in Task 3.
5. **A meeting not yet 7 days past, or one whose results filing is already stored,** gets no detection requests and no note. Test in Task 3.

---

### Task 1: Schema and the notes module

**Files:**
- Create: `db/migrations/20261129000001_results_forms_and_notes.sql`, `openboardroom/quality/__init__.py`, `openboardroom/quality/notes.py`
- Modify: `db/schema.sql` (regenerate with `scripts/dump-schema.sh`)
- Test: `tests/db/test_notes_schema.py`, `tests/quality/test_notes.py`

**Interfaces:**
- Produces:
  - `NoteKind = Literal["results_untagged", "results_in_amendment", "results_missing"]`
  - `record_note(conn, kind: NoteKind, company_id: int, evidence: str, *, filing_id: int | None = None, meeting_id: int | None = None) -> bool`: True when inserted, False when the note already exists.
  - `resolve_missing(conn, meeting_id: int) -> int`: rows resolved.
  - `open_missing(conn) -> set[int]`: meeting ids with an unresolved `results_missing` note.

**Migration:**
- `filings_form_check` allows `'8-K/A'`. The down section raises (`do $$ … raise exception`) if any `8-K/A` rows exist, then restores the old check.
- `data_quality_notes`: `id`, `kind text not null check (in the three kinds)`, `company_id not null references companies`, `filing_id references filings`, `meeting_id references meetings`, `evidence text not null check (evidence <> '')`, `found_at timestamptz not null default now()`, `resolved_at timestamptz`.
- Check: `results_missing` has `meeting_id` and no `filing_id`; the other kinds have `filing_id`.
- Unique: `(kind, filing_id, meeting_id) nulls not distinct`.
- Grants: select and insert to `pipeline_rw`, plus update of `resolved_at`. Nothing to `web_ro`.

- [ ] **Step 1: Write the failing tests**
  - `test_filings_accept_8k_amendment`: an insert with `form = '8-K/A'` succeeds, and `'10-K'` still raises `CheckViolation`.
  - `test_notes_unique_per_kind_and_subject`: a second identical `(kind, filing_id)` raises `UniqueViolation`.
  - `test_missing_note_needs_a_meeting_not_a_filing`: `results_missing` with `filing_id` set raises `CheckViolation`.
  - `test_web_ro_cannot_read_notes`: as `web_ro`, `select from data_quality_notes` raises `InsufficientPrivilege`.
  - `test_record_note_is_idempotent`: `record_note(...)` returns True, then False for the same subject, leaving one row.
  - `test_resolve_missing`: `record_note(conn, "results_missing", c, "searched 2026-04-14..2026-04-28", meeting_id=m)`, then `resolve_missing(conn, m) == 1`, `open_missing(conn) == set()`, and the row still exists with `resolved_at` set.
- [ ] **Step 2: Run them.** `uv run pytest -q tests/db/test_notes_schema.py tests/quality`. Expected: FAIL (no table; no module).
- [ ] **Step 3: Write the migration and `quality/notes.py`, then regenerate `db/schema.sql`.**
- [ ] **Step 4: Run them, then the down/up round trip.**
  - `uv run pytest -q tests/db tests/quality` → PASS.
  - `dbmate down && dbmate up` against a scratch database → clean.
- [ ] **Step 5: Commit** `[BR-34] NEW: allow 8-K/A filings and add internal data-quality notes`.

### Task 2: Collect 8-K/As tagged 5.07; reconcile and review them

**Files:**
- Modify: `openboardroom/pipeline/discover.py` (`RESULTS_FORMS = ("8-K", "8-K/A")` replaces `RESULTS_FORM`; `_is_kept`; the insert path records a note), `openboardroom/reconcile/store.py:126` (`f.form in ('8-K', '8-K/A')`), `openboardroom/review/store.py` (every `form == "8-K"` check)
- Test: `tests/pipeline/test_discover.py`, `tests/pipeline/test_reconcile.py`, `tests/review/test_review_results.py`; fixture `tests/fixtures/edgar/CIK0001390777.json` (trimmed real BNY submissions: the 8-K/A `0001193125-26-161599` tagged `5.02,5.07`, plus one untagged 8-K)

**Interfaces:**
- Consumes: `record_note` (Task 1).
- Produces:
  - `DiscoverResult.notes: dict[str, int]`, counting new notes by kind (default empty).
  - `is_results_form(form: str) -> bool` in `discover.py`.

- [ ] **Step 1: Write the failing tests**
  - `test_amendment_tagged_507_is_collected_with_a_note`:
    - after `discover`, the filing `0001193125-26-161599` is stored with `form == "8-K/A"`
    - one `results_in_amendment` note exists, and its evidence contains `"8-K/A"` and `"5.02,5.07"`
    - `result.notes == {"results_in_amendment": 1}`
  - `test_amendment_without_507_is_ignored`: an 8-K/A tagged `5.02` isn't stored.
  - `test_reconcile_reads_an_amendment`: seed Apple via `seed_apple`, add the filing as form `8-K/A`, and run direct with the Apple read. Expect `reconciled == 1` and 13 results.
  - `test_amendment_for_reconciled_items_goes_to_review` (Review Focus 2): reconcile the 8-K first, then an 8-K/A with the same read. The 8-K/A goes `in_review` with `"already has results from 0001140361-26-006577"`, and no `vote_results` row changes.
  - `test_review_clears_an_amendment`: an `8-K/A` in review clears to `reconciled`, like an 8-K.
- [ ] **Step 2: Run them.** Expected: FAIL. The amendment isn't kept, the check constraint is fine after Task 1, and `pending_8ks` skips 8-K/As.
- [ ] **Step 3: Implement.** The note's evidence is `f"form 8-K/A; EDGAR item tag {row.items}"`. Write the note only when the filing is newly inserted.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all PASS.
- [ ] **Step 5: Commit** `[BR-34] FIX: collect and reconcile vote results filed as 8-K/A`.

### Task 3: Detect results the item tag leaves out

**Files:**
- Create: `openboardroom/pipeline/results_gaps.py`
- Modify: `openboardroom/pipeline/discover.py`. Keep each covered company's submissions rows and CIK ranges from the main loop, then call `find_gaps` after it. `discover` gains `today: date | None = None`.
- Test: `tests/pipeline/test_results_gaps.py`. Fixtures:
  - `tests/fixtures/edgar/CIK0001108524.json`: trimmed real Salesforce submissions, with `0001108524-26-000131` tagged `5.02,9.01` and `0001108524-26-000138` tagged `5.02`
  - `tests/fixtures/edgar/crm-20260528.htm`: a trimmed real document with its Item 5.07 heading and one vote table
  - `tests/fixtures/edgar/crm-20260527.htm`: trimmed, no 5.07
  - `tests/fixtures/edgar/mention-507.htm`: synthetic, with the sentence "as reported under Item 5.07 of the Current Report filed May 29" mid-paragraph
- `FakeEdgar` serves document bytes by file name: values that are `bytes` go back as-is.

**Interfaces:**
- Consumes: `record_note`, `resolve_missing`, `open_missing` (Task 1); `is_results_form` (Task 2); `_Row` and `CikRange` from `discover.py` / `companies.py`; `EdgarClient.document(cik, accession, primary_document) -> bytes`; `text.to_text(html: bytes) -> str`.
- Produces:
  - `has_results_heading(text: str) -> bool`
  - `find_gaps(conn, client, company: CoveredCompany, rows: list[tuple[CikRange, _Row]], today: date) -> GapResult`
  - `GapResult(collected: list[str], notes: dict[str, int])`, where `collected` holds the accessions inserted

- [ ] **Step 1: Write the failing tests**
  - `test_heading_detection`:
    - `has_results_heading("Item 5.07    Submission of Matters to a Vote of Security Holders.")` is True
    - `has_results_heading("ITEM 5.07. SUBMISSION ...")` is True
    - `has_results_heading("…as reported under Item 5.07 of the Current Report…")` is False (Review Focus 1)
  - `test_untagged_results_8k_is_collected_with_a_note`:
    - seed Salesforce's meeting on 2026-05-28 with no results filing
    - `discover(..., today=date(2026, 6, 10))` stores `0001108524-26-000131` at `discovered` with `form == "8-K"`
    - the `results_untagged` note's evidence contains `"5.02,9.01"` and `"Item 5.07"`
    - `0001108524-26-000138` isn't stored
  - `test_meeting_with_nothing_found_gets_a_missing_note`: serve only the no-5.07 document. One `results_missing` note for the meeting, with evidence `"searched 8-K and 8-K/A filed 2026-05-28..2026-06-11"`.
  - `test_rerun_adds_nothing_and_resolves` (Review Focus 4):
    - the first run with the 5.07 document absent leaves a missing note
    - the second run with it present collects it, and `open_missing(conn) == set()`
    - a third run requests no documents, since `FakeEdgar.requested` has no `.htm`, and the note count is unchanged
  - `test_recent_or_already_found_meetings_are_skipped` (Review Focus 5): with `today = meeting + 6 days`, and separately with a stored 8-K filed 2026-06-01, there are no `.htm` requests and no notes.
  - `test_missing_document_is_skipped_other_errors_stop` (Review Focus 3): a 404 on one candidate still lets the run finish, and that candidate isn't stored. A 403 raises `EdgarError`.
- [ ] **Step 2: Run them.** `uv run pytest -q tests/pipeline/test_results_gaps.py`. Expected: FAIL (no module).
- [ ] **Step 3: Implement `results_gaps.py` and the call in `discover`.**
  - A candidate must be filed under a CIK range valid on its date.
  - Insert it with the same columns `discover` uses (move that insert into a helper, `_insert_filing(conn, company_id, cik, row) -> int | None`, so the two callers share it).
  - The `results_untagged` evidence is `f"Item 5.07 heading in the document; EDGAR item tag {row.items or '(none)'}"`.
  - Resolve an open missing note when a results filing is stored for that meeting by any path.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all PASS.
- [ ] **Step 5: Commit** `[BR-34] NEW: find vote results the EDGAR item tag leaves out`.

### Task 4: Manual fallback and output

**Files:**
- Modify: `openboardroom/pipeline/discover.py`.
  - Add `add_filing(conn, client, accession: str, ticker: str) -> AddResult`.
  - CLI: `--filing ACCESSION --company TICKER`, which needs no `--since`/`--until`; otherwise `--since` and `--until` stay required.
  - After the counts, print one line per note kind found.
- Test: `tests/pipeline/test_discover.py`

**Interfaces:**
- Produces: `AddResult(status: Literal["added", "already_stored"], note: bool)`. It raises `DiscoverError` (new, subclass of `ValueError`) when the company isn't covered, the accession isn't in its submissions, or the form isn't 8-K or 8-K/A.

- [ ] **Step 1: Write the failing tests**
  - `test_add_filing_by_hand`: `add_filing(conn, client, "0001108524-26-000131", "CRM")` returns `AddResult("added", note=True)`. The note's evidence starts `"added by hand"` and contains `"5.02,9.01"`. A second call returns `AddResult("already_stored", note=False)`.
  - `test_add_filing_refuses`:
    - an accession not in Salesforce's submissions raises `DiscoverError`, matching `"isn't in CRM's EDGAR submissions"`
    - a DEFA14A accession raises, matching `"not an 8-K or 8-K/A"`
    - an unknown ticker raises, matching `"isn't a covered company"`
  - `test_cli_filing_mode_and_note_lines`:
    - `main(["discover", "--filing", "0001108524-26-000131", "--company", "CRM"]) == 0`, printing `"discover: added 0001108524-26-000131 for CRM"`
    - `main(["discover", "--filing", "x"])` exits with a usage error (needs `--company`)
    - a normal run that finds notes prints `"data-quality notes: 1 results_untagged"`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`, `uv run ruff check`, `uv run ruff format --check`, `uv run pyright`. Expected: all clean.
- [ ] **Step 5: Commit** `[BR-34] NEW: add a results filing by hand with obr discover --filing`.

### Task 5: Docs and the live run

**Files:** `README.md` (stages 2 and 7, and "Discovery notices": the notes, their kinds, and `--filing`), `docs/extraction-sample-findings.md` (a "Discovery gaps (BR-34)" section). In architecture, `docs/planning/05-cost-tracking.md`.

- [ ] **Step 1: Write the docs.**
- [ ] **Step 2: Live run on the local database.**
  - Apply the migration.
  - Run `uv run obr discover --since 2026-01-01 --until 2026-11-29`. EDGAR only, no API cost.
    - Expected: BNY's 8-K/A and Salesforce's 8-K are collected.
    - Expected notes: one `results_in_amendment` and one `results_untagged`, plus a `results_missing` for any other held meeting without results. Record each.
  - Run `uv run obr fetch`.
  - Run `uv run obr reconcile --filing 0001193125-26-161599` and `--filing 0001108524-26-000131` (about $0.08; approved with the design).
  - Run `uv run obr publish`.
  - Run `uv run obr reconcile --report --season 2026`. Expected: 523 of 524, with only Disney 3 left.
- [ ] **Step 3: Record** the notes, the results, the rate, and the cost. Commit `[BR-34] UPDATE: record the discovery-gap run` in backend, and the cost entry in architecture.
