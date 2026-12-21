# A dbmate wrapper that only reaches the local dev database (BR-91)

**Goal:** `scripts/dbmate-dev.sh <command>` runs dbmate against the laptop's Compose database, whatever `DATABASE_URL` or `.env` say.

**Spec:** the issue, OpenBoardroom/architecture#91. It's a small developer tool with no contract or user-facing change, so it has no separate spec.

## Global constraints
- URL: `postgres://obr_owner:obr_owner_local@127.0.0.1:5432/openboardroom?sslmode=disable`. It's already public in `compose.yaml` and the README.
- Flags: `--env-file /dev/null` (so `.env` is never read), `--migrations-dir <repo>/db/migrations` (so it works from any directory), and `--no-dump-schema`.
- Every argument after the script name passes through to dbmate unchanged.

## Task 1: the wrapper, test first
- `tests/test_dbmate_dev.py` runs the script with a fake `dbmate` first on `PATH` that writes its arguments to a file. The test sets `DATABASE_URL` to a production-looking URL, and the working directory holds a `.env` file naming that URL. Assertions:
  - the local URL is passed with `--url`;
  - the production URL appears nowhere in the arguments;
  - `--env-file /dev/null`, `--no-dump-schema` and an absolute `--migrations-dir` ending in `db/migrations` are passed;
  - `status --wait` arrives last, unchanged;
  - the wrapper exits with dbmate's exit code.
- `scripts/dbmate-dev.sh`: POSIX `sh`, `set -eu`, `exec dbmate …`.
- README: the local "Apply the migrations" step and the role notes use `scripts/dbmate-dev.sh up`. A note says bare `dbmate` reads `.env` and `DATABASE_URL`. The production table keeps `DATABASE_URL=… dbmate --no-dump-schema up`.
- Run `uv run pytest tests/test_dbmate_dev.py`, `uv run ruff check`, `uv run ruff format --check`, and `uv run pyright`.
