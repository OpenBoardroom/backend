# Proxies too long to extract: implementation plan (BR-82)

**Spec:** `OpenBoardroom/architecture` `docs/specs/2026-12-19-too-long-proxies-design.md` (approved 2026-12-19).

**Goal:** a proxy the API rejects as too long goes to review instead of being resent every week, and a reviewer can set aside an out-of-scope filing by its meeting date.

Executed inline, test-first. Each task: write the test, watch it fail, implement, run the covering tests; full suite, ruff and pyright before each commit.

## Task 1: Recognise "too long" in the model call (`openboardroom/extract/llm.py`)

- `TOO_LONG_MESSAGE = "prompt is too long"`; `Outcome.too_long: bool = False`.
- `_errored`: `too_long` when the type is `invalid_request_error` and the message contains it (retry stays false).
- `_error_outcome`: a 400 keeps the API's error message in the detail, capped at `_MAX_ERROR_MESSAGE`, and sets `too_long` the same way.
- Tests (`tests/extract/test_llm.py`): a batch line `invalid_request_error: prompt is too long: 1200977 tokens > 1000000 maximum` gives `too_long=True, retry=False`; another invalid request gives `too_long=False`; a direct 400 with that message gives `too_long=True` and the message in the detail; a direct 500 gives `too_long=False`.

## Task 2: Route a too-long proxy to review (`openboardroom/pipeline/extract.py`)

- `_advance`: an outcome with `too_long` records the failed run and moves the filing to `in_review`. `_apply` returns its detail with `"; sent to review: too long to extract in one call"`.
- Tests (`tests/pipeline/test_extract.py`): collect with a too-long batch error gives `in_review=1, failed=0`, the run `failed` with the API message, stage `in_review`, no direct retry, and a later `submit` sends nothing. The existing invalid-request test keeps `fetched`. Direct mode with a too-long 400 gives `in_review`.

## Task 3: Set aside a filing (`db/migrations`, `openboardroom/review/`)

- Migration `20261219000001_set_aside_decision.sql`: add `set_aside` to `reviews_decision_check` (down step restores the list). `scripts/dump-schema.sh` regenerates `db/schema.sql`.
- `store.set_aside(conn, accession, reviewer, meeting_date: str, reason) -> int`: the filing must be an `in_review` DEF 14A with no items; the date must parse (YYYY-MM-DD); refused when `covered_by_index` covers it; records `set_aside` with `after={"meeting_date": ...}`; stage `out_of_scope`.
- CLI `obr review set-aside ACCESSION --meeting-date D --reason R`; the `next` session offers it beside clear and requeue; the dashboard's decide page gets a Set aside form (date and reason) posting to `/filing/<accession>/set-aside`.
- Tests: store (happy path, covered date refused, bad date refused, not in review, has items, blank reason), CLI, session, web route and form.

## Task 4: README

- Extract section: a too-long proxy goes to `in_review` with the API's message. Review section: set aside, and when to use it.
