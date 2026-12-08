# Local Review Dashboard (BR-71) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `obr review serve` runs a localhost-only web page that walks the review queue one item at a time. It has keyboard shortcuts, and every decision goes through the existing `review/store.py` functions.

**Architecture:**
- **`walk.py`** decides the order: where you are and what's next.
- **`web.py`** is a pure request→response core that tests call directly. It holds the request guard, routing, and actions.
- **`pages.py`** renders the HTML through one escaping helper.
- **`serve.py`** is the thin `http.server` adapter and the CLI subcommand.

There are no new dependencies.

**Tech Stack:** Python 3.13 standard library (`http.server`, `html`, `urllib.parse`, `secrets`, `hmac`), psycopg, pytest with Testcontainers, pyright strict, ruff.

**Spec:** `architecture/docs/specs/2026-12-07-local-review-dashboard-design.md` (approved 2026-12-07). Issue: OpenBoardroom/architecture#71.

## Global Constraints

- **Binding:** always `127.0.0.1`, with no host option. `--port`, default `8790`.
- **Settings:** `review_settings_from_env` (`OBR_DATABASE_URL`, `OBR_REVIEWER`). If either is missing, print the same `review: …` error to stderr and exit 1. Use one autocommit connection and a single-threaded `HTTPServer`.
- **Reviewer:** always the settings' reviewer. No form field is ever read for it.
- **Host and token checks:** every request needs `Host` ∈ {`127.0.0.1:PORT`, `localhost:PORT`}, otherwise 403.
- **POST checks:** every POST needs:
  - an `Origin` ∈ {`http://127.0.0.1:PORT`, `http://localhost:PORT`}, or, without an `Origin`, a `Referer` starting with one of those followed by `/`;
  - a form field `token` equal (`hmac.compare_digest`) to a `secrets.token_urlsafe(32)` made at startup.

  Anything else gets a 403, and nothing is written.
- **Every response** carries `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; form-action 'self'; frame-ancestors 'none'`, `X-Frame-Options: DENY`, `Cache-Control: no-store`, and `Referrer-Policy: same-origin`. CSS is served as `/review.css`, not inline.
- **Every database or form value** reaches HTML only through `pages.esc` (`html.escape(str(v), quote=True)`).
- **Open texts:** `review_status ∈ {"pending", "needs_manual"}`. Edit is allowed only on open texts. Approve and reject only on `pending`.
- **Copy, verbatim:**
  - the regenerate confirmation reads `This makes up to N paid model calls, one per filing.`;
  - the publish page states `Publishes facts only. Texts go live when they're approved.`;
  - the empty queue reads `The queue is empty.`
- **Regenerate limit:** defaults to `5`. Never make a live model call in tests: use `tests/llm_replay.py`'s `mock_client`.
- **Coverage:** `fail_under = 90` holds.

## Review Focus

1. **A stale page.** For example, a text regenerated in another terminal after the page loaded. "Approve item" must write nothing and show the error. Task 3 tests this.
2. **A hostile page in the same browser** posting to `localhost:8790`, or a rebinding domain whose `Host` is `evil.test:8790`: 403, and nothing is written. Task 2 tests this.
3. **Filing or model text containing `<script>`, quotes, or `javascript:`** in a quote: it must be shown inert. Quote links are built by `render.quote_link`, which encodes the text, and the `href` is escaped. Task 2 tests this.
4. **Only skipped work left.** The walk wraps around to it instead of saying the queue is empty. Task 1 tests this.
5. **No `ANTHROPIC_API_KEY`.** Regenerate says so, and every other page works. Task 5 tests this.

---

### Task 1: Walk order

**Files:** Create `openboardroom/review/walk.py`. Test: `tests/review/test_review_walk.py`.

**Interfaces (produces):**
```python
Step = Literal["item", "changes", "decide"]

@dataclass(frozen=True)
class Position:
    accession: str
    step: Step
    item_id: int | None = None   # set only for step == "item"
    def path(self) -> str: ...   # "/filing/<acc>/item/<id>", "/filing/<acc>/changes", "/filing/<acc>/decide"

def parse(path: str) -> Position | None
def positions(view: store.FilingView) -> list[Position]
def first(conn: psycopg.Connection, accession: str) -> Position
def next_after(conn: psycopg.Connection, at: Position | None) -> Position | None
def previous_item(view: store.FilingView, at: Position) -> Position | None
```

The rules:
- **`positions`** lists the filing's items that have an open text, in `view.items` order. Then comes `changes` if `view.changes` is non-empty, then `decide` if `view.stage == "in_review"`.
- **`next_after`:**
  - first, the position after `at` in `at`'s filing;
  - then the first position of each later filing in `store.queue` order;
  - then it wraps from the start of the queue, up to and including `at`'s filing's positions before `at`;
  - if `at` itself is still open, it's returned last of all;
  - `None` only when every filing has no positions.
- **`first`** gives the filing's first position, or `decide` when there are none.
- **`parse`** returns `None` for any other shape, or an id that isn't numeric.

- [ ] **Step 1: Write the failing tests**, seeding with `review_seed.seed_filing`:
  - `test_positions_follow_items_then_changes_then_decide`: an `in_review` filing with items 1 (open) and 2 (all approved), plus one supplement change (`add_supplement`), gives `[item 1, changes, decide]`.
  - `test_next_after_moves_to_next_filing_in_queue_order`: two filings. After the last position of the older one comes the first of the newer.
  - `test_next_after_wraps_to_skipped_work`: one filing with two open items. `next_after(item 2)` is `item 1`.
  - `test_next_after_returns_none_when_nothing_is_open`.
  - `test_previous_item_stays_in_filing`: `previous_item` of the first item is `None`.
  - `test_parse_round_trips_and_rejects_junk`: `parse(p.path()) == p`. `parse("/filing/x/item/abc")` and `parse("/etc")` are `None`.
- [ ] **Step 2:** `uv run pytest tests/review/test_review_walk.py -q` → FAIL (no module).
- [ ] **Step 3:** Implement `walk.py` using `store.queue` and `store.load`.
- [ ] **Step 4:** Same command → PASS, then `uv run pyright openboardroom/review/walk.py && uv run ruff check`.
- [ ] **Step 5:** Commit `[BR-71] NEW: Review walk order for the dashboard`.

### Task 2: Request guard, pages, and read-only views

**Files:** Create `openboardroom/review/web.py`, `openboardroom/review/pages.py`, `openboardroom/review/review.css`. Test: `tests/review/test_review_web.py`.

**Interfaces (produces):**
```python
@dataclass(frozen=True)
class Request:
    method: str
    path: str                 # may include a query string
    headers: Mapping[str, str]  # keys lowercased
    form: Mapping[str, list[str]]  # parsed urlencoded body; empty for GET

@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

@dataclass(frozen=True)
class App:
    reviewer: str
    port: int
    token: str
    regenerate: Callable[[psycopg.Connection, int], RegenerateResult] | None  # None: no API key
    now: Callable[[], datetime]

def handle(conn: psycopg.Connection, app: App, request: Request) -> Response
```
In `pages.py`: `esc(value: object) -> str`, plus one function per page, each returning `str`.

**Routes for this task (GET):**
- `/` redirects (303) to `next_after(conn, None)`, or renders the empty page.
- `/filing/<acc>` redirects to `walk.first`.
- The three position paths.
- `/next?after=<path>` redirects to `next_after(parse(after))`.
- `/review.css`.

Unknown paths get a 404 page. An unknown accession or item gets a 404 page that names it.

**What the pages show:**
- **The item page:**
  - the queue sidebar, from `store.queue`: ticker, accession, stage, pending/manual/changes counts, and a link to `/filing/<acc>`. The current filing is marked;
  - the header: ticker, form, meeting date, and "Proposal N of M", where M is the number of items in the filing;
  - its facts (`ITEM_COLUMNS` that are not None) and nominees;
  - the failed checks;
  - for an 8-K, the results read;
  - each text: kind, `#id`, version, origin, status, and body. Quoted facts link through `render.quote_link(view.source_url, quote)`.
- **The changes page:** each pending change as `render.change` shows it, as HTML.
- **The decide page:** the meeting's facts and every item's facts, compactly.

Every form carries hidden `token` and `at` (the current position path). The forms themselves are added in Tasks 3–5.

- [ ] **Step 1: Write the failing tests** (helper: `get(conn, app, path, host="127.0.0.1:8790")`):
  - `test_wrong_host_is_403`: `Host: evil.test:8790`, and `Host: 127.0.0.1:9999`, are 403.
  - `test_post_without_matching_origin_or_token_is_403_and_writes_nothing`. Four variants against `/text/<id>/approve`:
    - `Origin: http://evil.test`;
    - no Origin and no Referer;
    - a good Origin with a wrong token;
    - a good Origin with no token.

    Each is 403, and the text stays `pending`.
  - `test_security_headers_on_every_response`: on a 200, a 403 and a 404, the CSP, `X-Frame-Options: DENY` and `Cache-Control: no-store` are present.
  - `test_item_page_escapes_text_and_quotes`: seed a text body `<script>alert(1)</script>` and a `source_quote` containing `"><b>`. The page contains `&lt;script&gt;`, and neither `<script>alert` nor `"><b>`.
  - `test_item_page_shows_facts_texts_and_position`: it includes the title, "Proposal 1 of 2", every text's `#id`, and the source link.
  - `test_root_redirects_to_first_open_item` and `test_root_empty_queue_says_so` (`The queue is empty.`).
  - `test_unknown_path_and_accession_are_404`.
- [ ] **Step 2:** `uv run pytest tests/review/test_review_web.py -q` → FAIL.
- [ ] **Step 3:** Implement the guard, the routing table, the GET pages, and `esc`. The guard runs before routing, so a 403 never reaches the database.
- [ ] **Step 4:** Same command → PASS, then pyright and ruff.
- [ ] **Step 5:** Commit `[BR-71] NEW: Dashboard request guard and read-only pages`.

### Task 3: Text decisions

**Files:** Modify `web.py`, `pages.py`. Test: `tests/review/test_review_web_texts.py`.

**Routes (POST; each needs `at`):**

| Route | Form | Calls |
|---|---|---|
| `/text/<id>/approve` | — | `store.approve_text` |
| `/text/<id>/reject` | `reason` | `store.reject_text` |
| `/text/<id>/edit` | `body`, `reason` | `store.edit_text`, only if the text is the latest version of its kind on its item and is open; otherwise `ReviewError("text <id> is not open")` |
| `/item/<id>/approve` | `texts` (repeated) | `with conn.transaction():` `store.approve_text` for each id. Each must be a latest-version text of item `<id>`, otherwise `ReviewError` |

- **On success,** redirect (303) to `at` if that position is still open. Otherwise go to `next_after(at)`, or to `/` when that's `None`.
- **On `ReviewError`,** redirect to `at` with `?error=<message>` (urlencoded). The page shows the message above the item (escaped), and nothing is written.

The item page gains, per text:
- **Pending:** forms for Approve, Reject (reason, required), and Edit.
- **`needs_manual`:** Edit only.
- **Approved:** no forms.

The Edit form's `body` is prefilled with the current text. The page also gets an "Approve item" form listing the displayed pending ids, and a Skip link to `/next?after=<at>`.

- [ ] **Step 1: Write the failing tests:**
  - `test_approve_text_records_reviewer_and_redirects_to_same_item_while_open`: a review row exists with `reviewer == app.reviewer`, and the redirect goes back to `at`.
  - `test_last_decision_on_item_redirects_to_next_position`.
  - `test_reject_needs_reason`: blank → the page shows the error, and the status is unchanged.
  - `test_edit_of_approved_text_is_refused_and_writes_nothing`: the latest version count is unchanged, and no correction row is written.
  - `test_edit_of_needs_manual_text_is_allowed`.
  - `test_approve_item_with_stale_ids_writes_nothing`: show the item, then reject and insert a new pending version (as regenerate would). Posting the originally displayed ids → error. The other displayed text is still `pending`.
  - `test_approve_item_approves_only_displayed_ids`.
  - `test_reviewer_form_field_is_ignored`: post `reviewer=mallory`, and the recorded reviewer is `app.reviewer`.
- [ ] **Step 2:** `uv run pytest tests/review/test_review_web_texts.py -q` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Same command, then `uv run pytest tests/review -q` → PASS, then pyright and ruff.
- [ ] **Step 5:** Commit `[BR-71] NEW: Approve, edit and reject texts from the dashboard`.

### Task 4: Facts, changes, and filing decisions

**Files:** Modify `web.py`, `pages.py`. Test: `tests/review/test_review_web_filing.py`.

**Routes (POST, with the same redirect and error rules as Task 3):**

| Route | Form | Calls |
|---|---|---|
| `/item/<id>/fix` | `field` (one of `store.FIXABLE_ITEM_FIELDS`), `value`, `reason` | `store.fix_item` |
| `/filing/<acc>/fix-meeting` | `field` (one of `store.FIXABLE_MEETING_FIELDS`), `value`, `reason` | `store.fix_meeting` |
| `/change/<id>/apply`, `/change/<id>/reject` | `reason` | `store.apply_change` / `store.reject_change` |
| `/filing/<acc>/clear`, `/filing/<acc>/requeue` | `reason` | `store.clear` / `store.requeue` |

- **"Keep in review"** is a link to `/next?after=<at>`. It writes nothing.
- **Fix forms** appear on the item page (item facts) and on the decide page (meeting facts and each item's facts). The field is a `<select>` of the fixable fields.
- **The changes page** shows Apply and Reject forms on each change.

- [ ] **Step 1: Write the failing tests:**
  - `test_fix_item_changes_field_and_stays_on_item`.
  - `test_fix_rejects_unknown_field`: the error is shown, and nothing changes.
  - `test_apply_and_reject_change_then_walk_moves_on`.
  - `test_decide_page_lists_every_items_facts_even_when_all_texts_approved`.
  - `test_clear_moves_filing_out_of_review_and_redirects_to_next_filing`.
  - `test_requeue_records_reason`.
- [ ] **Step 2:** `uv run pytest tests/review/test_review_web_filing.py -q` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Same command, then `uv run pytest tests/review -q` → PASS, then pyright and ruff.
- [ ] **Step 5:** Commit `[BR-71] NEW: Fix facts, decide changes, and clear or requeue from the dashboard`.

### Task 5: Regenerate and publish

**Files:** Modify `web.py`, `pages.py`. Test: `tests/review/test_review_web_batch.py`.

**Routes:**
- **GET `/regenerate`:** shows the number of filings with rejected texts (`len(regenerate._filings(conn, None))`; promote it to the public name `filings_to_regenerate(conn, limit)`), and a `limit` field defaulting to `5`. It shows the copy `This makes up to N paid model calls, one per filing.`, where N is `min(limit, count)`.
  - **When `app.regenerate is None`,** it says `ANTHROPIC_API_KEY is not set; regenerate is unavailable.` and has no form.
  - **POST** (with `limit` a positive integer) runs `app.regenerate(conn, limit)` and renders the counts and each failure.
- **GET `/publish`:** shows the count of filings with `stage = 'checked' and form = 'DEF 14A'`, and the copy `Publishes facts only. Texts go live when they're approved.`
  - **POST** runs `publish.publish(conn, app.now())` and renders `filings`, `items` and `results`.
- **The sidebar** links both pages.

- [ ] **Step 1: Write the failing tests:**
  - `test_regenerate_page_states_paid_calls`: seed 2 filings with rejected texts and limit 5 → "up to 2 paid model calls".
  - `test_regenerate_post_runs_with_limit`: `app.regenerate` wraps `regenerate.regenerate(conn, mock_client(recorder), …)` from `llm_replay`. It's called with the posted limit, and the page shows the counts.
  - `test_regenerate_without_key_says_so_and_post_is_refused` (a 400, with no call made).
  - `test_publish_page_counts_checked_proxies_and_post_publishes`.
  - `test_get_of_regenerate_or_publish_writes_nothing`.
- [ ] **Step 2:** `uv run pytest tests/review/test_review_web_batch.py -q` → FAIL.
- [ ] **Step 3:** Implement, including the rename in `regenerate.py`, with its existing callers and tests updated.
- [ ] **Step 4:** `uv run pytest tests/review tests/pipeline -q` → PASS, then pyright and ruff.
- [ ] **Step 5:** Commit `[BR-71] NEW: Regenerate and publish from the dashboard, with confirmation`.

### Task 6: Shortcuts and `obr review serve`

**Files:** Create `openboardroom/review/shortcuts.js` and `openboardroom/review/serve.py`. Modify `openboardroom/review/cli.py` (register `serve`), `pages.py` (load `/shortcuts.js`; a `?` overlay listing the keys), `web.py` (serve the JS file via `importlib.resources`), and `README.md` (one usage paragraph). Test: `tests/review/test_review_serve.py`.

**Interfaces (produces):**
- `serve.make_server(conn: psycopg.Connection, app: App) -> http.server.HTTPServer`, bound to `("127.0.0.1", app.port)`.
- `serve.run(args) -> int`:
  - builds the `App` with `token=secrets.token_urlsafe(32)`;
  - sets `regenerate` to `None` unless `ANTHROPIC_API_KEY` is set and non-blank, otherwise to a closure over `anthropic.Anthropic()`, `extract_settings_from_env()` and `cache_dir_from_env() / "text"`;
  - sets `now=lambda: datetime.now(UTC)`;
  - prints `Reviewing as <reviewer> at http://127.0.0.1:<port>/`, then serves until Ctrl-C (exit 0).

**Shortcuts** (`shortcuts.js`, no inline script):

| Key | Action |
|---|---|
| `j` | Skip link |
| `k` | previous item: the page renders a `rel="prev"` link from `walk.previous_item` |
| `1`–`3` | focus a text |
| `a` | approve the focused text |
| `A` | the Approve item form |
| `e` | the focused text's Edit form: focus its body |
| `r` | the focused text's reason field |
| `f` | the fix form |
| `?` | toggle the overlay |

Keys are ignored while focus is in an `input`, `textarea` or `select`. `Esc` blurs the field. Ctrl/Cmd+Enter submits the focused form. The JS finds its targets through `data-key` attributes that `pages.py` renders, so the forms work unchanged without it.

- [ ] **Step 1: Write the failing tests:**
  - `test_serve_binds_loopback_only`: `make_server(...).server_address[0] == "127.0.0.1"`, with port 0 for the test.
  - `test_serve_round_trip_over_socket`: run `make_server` in a thread and `urllib.request` GET `/` with `Host: 127.0.0.1:<port>` → 200 or 303. Then shut it down.
  - `test_cli_serve_needs_reviewer`: `obr review serve` without `OBR_REVIEWER` → exit 1 and a `review:` message, as in `test_review_cli.test_cli_needs_reviewer`.
  - `test_shortcuts_js_is_served_and_pages_mark_targets`: GET `/shortcuts.js` → 200 with `content-type: text/javascript`, and the item page contains `data-key="approve-item"`.
- [ ] **Step 2:** `uv run pytest tests/review/test_review_serve.py -q` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** The full gate: `uv run ruff check && uv run ruff format --check && uv run pyright && uv run pytest` → all pass, coverage ≥ 90.
- [ ] **Step 5:** A manual smoke test against the dev database (`docker start backend-postgres-1`): `obr review serve`, open it in a browser, walk one item with the keys, then check that the decision is in `reviews`. Note the result in the PR.
- [ ] **Step 6:** Commit `[BR-71] NEW: obr review serve with keyboard shortcuts`.
