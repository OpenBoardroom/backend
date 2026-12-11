# Unchecked Texts and Reader Reports: Backend (BR-74/75) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- Publish pending model texts with their review status.
- Store anonymous reader reports through the insert-only role `web_report`.
- Put reported items first in the review queue, where the reviewer resolves them.

**Architecture:**
- **One migration** adds `reader_reports` with its grants and flood trigger, and redefines `published_item_texts`.
- **`review/store.py`** reads and resolves reports and orders the queue.
- **The walk, the dashboard (`pages.py` and `web.py`) and the CLI** show reports and resolve them.

**Tech Stack:** Python 3.13 with uv, psycopg 3, dbmate, Postgres 17, pytest with Testcontainers, pyright strict, ruff.

**Spec:** `architecture/docs/specs/2026-12-10-unchecked-texts-and-reader-reports-design.md` (approved 2026-12-11) and ADR-0006. Issues: OpenBoardroom/architecture#74 and #75.

## Global Constraints

- **`reader_reports` columns:**
  - `id` (identity)
  - `ballot_item_id` (FK to `ballot_items`, `on delete restrict`)
  - `part` (check in `summary`, `proponent_argument`, `board_argument`, `facts`)
  - `body` (`char_length` between 10 and 2000)
  - `source_url` (nullable; `char_length <= 500` and `like 'https://%'`)
  - `received_at` (default `now()`)
  - `status` (default `open`; check in `open`, `fixed`, `no_change`, `spam`)
  - `resolved_by`, `resolved_at`, `note`
  - a check that `(status = 'open') = (resolved_at is null)`
- **`web_report`:** `insert (ballot_item_id, part, body, source_url) on reader_reports`, plus `usage` on schema `public`. Nothing else.
- **`pipeline_rw`:** `select, update` on `reader_reports`. **`web_ro`:** nothing on it.
- **Flood bound:** a `before insert` trigger refuses a report when its item has 20 open reports, or there are 2,000 open in all.
  - It raises SQLSTATE `P0001` with the message `report limit reached`; the frontend matches on that message.
  - The function is `security definer`, with `set search_path = public`.
- **`published_item_texts`** shows, for each item and kind:
  - the latest `approved` version;
  - otherwise the latest version when it is `pending`;
  - otherwise no row.

  It requires `bi.published_at is not null`, as today. It gains a column `review_status`, appended last.
- **Queue order:** first the filings with an open report on one of their items, by the oldest open report's `received_at`; then the rest by `filed_at`, id. A filing with an open report is queued even when nothing else waits.
- **Resolve statuses:** `fixed`, `no_change` and `spam`. Resolving an already-resolved report, or resolving to `open`, raises `ReviewError`.
- **Corrections:** no change to when corrections are written (spec goal 4); today's `approve_text` and `edit_text` behaviour stays.
- **Escaping:** report text and links are escaped in the dashboard, and a link is shown as text, never as `<a href>`.

## Review Focus

1. **`web_report` reaching beyond its four columns:** reading, updating, `insert … returning`, setting `status`, or touching another table. Every such attempt must be refused. Covered by Task 1.
2. **The flood trigger running as `web_report`,** which has no `select`. It must count anyway (`security definer`), and resolved reports must not count. Covered by Task 1.
3. **A checked text replaced by a newer pending version** (after a regenerate) must stay public until the newer one is approved, and a rejected newest version must not hide an approved one. Covered by Task 2.
4. **Hostile report text in the dashboard** (`<script>`, quotes, `javascript:` links) must be escaped and never linked. Covered by Task 4.
5. **A reported item whose filing has nothing else waiting** must still appear in the queue and the walk, and must leave both once its reports are resolved. Covered by Task 3.

---

### Task 1: `reader_reports`, `web_report`'s grants, and the flood bound

**Files:**
- Create: `db/migrations/20261211000001_reader_reports.sql`, with a down migration that drops the trigger, function and table and revokes the grants.
- Modify: `db/local/roles.sql` (`create role web_report login password 'web_report_local';`), `tests/conftest.py` (add `"web_report": "web_report_test"` alongside `backup_ro`), and `.github/workflows/ci.yml:51` (create `web_report`).
- Regenerate: `db/schema.sql`, through the repo's dbmate dump, as for every migration.
- Test: `tests/db/test_reader_reports.py`

- [ ] **Step 1: Write the failing tests.** Use the existing role-URL fixture, as `tests/db/test_backup_role.py` does. A published item is seeded as admin.
  - `test_web_report_inserts_a_report`: as `web_report`, `insert into reader_reports (ballot_item_id, part, body, source_url) values (…, 'summary', 'The summary misstates the vote.', 'https://www.sec.gov/x')` succeeds. As admin, the row has `status = 'open'` and a `received_at`.
  - `test_web_report_cannot_read_or_change`: as `web_report`, each of these raises `InsufficientPrivilege`:
    - `select` from `reader_reports`;
    - `update reader_reports set status = 'spam'`;
    - `delete` from it;
    - `insert … returning id`;
    - an `insert` that names `status`;
    - `select` from `item_texts`;
    - `select` from `published_item_texts`.
  - `test_report_field_bounds`: each of these raises `CheckViolation`:
    - a `body` of 9 characters, or of 2001 characters;
    - a `part` of `'other'`;
    - a `source_url` of `'http://x.example'`, or of 501 characters starting `https://`.
  - `test_flood_bound_per_item`: 20 open reports on one item, then the 21st raises with message `report limit reached`. After resolving one as admin (`status = 'spam'`, with `resolved_at` and `resolved_by`), an insert succeeds again. Run the inserts as `web_report`.
  - `test_flood_bound_overall`: with 2,000 open reports seeded as admin across items (at most 20 each), the next insert as `web_report` raises `report limit reached`.
  - `test_resolution_consistency`: an `update` setting `status = 'fixed'` without `resolved_at` raises `CheckViolation`.
  - `test_pipeline_rw_reads_and_resolves` and `test_web_ro_cannot_read_reports`.
- [ ] **Step 2: Run them.** `uv run pytest tests/db/test_reader_reports.py -q`. Expected: FAIL, because the relation doesn't exist.
- [ ] **Step 3: Implement** the migration and the role changes, then `dbmate up` against the test database and dump `db/schema.sql` the repo's usual way.
- [ ] **Step 4: Run them.** `uv run pytest tests/db -q`. Expected: PASS. Check the rollback with `dbmate rollback` and then `dbmate up` on a scratch database. Expected: both succeed.
- [ ] **Step 5: Commit:** `[BR-74] NEW: Store reader reports through an insert-only role`.

### Task 2: `published_item_texts` shows pending texts with their status

**Files:**
- Modify: the Task 1 migration, appending to it. It's one migration for one rollout. The view is redefined with `create or replace view … with (security_barrier)`, and the down migration restores today's definition.
- Modify: `tests/contract/views.json` (add `"review_status"` last under `published_item_texts`), and `db/schema.sql`.
- Test: `tests/db/test_views.py`

- [ ] **Step 1: Write the failing tests.** Replace `test_only_latest_approved_text` with the cases below, each giving the `(kind, version, body, review_status)` rows visible as `web_ro`:
  - `test_approved_text_shown`: v1 approved, so v1 is shown as `approved`.
  - `test_pending_text_shown_when_none_approved`: v1 pending, so v1 is shown as `pending`.
  - `test_newer_pending_does_not_replace_approved`: v1 approved and v2 pending, so v1 is shown as `approved`.
  - `test_rejected_or_manual_latest_hides_unapproved`: v1 rejected shows no row, and v1 rejected with v2 `needs_manual` shows no row.
  - `test_rejected_newer_keeps_approved`: v1 approved and v2 rejected, so v1 is shown as `approved`.
  - `test_pending_after_rejection_shown`: v1 rejected and v2 pending, so v2 is shown as `pending`.

  Keep `test_texts_of_unpublished_item_hidden` and extend it with a pending text.
- [ ] **Step 2: Run them.** `uv run pytest tests/db/test_views.py tests/contract -q`. Expected: FAIL.
- [ ] **Step 3: Implement the view.** One way: a `distinct on (ballot_item_id, kind)` over the union of the latest approved version and the latest version when `pending`, ordered approved-first. Any form that passes the cases is fine.
- [ ] **Step 4: Run them.** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `[BR-74] NEW: Publish pending texts with their review status`.

### Task 3: Reports in the store, the queue and the walk

**Files:**
- Modify: `openboardroom/review/store.py`, `openboardroom/review/walk.py`
- Test: `tests/review/test_review_store.py`, `tests/review/test_review_walk.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Report: id: int; part: str; body: str; source_url: str | None; received_at: datetime`
  - `ItemView.reports: list[Report]`: the item's open reports, oldest first.
  - `QueuedFiling.open_reports: int`
  - `resolve_report(conn, report_id: int, status: str, reviewer: str, note: str | None) -> None`
  - `resolve_item_reports(conn, item_id: int, status: str, reviewer: str, note: str | None) -> int`, which returns how many it resolved.
  - `walk.is_open(item)` is true when the item has open reports.

- [ ] **Step 1: Write the failing tests:**
  - `test_queue_puts_reported_filings_first`: two filings with pending texts, plus a third, fully approved and published, filing with one open report. The order is [the reported filing, then the other two by `filed_at`]. Its `open_reports == 1`.
  - `test_queue_orders_reported_by_oldest_open_report`.
  - `test_resolved_reports_leave_the_queue`.
  - `test_load_lists_open_reports_on_items`: it returns only open ones, oldest first.
  - `test_resolve_report`: it sets `status`, `resolved_by` and `resolved_at`, and resolving again raises `ReviewError`. Resolving to `open` or `'bogus'` raises `ReviewError`.
  - `test_resolve_item_reports_returns_count`.
  - In `test_review_walk.py`, `test_walk_visits_reported_item_of_reviewed_filing`: `first()` and `next_after()` land on the reported item, and skip it after it's resolved.
- [ ] **Step 2: Run them.** `uv run pytest tests/review/test_review_store.py tests/review/test_review_walk.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** to the Global Constraints' queue order.
- [ ] **Step 4: Run them.** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `[BR-75] NEW: Reported items lead the review queue`.

### Task 4: The dashboard and CLI show and resolve reports

**Files:**
- Modify: `openboardroom/review/pages.py`, `openboardroom/review/web.py`, `openboardroom/review/render.py` (for `review next` and `show`), `openboardroom/review/cli.py`, and `openboardroom/review/shortcuts.js` (only if a shortcut is added; that's optional).
- Test: `tests/review/test_review_web.py` (or a new `test_review_web_reports.py`), and `tests/review/test_review_cli.py`

**Interfaces:**
- Consumes: Task 3's functions.
- Produces:
  - **POST routes:**
    - `/report/{id}/resolve`, with fields `status` and optional `note`;
    - `/item/{id}/reports/resolve`, with `status` and optional `note`, which resolves all of the item's open reports;
    - `/text/{id}/correct`, with fields `body` and `reason`, which calls `edit_text`. It's offered only on an approved text of an item with open reports.

    All three go through the existing token, Origin and Host guard.
  - **CLI commands:**
    - `obr review resolve-report ID --status {fixed,no_change,spam} [--note N]`
    - `obr review resolve-reports ITEM_ID --status … [--note N]`
    - `obr review queue` prints the open-report count, for example `2 reports`.
    - `review next` shows reports before the item's texts.

- [ ] **Step 1: Write the failing tests:**
  - `test_item_page_lists_open_reports`: shows the part, the body and the link text.
  - `test_report_text_is_escaped_and_never_linked`: a body of `<script>alert(1)</script>"'`, and a `source_url` of `https://x.example/?a="><script>`, both appear escaped, with no `<a href` to the source. A `javascript:` URL can't be stored (Task 1's check), so it doesn't need testing here.
  - `test_resolve_report_route`: POST resolves the report and redirects to the next position; a missing token gives a 403 and no change.
  - `test_resolve_all_route`.
  - `test_correct_offered_only_on_reported_approved_text`, and `test_correct_writes_correction_on_published_item`.
  - CLI: `test_resolve_report_command`, `test_queue_prints_report_count`, and `test_next_shows_reports`.
- [ ] **Step 2: Run them.** `uv run pytest tests/review -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** `uv run pytest -q`, `uv run pyright` and `uv run ruff check`. Expected: all clean, with coverage of `openboardroom/review` no lower than on `main`.
- [ ] **Step 5: Commit:** `[BR-75] NEW: Show and resolve reader reports in review`.

### Task 5: README

**Files:** `README.md`, in the *Pipeline* and *Review* sections and the commands table.

- [ ] **Step 1: Make these changes:**
  - Replace "A person reviews every filing before its texts are public" (and the stage notes on lines 164–167) with the new rule. Texts are public while pending, labelled not yet checked, and an approved text is never replaced until a newer version is approved.
  - Add a *Reader reports* paragraph: where they come from, queue order, how to resolve them (dashboard and CLI), and the flood bound and how to clear one by marking reports `spam`.
  - Add the two CLI commands to the table.
  - Corrections: only changes to approved texts.
- [ ] **Step 2: Run** `uv run pytest -q`. Expected: all pass, since docs only change.
- [ ] **Step 3: Commit:** `[BR-74] UPDATE: Document unchecked texts and reader reports`.

## Rollout

1. The infrastructure PR is merged, and `web_report` exists in production.
2. Quinn merges this PR and runs `dbmate up` as `obr_owner` against production.
3. The frontend PR goes last.
