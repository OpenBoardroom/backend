# Ballot Pages: Backend Part (BR-56) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `published_meetings` exposes when each meeting's proxy and latest results were filed, so the site can order companies by their latest filing.

**Architecture:**
- One migration recreates `published_meetings` with three columns appended, its existing columns unchanged.
- The view also stops exposing a meeting without a date or kind.

**Tech Stack:** Postgres 17, dbmate, pytest with Testcontainers.

**Spec:** `architecture/docs/specs/2026-12-04-ballot-pages-design.md` (approved 2026-12-04), section *Constraints*. Issue: OpenBoardroom/architecture#56. Sibling plan: `frontend/docs/plans/2026-12-04-ballot-pages.md`, which waits for this one to merge and reach production.

## Global Constraints

- **Columns appended to `published_meetings`, in this order:** `proxy_filed_at timestamptz`, `results_filed_at timestamptz`, `results_amended boolean`. Existing columns keep their names, types and order (the contract in `tests/contract/views.json`).
- **`proxy_filed_at`:** the proxy filing's `filed_at`.
- **`results_filed_at`:** the latest `filed_at` among the filings behind the meeting's **published** vote results (`vote_results.published_at is not null`, via `source_filing_id`); null when there are none.
- **`results_amended`:**
  - true when that latest results filing's `form = '8-K/A'` **and** the meeting has another, earlier results filing
  - false when there are results otherwise
  - null when there are none
- **A meeting with a null `meeting_date` or `kind` is not exposed.**
- **The view keeps `with (security_barrier)`**, and `web_ro` keeps `select` on it.
- **The down migration restores the view exactly as it was.**
- **Commits:** `[BR-56] TYPE: message` on `task/BR-56`.

## Review Focus

1. **Unpublished results count toward a date:** a vote result not yet published must not move `results_filed_at`. Test in Task 1.
2. **BNY's case:** a meeting whose only results filing is an 8-K/A gets `results_amended = false`. Test in Task 1.
3. **A meeting with results from two filings** (8-K, then 8-K/A): `results_filed_at` is the 8-K/A's date and `results_amended` is true. Test in Task 1.
4. **Leaking through the new columns:** `_leaked`/`_hidden_rows` in `tests/db/test_views.py` must cover them. Test in Task 1.
5. **Production rollout:** the migration runs as `obr_owner` with `dbmate up` and recreates a view that `web_ro` and Hyperdrive read live. It must not need a superuser, and `web_ro`'s grant survives. Test in Task 1 (the grant); Step 7 checks production.

---

### Task 1: The three columns, and dated meetings only

**Files:**
- Create: `db/migrations/20261204000001_meeting_filing_dates.sql`
- Modify:
  - `tests/contract/views.json` (append the three names to `published_meetings`)
  - `db/schema.sql` (regenerated)
- Test: `tests/db/test_views.py`

**Interfaces:**
- **Produces:** `published_meetings.proxy_filed_at`, `.results_filed_at`, `.results_amended`, as in the Global Constraints. The frontend plan consumes these.

- [ ] **Step 1: Write the failing tests** in `tests/db/test_views.py`, using the file's existing `_item` helper and `admin_conn` fixture:
  - `test_meeting_carries_proxy_filed_at`: `proxy_filed_at` equals the proxy filing's `filed_at`.
  - `test_results_filed_at_is_latest_published_results_filing`: two published results from an 8-K (day 1) and an 8-K/A (day 5) → day 5, and `results_amended is True`.
  - `test_unpublished_results_do_not_count`: a later results filing whose results are unpublished → still the earlier date.
  - `test_first_results_in_an_amendment_is_not_amended`: the only results filing is an 8-K/A → `results_amended is False`.
  - `test_meeting_without_results_has_null_dates`: `results_filed_at is None` and `results_amended is None`.
  - `test_undated_meeting_hidden`: a meeting with a published item but `meeting_date = null` → absent from the view.
  - `test_web_ro_reads_new_columns`: as `web_ro` (`_as_web_ro`), selecting the three columns succeeds.
  - Extend `_hidden_rows`/`_leaked` coverage to the new columns if they enumerate columns explicitly.
- [ ] **Step 2: Run** `uv run pytest -q tests/db/test_views.py tests/contract`. Expected: FAIL (missing columns; the contract test may pass until Step 3's `views.json` edit).
- [ ] **Step 3: Write the migration.**
  - `-- migrate:up`: `create or replace view published_meetings with (security_barrier) as …`, with the existing select list unchanged, the three columns appended, and `and m.meeting_date is not null and m.kind is not null` added. Compute both results columns in one lateral subquery over published vote results joined to `filings`.
  - `-- migrate:down`: the view exactly as in `20261121000003_published_views.sql`.
  - Append the three names to `views.json`.
  - Regenerate `db/schema.sql` with `scripts/dump-schema.sh`.
- [ ] **Step 4: Run** `uv run pytest -q`, `uv run ruff check`, `uv run pyright`. Expected: all pass. Also run `dbmate rollback` then `dbmate up` against a scratch database, and check that the down migration applies.
- [ ] **Step 5: Commit** `[BR-56] NEW: expose each meeting's proxy and latest results filing dates`.
- [ ] **Step 6:** After review, open the PR. Quinn merges.
- [ ] **Step 7 (with Quinn's go-ahead, from the laptop):** follow `infrastructure/docs/runbooks/setup-database.md` step 3:
  1. `DATABASE_URL=<obr_owner URL> dbmate --no-dump-schema up`
  2. As `web_ro`, `select ticker, proxy_filed_at, results_filed_at, results_amended from published_meetings order by greatest(proxy_filed_at, results_filed_at) desc nulls last limit 5`
  3. Record the output in the PR

  The frontend plan starts after this.
