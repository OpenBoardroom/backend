# Production Database: Backend Part (BR-47) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prepare the backend for a production database on any Postgres 17 host: a `backup_ro` role grant, a guard against provider-only extensions, and a documented production profile.

**Architecture:**
- A migration grants `backup_ro` read on every table, now and in future, through default privileges.
- A schema test keeps `db/schema.sql` free of extensions, so the schema restores on the stock `postgres:17` image.
- The README documents how the laptop runs `obr` and dbmate against production.

**Tech Stack:** Python 3.13, psycopg 3, dbmate, pytest with Testcontainers, uv, ruff, pyright strict.

**Spec:** `architecture/docs/specs/2026-12-01-production-database-design.md` (approved 2026-12-01); ADR-0005. Sibling plans: `infrastructure/docs/plans/2026-12-01-production-database.md` and `frontend/docs/plans/2026-12-01-database-connection.md`.

## Global Constraints

- **Plain Postgres 17.** No extensions the stock `postgres:17` image lacks, and no provider features.
- **Roles:**
  - `obr_owner` owns the schema.
  - `pipeline_rw` and `web_ro` keep today's grants.
  - `backup_ro` gets select on every table, for `pg_dump`, and nothing else.
- **Migrations grant but never create roles.** Production roles come from `infrastructure/db/roles.sql`; locally, from `db/local/roles.sql`.
- **No `.env*` file is read or edited by Claude.** Quinn edits `.env.example` himself; the README carries the documentation.
- **Commits:** `[BR-47] TYPE: message`, on `task/BR-47`.

## Review Focus

1. **A table added by a later migration:** `backup_ro` can read it without a new grant. Test in Task 1.
2. **`backup_ro` writing:** an insert is refused. Test in Task 1.
3. **`backup_ro` and the `pg_dump` sequences:** a dump as `backup_ro` succeeds for the whole schema, sequences included. Test in Task 1.
4. **An extension in `schema.sql`:** the test fails, naming the extension. Test in Task 2.
5. **A rolled-back migration:** `down` revokes every grant, including the default privileges, and `up && down && up` is clean. Step in Task 1.

---

### Task 1: The `backup_ro` role grant

**Files:**
- Create: `db/migrations/20261201000001_backup_role.sql`
- Modify:
  - `db/schema.sql` (regenerate)
  - `db/local/roles.sql` (add `create role backup_ro login password 'backup_ro_local';`)
  - `tests/conftest.py`: `ROLE_PASSWORDS` gains `"backup_ro": "backup_ro_test"`, and `role_urls` includes it
- Test: `tests/db/test_backup_role.py`

**Interfaces:**
- **Produces:** the role name `backup_ro`. Infrastructure's `roles.sql` creates it, and the backup job logs in as it.

- [ ] **Step 1: Write the failing tests**
  - `test_backup_ro_reads_every_table`: as `backup_ro`, `select count(*)` succeeds on every table in `pg_tables where schemaname = 'public'`.
  - `test_backup_ro_reads_future_tables`: as the owner, `create table later_table (id int)`; then as `backup_ro`, `select count(*) from later_table` succeeds.
  - `test_backup_ro_cannot_write`: an insert into `companies` raises `InsufficientPrivilege`.
  - `test_pg_dump_as_backup_ro` (Review Focus 3): run `pg_dump -Fc` inside the Testcontainers Postgres as `backup_ro`. Exit 0, non-empty output.
- [ ] **Step 2: Run them.** Expected: FAIL, because the role has no grants.
- [ ] **Step 3: Write the migration.**
  - **up:**
    - `grant usage on schema public to backup_ro`
    - `grant select on all tables in schema public to backup_ro`
    - `grant select on all sequences in schema public to backup_ro`
    - `alter default privileges for role obr_owner in schema public grant select on tables to backup_ro`, and the same for sequences
  - **down:** the matching revokes, default privileges included.
  - Regenerate `db/schema.sql`.
- [ ] **Step 4: Run** `uv run pytest -q`. Then the local round trip, chained: `dbmate --no-dump-schema up && dbmate --no-dump-schema down && dbmate --no-dump-schema up`. Expected: all pass and clean. (Create `backup_ro` in the local database first, as the owner: `create role backup_ro login password 'backup_ro_local'`.)
- [ ] **Step 5: Commit** `[BR-47] NEW: grant a backup role read access to every table`.

### Task 2: The no-extensions guard and the production profile

**Files:**
- Test: `tests/db/test_schema.py` (add one test)
- Modify: `README.md` (a "Production" section)

- [ ] **Step 1: Write the failing test.** `test_schema_uses_no_extensions`: reading `db/schema.sql`, `re.findall(r"(?im)^CREATE EXTENSION[^;]*", text) == []`. Prove it can fail by running it against a temporary copy containing `CREATE EXTENSION IF NOT EXISTS pg_trgm;` and asserting the message names `pg_trgm`. Parametrize the reader over a path to make that possible.
- [ ] **Step 2: Run it.** Expected: the real schema passes, and the planted copy fails, naming `pg_trgm`.
- [ ] **Step 3: Write the README's "Production" section.**
  - Production runs on the host named in ADR-0005, reached only through standard URLs with `sslmode=require`.
  - `OBR_DATABASE_URL` is the `pipeline_rw` URL for `obr`.
  - The owner URL, for dbmate, is only for migrations: `DATABASE_URL=… dbmate --no-dump-schema up`.
  - Both come from the infrastructure runbooks, never from git.
  - A list of the variable names Quinn adds to `.env.example` (`OBR_DATABASE_URL`, `DATABASE_URL`), noted as edited by Quinn.
  - Point at `infrastructure/docs/runbooks/`.
- [ ] **Step 4: Run** `uv run pytest -q`, `uv run ruff check`, `uv run pyright`. Expected: clean.
- [ ] **Step 5: Commit** `[BR-47] UPDATE: guard the schema against extensions and document production`.
