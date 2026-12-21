# OpenBoardroom backend

The data pipeline and database schema for OpenBoardroom, a neutral civic platform that explains corporate ballot items. The pipeline discovers SEC EDGAR proxy filings, extracts ballot items, and writes them to Postgres. The `obr` command runs its stages.

## Setup

- Python 3.13 with [uv](https://docs.astral.sh/uv/): `uv sync`
- [dbmate](https://github.com/amacneil/dbmate) applies the migrations in `db/`.
- Docker must be running: tests start a real Postgres with Testcontainers, and `compose.yaml` runs the local database (see [Database](#database)).
- Run the checks: `uv run pytest`, `uv run ruff check`, `uv run ruff format --check`, `uv run pyright`.

See `CLAUDE.md` and the [engineering handbook](https://github.com/OpenBoardroom/architecture/blob/main/docs/handbook.md) for working rules.

## Running the pipeline

### Configuration

Set these environment variables (`.env.example` lists them):

| Variable | Required | Meaning |
|---|---|---|
| `OBR_DATABASE_URL` | yes | Postgres URL for the pipeline, connecting as the `pipeline_rw` role |
| `OBR_EDGAR_USER_AGENT` | yes | User-Agent sent to SEC EDGAR, naming your organization and a contact address, e.g. `Example Org contact@example.org`. SEC blocks requests without one |
| `OBR_EDGAR_MAX_RPS` | no | EDGAR requests per second; at most 10 (SEC's limit), default 8 |
| `OBR_CACHE_DIR` | no | Where raw filings and their text are cached; default `./cache`. Never commit it |
| `OBR_EXTRACT_MODEL` | no | Claude model that extracts ballot items; default `claude-opus-5-5` |
| `OBR_EXTRACT_EFFORT` | no | Output effort: `low`, `medium`, `high`, `xhigh`, or `max`; default `high` |
| `OBR_EXTRACT_MAX_TOKENS` | no | Output token ceiling per filing, thinking included; a positive integer, default `64000` |
| `OBR_REVIEWER` | for `review` | Your name, recorded on every review decision |
| `ANTHROPIC_API_KEY` | for `extract` | Anthropic API key. The Anthropic SDK reads it; `obr` never does. Don't keep it in your shell environment or a file; pass it per command (see [Extract](#extract)) |

### Database

The migrations grant to the `pipeline_rw`, `web_ro`, and `web_report` roles but don't create them. In production the `infrastructure` repo creates them. Locally, `compose.yaml` runs Postgres 17.12 (the version CI uses) and creates the roles the first time it starts. A local volume made before `web_report` existed lacks it: run `create role web_report login password 'web_report_local';` once as a superuser (for example, `docker compose exec postgres psql -U obr_owner openboardroom`) before `scripts/dbmate-dev.sh up`.

**Start a local database** (Docker must be running):

```sh
docker compose up -d --wait
```

It listens on `127.0.0.1:5432` only, with database `openboardroom`. Its passwords are for this local container and are not secrets:

| Role | Password | Used by |
|---|---|---|
| `obr_owner` | `obr_owner_local` | `dbmate` (owns the tables) |
| `pipeline_rw` | `pipeline_rw_local` | `obr` (`OBR_DATABASE_URL`) |
| `web_ro` | `web_ro_local` | the frontend, later |
| `web_report` | `web_report_local` | the website's reader-report form: insert only |

**Apply the migrations** as the owner:

```sh
scripts/dbmate-dev.sh status   # what's applied and what's pending
scripts/dbmate-dev.sh up
```

The wrapper runs dbmate against this local database only. It passes the local `obr_owner` URL itself and reads neither `DATABASE_URL` nor `.env`. It refuses `--url`, `--env` and `--env-file`, so nothing on the command line can point it elsewhere. Bare `dbmate` takes its URL from `DATABASE_URL`, or from `.env` in the current directory, and either may name production. The wrapper also passes `--no-dump-schema`, which stops dbmate from rewriting `db/schema.sql` with your local `pg_dump`. CI checks that file against its own dump, so regenerate it only with `scripts/dump-schema.sh`.

**Point `obr` at it** for the session:

```sh
export OBR_DATABASE_URL="postgres://pipeline_rw:pipeline_rw_local@127.0.0.1:5432/openboardroom?sslmode=disable"
export OBR_EDGAR_USER_AGENT="Example Org contact@example.org"   # your organization and contact
```

Then run the [stages](#stages) from `companies sync` onward. A fresh database has no record of earlier downloads, so fetch downloads each filing again (448 for the 2026 season, about a minute at 8 requests per second) and overwrites the cached copies.

**Stop it** with `docker compose stop` (data kept), or wipe it with `docker compose down -v` (deletes the data volume; the roles are created again on the next start).

#### Pausing and resuming local development

Production (#47) now holds the pipeline's work and the review decisions, and is backed up nightly (see the infrastructure runbooks). The local database is for development and tests, but it may still hold work you haven't run against production. Back it up before pausing, and before anything that could delete the Docker volume (`docker compose down -v`, pruning volumes, resetting Docker).

**Shut down:**

1. Back up the database, with its row counts, outside the repository, so no git cleanup can touch it:

   ```sh
   mkdir -p ~/openboardroom-backups
   B=~/openboardroom-backups/openboardroom-$(date +%F)
   docker compose exec -T postgres pg_dump -U obr_owner -Fc openboardroom > "$B.dump"
   docker compose exec -T postgres psql -U obr_owner -d openboardroom -At -c "select string_agg(format('%s %s', t, n), E'\n' order by t) from (select table_name t, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from public.%I', table_name), false, true, '')))[1]::text::bigint n from information_schema.tables where table_schema='public' and table_type='BASE TABLE') s;" > "$B.counts.txt"
   ```

   `pg_dump` exits non-zero on failure. Check that the `.dump` file isn't empty.
2. Stop the database, keeping its volume: `docker compose stop`. Don't use `down -v`.
3. The filing cache (`cache/`, about 0.4 GB) stays on disk and needs no backup. It can be downloaded again from EDGAR, which takes about a minute per season.

**Boot up:**

- **If the volume still exists** (the usual case): `docker compose up -d --wait`. Everything is as you left it.
- **If the volume is gone,** start a fresh database and restore the latest backup. The roles are created on first start, so the restore brings back the schema, the data and the grants:

  ```sh
  docker compose up -d --wait
  B=~/openboardroom-backups/openboardroom-YYYY-MM-DD      # the latest backup
  docker compose exec -T postgres pg_restore -U obr_owner -d openboardroom --exit-on-error < "$B.dump"
  ```

  Then compare the counts. Run the same `psql` command as in step 1, writing to `/tmp/restored.counts.txt`, then `diff "$B.counts.txt" /tmp/restored.counts.txt`. No output means every table matches. Don't run dbmate first: the dump already holds the schema and dbmate's own migration table.

This restore was tested on 2026-12-01: every table's count matched, and `web_ro` read all 70 findings through `published_disclosure_findings`.

If uv warns that `VIRTUAL_ENV` doesn't match the project environment, another virtual environment is active in your shell; run `deactivate` (or ignore the warning: uv uses the project's own `.venv`).

#### Production

Production Postgres 17 runs on a managed host chosen to be replaceable (ADR-0005). The backend never names the host; everything connects through standard URLs with `sslmode=require`:

| Variable | Role | Used for |
|---|---|---|
| `OBR_DATABASE_URL` | `pipeline_rw` | `obr`, when you run the pipeline against production |
| `DATABASE_URL` | `obr_owner` | dbmate, for migrations only: `DATABASE_URL=… dbmate --no-dump-schema up` |

- **The roles** (`obr_owner`, `pipeline_rw`, `web_ro`, `backup_ro`, `web_report`) are created on any host by the infrastructure repo's `db/roles.sql`. Migrations grant to them but never create them.
  - Locally, Compose's `POSTGRES_USER` creates `obr_owner`, and `db/local/roles.sql` creates the other four when the volume is first created.
  - **A volume made before `backup_ro` existed** needs it added once, before `scripts/dbmate-dev.sh up`:

    ```sh
    docker compose exec -T postgres psql -U obr_owner -d openboardroom -c "create role backup_ro login password 'backup_ro_local';"
    ```
- **Always run migrations as `obr_owner`.** The `backup_ro` grant on future tables follows the role that runs the migration. A table created by another role, such as a host's admin login, wouldn't be readable by backups, and the restore test would fail.
- **The URLs and passwords** come from the infrastructure runbooks (`OpenBoardroom/infrastructure`, `docs/runbooks/`), never from git. Quinn adds the two variable names to `.env.example`.
- **The schema stays portable:** `tests/db/test_schema.py` fails if `db/schema.sql` creates any extension, so a backup restores on the stock `postgres:17` image.

### Stages

Run them in order:

1. `uv run obr companies sync` loads `data/companies.csv` (companies and index memberships) and `data/company_ciks.csv` (the EDGAR filer CIKs each company has used).
2. `uv run obr discover --since YYYY-MM-DD --until YYYY-MM-DD` finds new proxy statements (DEF 14A), proxy supplements (DEFA14A), and vote-result 8-Ks and 8-K/As (item 5.07) filed in that window, and records them at stage `discovered`. Coverage is any index in `COVERED_INDEXES` (`sp100` and `sp500`, in `openboardroom/companies.py`) on the meeting date. It also finds results EDGAR's item tag leaves out (see [Data-quality notes](#data-quality-notes)). For a stored meeting with a say-on-pay frequency vote, it also collects the company's 10-Qs and 10-Ks filed within 150 days after the meeting, for `frequency_decision_disclosed`; no other stage reads them. These are collected whatever the window, reading back to the meeting if needed, so a meeting stored after its season was discovered gets them on the next run. Each such meeting records how far that search has reached (`meetings.frequency_searched_through`). It records in `discovery_coverage` the span of dates it has searched for each company (never past today). Overlapping runs join, and a run after a gap starts the span again. A proxy is filed up to about six months before its meeting, so to cover a season, start the window about six months before the season's first meeting. Discover and fetch end by printing the EDGAR requests they sent, retries included, and the rate, on stderr (`EDGAR: 120 requests in 15 s (8.0 per second)`); the rate stays at or under `OBR_EDGAR_MAX_RPS`.
3. `uv run obr fetch` downloads each discovered filing's primary document into the cache, converts it to plain text, and advances it to `fetched`. It prints each failed filing as it goes and exits non-zero if any failed. If EDGAR refuses requests (HTTP 403 or 429) or can't be reached, it stops the whole run early and says why; the remaining filings stay `discovered`, so run it again later.

4. `uv run obr extract` reads each fetched proxy statement with Claude, checks the result, and advances the filing to `checked`, `in_review`, or `out_of_scope` (see [Extract](#extract)).
5. `uv run obr publish` makes the facts of every `checked` filing public and advances it to `published`. Texts become public too, labelled not yet checked, until a reviewer approves them (see [Review](#review)).
6. `uv run obr supplements` reads each fetched proxy supplement (DEFA14A) for ballot changes with Claude (see [Supplements](#supplements)).
7. `uv run obr reconcile` reads each fetched vote-result 8-K with Claude and matches its results to the stored ballot items (see [Reconcile](#reconcile)). Run `obr publish` afterwards to make reconciled results public.
8. `uv run obr procedures` reads each published proxy's vote-counting passages with Claude (see [Procedures](#procedures)). Run it before `obr quality check`.

All stages are safe to rerun: discovery skips filings it already has, fetch reuses cached documents, extract, supplements, and reconcile only take filings still at `fetched`, publish only takes filings at `checked` (and results of `reconciled` 8-Ks not yet public), procedures only takes published proxies with no read at the current prompt version, and a change a supplement already recorded is never recorded twice.

After a change to text conversion, run `uv run obr fetch --reconvert` to rebuild every cached text from its raw document (no downloads). Stages don't change; a filing whose cached document is missing or doesn't match its recorded hash is reported and left as it was.

### Running a season

The 2027 season covers the S&P 500 (spec `2026-12-18-sp500-2027-season-design.md` in `OpenBoardroom/architecture`). Run these from `backend/` as `uv run --env-file .env obr …`. **That `.env` points at the hosted production database, so `companies sync`, `discover`, `fetch` and the rest write there.** Pass `ANTHROPIC_API_KEY` per command, as in [Extract](#extract).

**Each week, in this order:**

1. `obr companies sync`, only if `data/companies.csv` or `data/company_ciks.csv` changed.
2. `obr discover --since <last run's --until> --until <today>`.
3. `obr fetch`.
4. `obr extract --submit`, `obr supplements --submit`, `obr reconcile --submit` and `obr procedures --submit`. Batches finish within 24 hours; later, run each with `--collect`.
5. `obr publish`, after all the `--collect` steps (extraction, supplements, reconcile, procedures, as applicable). It makes public both `checked` proxies and `reconciled` results, so no week's results wait for the next week.
6. Review (see the plan below).

**First run (January 2027):** sync, then `obr discover --since 2026-10-01 --until <run day>`, then `obr fetch`. Proxies for January and February 2027 meetings are filed from about November, so October 1 reaches them. An earlier start would also keep fall-2026 proxies of S&P 500-only companies: extraction pays for each (about $0.32) before setting it `out_of_scope`. A few may still arrive.

**Refreshing the list.** `data/companies.csv` holds the S&P 500 as a snapshot dated 2027-01-01 (`dates_approximate`; the current list is IVV holdings as of 2026-12-17). Refresh it in January and again before March:

```sh
uv run --env-file .env obr companies holdings PATH --index sp500 --start 2027-01-01 [--alias "BRK B=BRK-B" --alias "BF B=BF-B"] [--csv data/companies.csv]
```

It prints rows to stdout. It will also print lines that were excluded by hand last time, whenever EDGAR maps their tickers: the `data/companies.csv` header lists them (HOLX and the `SKYD/WS US` warrant, for the 2026-12-17 file). Drop the lines the header lists as excluded, and check any new Equity line that isn't a common share. Update `data/companies.csv` and its header by hand, then sync. Index changes during 2027 are recorded by hand too: an `end_date` for a company that leaves, a new row for one that joins.

**Measured first run (2026-12-19, `--since 2026-10-01`):** discover made 501 EDGAR requests in 332 s (1.5 per second) and found 100 new proxies; fetch made 100 requests in 46 s (2.2 per second). Both averages are well under the limiter's cap, `OBR_EDGAR_MAX_RPS` (default 8, which also bounds the peak). Discover makes about one request per covered company, so a weekly run takes about the same time; fetch scales with the number of new filings.

**Disk.** The cache needs about 2 GB for the S&P 500, at about 0.4 GB per 100-company season **(estimate)**.

**Review plan** (spec §4; about 500 proxies and 2,800 items, about 950 of them shareholder proposals, **estimate from 2026**):

- Publish weekly, after that week's collects.
- Clear `in_review` filings within the week.
- Check shareholder proposals before their meetings.
- Leave routine management texts for when time allows. They stay labelled "not yet checked".

`obr review queue` ends with a count line to show whether the plan is keeping up: `{n} filings in the queue: {in_review} in review, {shareholder_soon} unchecked shareholder-proposal texts with a meeting in the next 30 days, {unchecked} unchecked texts in all`.

### Extract

`obr extract` sends each `fetched` proxy statement (DEF 14A) to Claude, validates the output with four checks, and writes the meeting, ballot items, and draft texts to the database. It costs money on every call. Choose a mode:

| Command | Use it for |
|---|---|
| `uv run obr extract --filing ACCESSION` | One filing now. Development, the eval set, and retries |
| `uv run obr extract --limit N` | The next N pending filings now, one call each. Small runs |
| `uv run obr extract --submit [--limit N]` | Scheduled runs. Sends pending filings as message batches (at half price) of up to 100 filings each; `--limit` caps the total across batches. Returns at once |
| `uv run obr extract --collect` | Later, to apply the results of batches that have ended. Batches finish within 24 hours; one still running is left alone, so run `--collect` again |

`--submit` and `--collect` can't be combined, and `--filing` works only in direct mode. A collect also retries, with one direct call, any batched filing whose result is missing, expired, canceled, errored, or refused. An `invalid_request_error` is not retried: the same request would fail again, so the filing stays `fetched` with the error recorded. The exception is a prompt over the model's input limit (`prompt is too long`, in a batch or a direct call): that proxy goes to `in_review` instead, so it isn't resent every week. Proxies that big are rare (Flex Ltd.'s spin-off proxy, 3.6 MB of text with about 20 annexed agreements, was the first, on 2026-12-19).

Pass the API key per command so it is never in your shell environment (`<keychain-item>` is the name of your Keychain item):

```sh
ANTHROPIC_API_KEY="$(security find-generic-password -s <keychain-item> -w)" uv run obr extract --filing ACCESSION
```

In `--collect` runs, the last count is filings still waiting on a batch that hasn't ended (or whose results couldn't be read). Each run commits filing by filing, so a crash keeps results already paid for. It prints one line of counts and one line per failure to stderr, and exits 1 if any filing failed. What a filing's stage means afterward:

- `checked`: all four checks passed. `obr publish` makes its facts and its pending texts public; the texts are labelled not yet checked until a reviewer approves them.
- `in_review`: a check failed, the model refused, the output couldn't be written, or the prompt was too long. Nothing from it is published until a reviewer fixes its facts and clears it, requeues it for extraction, or sets it aside (see [Review](#review)). A filing whose run failed or was refused shows that run's detail in review.
- `out_of_scope`: the meeting date, confirmed by its verbatim quote, isn't covered by any index membership, so the filing is set aside. A date its quote doesn't back goes to `in_review` instead.
- `published` (after `obr publish`): its facts are public. Its pending texts are public, labelled not yet checked, and each is marked checked when a reviewer approves it.
- still `fetched`: the call failed (API error, truncated or unparseable output) or the text file is missing. Run extract again. After 2 billed failures a filing is capped: later runs skip it and report it as an error until someone looks at it.

### Supplements

`obr supplements` sends each fetched supplement, with its meeting's current items, to Claude, which reports only the ballot changes the supplement states. Most supplements (letters, presentations, notices) change nothing. It takes the same modes as `extract` (`--filing ACCESSION`, `--limit N`, `--submit`, `--collect`), costs money, and takes the API key the same way. Its runs never mix with `extract`'s.

A supplement belongs to the company's latest proxy filed on or before it whose meeting hadn't happened when the supplement was filed. It waits while that proxy isn't extracted yet, and is set aside (`out_of_scope`) when no meeting links.

Every change must carry a quote found word for word in the supplement and name an item the meeting has; otherwise nothing from that supplement is written and it goes to `in_review`. Then:

| Change | What happens |
|---|---|
| Withdrawn item | Applied at once: the item's status becomes `withdrawn` |
| Changed board recommendation | Applied at once |
| Changed director nominees, amended fact, added item | Waits for a reviewer as a pending change |

An automatic change to a published item writes a correction. While a change is pending, the published views flag the item (`has_pending_change`).

Stages after a run: `checked` (its changes were recorded, or it changed nothing), `in_review` (a quote or item reference failed, or the model refused), `out_of_scope` (no linked meeting), or still `fetched` (the call failed or the text is missing; after 2 billed failures it needs a person).

### Procedures

`obr procedures` sends each published proxy's vote-counting passages, with its published, non-withdrawn items, to Claude (BR-45, spec `2026-11-30-check-refinements-design.md`). Code selects the passages: each paragraph that mentions abstentions, broker non-votes, withheld votes, the vote required, or the shareholder-proposal deadline, with one paragraph either side, capped at 8,000 words. It also sends the proxy's tables about abstentions or broker non-votes, rebuilt from the raw HTML (`cache/raw`): one row per line, cells joined by ` | `, and a cell that spans several rows repeated on each row it covers, since plain-text conversion keeps a merged cell only once (Intel's 2026 proxy gives items 3 to 8 the cells of item 2 that way). A quote may be a whole table row; quotes are checked against the proxy text and these rows. Bumping the prompt version makes every published proxy pending again, so after a bump, re-read only the proxies that need it with `--filing`, or budget for the whole season. For each item, the model records how abstentions, broker non-votes and withheld votes are counted: `counted_against`, `no_effect`, `not_counted`, `counted_for_quorum_only`, `not_applicable`, or `not_stated`. It also records the Rule 14a-8 proposal deadline for the next meeting.

It takes the same modes as `supplements` (`--filing ACCESSION`, `--limit N`, `--submit`, `--collect`), costs money (about $0.02 a proxy batched, **estimate**), and takes the API key the same way.

Every effect except `not_stated` needs a quote found word for word in the proxy, `not_applicable` included. Every item sent must appear once. The deadline's quote must state the date and be about inclusion in the proxy materials ("14a-8", "proxy statement" or "proxy materials"), not the advance-notice or Rule 14a-19 deadline. If anything fails, nothing is written, with one exception: when the only problem is the deadline (often a date stated in a sentence of its own), the verified items are stored and the deadline stays unknown. A `not_applicable` broker non-vote must quote the proxy saying brokers may vote on the matter (a routine matter, discretion, or permission to vote) or that no broker non-votes are expected. An answer on withheld votes for an item that isn't a plurality director election is neither checked nor stored. After a fix to these checks, `uv run obr procedures --recheck` checks the stored reads in review again, with no API call; the run's detail keeps the earlier failures. The run keeps its failing checks, and the items show as `unclear` in `obr quality review`. The proxy's stage never changes, even on a refusal, so a published proxy stays published. Results go to `item_vote_procedures` and `meetings.proposal_deadline`.

### Reconcile

`obr reconcile` sends each fetched 8-K, with the items of the company's latest stored meeting, to Claude, which reads the Item 5.07 results: the meeting date, and per item and nominee the counts and the outcome the company states. It takes the same modes as `extract` (`--filing ACCESSION`, `--limit N`, `--submit`, `--collect`), costs money, and takes the API key the same way. An 8-K with no stored meeting in the 60 days before it is set aside without a call.

Nothing from an 8-K is written unless all of these hold:

- Every count appears word for word in the 8-K (digit-group commas aside), so a number the model invented or read from the wrong column sends the 8-K to review. The one exception is zero broker non-votes, which 8-Ks often state in words ("There were no broker non-votes"); broker non-votes enter no outcome.
- Each row's counts are printed together, rows come in the order the read gives them, for comes before against, and a nominee's counts follow that nominee's name. This catches counts swapped between columns, rows, or nominees. Surnames are found with accents, dashes, and curly apostrophes folded; a nominee whose surname the 8-K doesn't print at all goes to review.
- The date quote and each stated outcome's quote are found in the 8-K, and the date quote states the meeting date.
- A stored meeting is on that date (otherwise the 8-K is `out_of_scope`).
- Each item and nominee matches a stored one, once, and every active stored item has a result. Nominees match when their surnames agree and their given names are compatible: titles (Dr., Mr.), suffixes and degrees (Jr., CBE, Ph.D.) are ignored, and a shared given or middle name counts (Brant Bonin Bough, Bonin Bough); "Last, First" order is read as "First Last"; an initial matches a name that starts with it; a nickname in parentheses counts; and a shortened first name of at least four letters matches its long form (Geoff, Geoffrey). A shorter nickname (Bob for a stored Bo) goes to review, as do two stored nominees that can't be told apart. A withdrawn item with votes goes to review too.
- No item already has results from another 8-K (an amendment, say): a person chooses between them. Clearing such an 8-K in review is refused too.
- Where the outcome can be computed from the counts and the item's stored vote standard, it agrees with the outcome the company states.

Stages after a run: `reconciled` (its results were written), `in_review` (a check or match failed, or the model refused), `out_of_scope` (no stored meeting), or still `fetched` (the call failed or the text is missing; after 2 billed failures it needs a person). Results go public on the next `obr publish`, for items that are published.

`uv run obr reconcile --recheck` checks the stored reads of 8-Ks in review again, without a call (and without the API key). Use it after a fix to the checks or to name matching: each 8-K whose latest read now passes is reconciled, one whose stated date links no stored meeting is set `out_of_scope`, and the rest stay in review with fresh check results. The run's detail keeps the failures that first sent the 8-K to review, across later rechecks. An 8-K whose model refused has no read, so it isn't rechecked; requeue it instead.

`uv run obr reconcile --report [--season YYYY]` prints how many of a season's published, active items, at meetings already held, have a reconciled outcome. A director election counts when every nominee has counts from a reconciled 8-K, since a plurality election has no outcome of its own. The target is above 98%.

### Review

A person reviews every filing, but a text doesn't wait for that. Facts publish on passing checks, and a pending text is public with the label not yet checked. An approved text is never replaced: a newer version stays hidden until someone approves it, and a rejected newest version doesn't hide the approved one. A filing that failed a check stays `in_review` until a reviewer clears it. Set `OBR_REVIEWER` to your name for these commands. They need the database URL but not the EDGAR User-Agent.

A typical pass:

1. `uv run obr publish` makes the facts of `checked` filings public.
2. `uv run obr review next` walks the queue. Approve, edit, or reject each text, and resolve reader reports (see below); fix facts on `in_review` filings with `obr review fix`, then clear them. Skipping an item leaves it for the next pass, and quitting keeps every decision made.
3. `uv run obr review regenerate` rewrites the texts you rejected (costs money). They come back to the queue as pending.
4. `uv run obr review next` again for the rewritten texts.
5. `uv run obr publish` again for filings you cleared, so their facts go public.

To do the same pass in a browser, run `uv run obr review serve` (optional `--port`, default 8790) and open the address it prints. [Running the review dashboard](#running-the-review-dashboard) covers setup, starting and stopping it.
- **What it shows:** one item at a time, with its facts and source quotes next to its texts. After each decision the next item opens, in the same order as `obr review next` (it keeps the tier a filing had when you arrived). Its sidebar lists the queue, and links to regenerate and publish, each behind a confirmation page.
- **What you can do there:** everything `obr review next` does, plus resolving reader reports. It edits texts that are still open. On an approved text, its Correct button appears only on an item with open reports; it does what `obr review edit` does and writes a correction.
- **Shortcuts:** press `?` for the list.
- **Access:** it listens on `127.0.0.1` only, and refuses requests from other host names or other sites. Regenerate is available only when `ANTHROPIC_API_KEY` is set.

| Command | What it does |
|---|---|
| `uv run obr review queue` | List filings waiting for review, in four tiers: (1) an open reader report, oldest report first; (2) `in_review` filings of any form, or pending supplement changes, oldest filing first; (3) unchecked (pending or needs-manual) shareholder-proposal texts for meetings not yet held, soonest meeting first; (4) the rest, upcoming meetings soonest first, then held ones most recent first. A filing with an open report is listed even if nothing else waits; its line ends with the report count. The list ends with a count line (see [Running a season](#running-a-season)) |
| `uv run obr review next` | Walk the queue in that order, keeping the tier a filing had when you arrived: it goes in key order from there and wraps round, so a filing that gets a report mid-session doesn't jump ahead. Shareholder items come first within a filing. Each item is shown before its prompt. Per item: approve all its texts, approve, edit, or reject one, skip, or quit. An edit reads lines until one holding only `.`, then a reason, then asks before saving; a text can't be edited to empty, so approve a text that should stay empty. Per `in_review` filing: clear, requeue, or keep. It lists an item's open reports but doesn't prompt to resolve them. Every decision is saved as you make it |
| `uv run obr review show ACCESSION` | Print one filing: facts, failed checks, quotes with links that jump to them in the EDGAR document, texts with their ids, and each side's argument length (flagged `UNEVEN` when they differ by more than a quarter, `ONE-SIDED` when one is missing), and the item's open reader reports |
| `uv run obr review approve TEXT_ID` / `approve-item ITEM_ID` | Approve one text, or all of an item's pending texts |
| `uv run obr review edit TEXT_ID --body TEXT --reason R` | Replace a text with your own, which is approved. The model's text is kept |
| `uv run obr review reject TEXT_ID --reason R` | Reject a text so `regenerate` rewrites it. A second rejection in a row marks it for writing by hand (use `edit`) |
| `uv run obr review resolve-report ID --status S [--note N]` | Resolve one reader report. `S` is `fixed`, `no_change`, or `spam`. A report already resolved is refused |
| `uv run obr review resolve-reports ITEM_ID --status S [--note N]` | Resolve all of an item's open reader reports the same way |
| `uv run obr review fix ITEM_ID FIELD VALUE --reason R` | Change one fact of an item: `title`, `type`, `category`, `effect`, `lead_filer`, `representative`, `co_filers`, `board_recommendation`, `vote_base`, `vote_threshold_pct`, `abstentions_count_against`, `vote_standard_text`, `request`, or `status`. `""` means none; separate co-filers with `;`; abstentions take `true` or `false` |
| `uv run obr review fix-meeting ACCESSION FIELD VALUE --reason R` | Change one fact of a meeting: `kind`, `meeting_date`, `meeting_time`, `format`, `record_date`, or `shares_outstanding`. Dates are `YYYY-MM-DD` |
| `uv run obr review clear ACCESSION --reason R` | Move an `in_review` filing to `checked` once its facts are right. For an 8-K, use this when its read is right and the mismatch is ours (a nickname, say): it writes the results that match (leaving out any whose stated and computed outcomes differ), lists the rest in the review record, and moves the 8-K to `reconciled`. Refused when the read failed a count, quote, or schema check, or names a date with no stored meeting |
| `uv run obr review requeue ACCESSION --reason R` | Send an `in_review`, `checked`, `out_of_scope`, or `reconciled` filing back to extraction (for a missing or extra item, or an 8-K to read again). Deletes its extraction rows, including billed runs, so their token counts are lost and the two-failure cap starts over, and an 8-K's results; keeps the review record. Refused once any of its items or results is published |
| `uv run obr review set-aside ACCESSION --meeting-date YYYY-MM-DD --reason R` | Set aside an `in_review` proxy with no facts (one too long to extract, say) whose meeting date, read in the document, no index membership covers. Moves it to `out_of_scope` and records the date. Refused when a membership covers the date; for a proxy that big in coverage, there is no hand entry yet (BR-82). Also `[s]` in `next` and Set aside on the dashboard |
| `uv run obr review apply-change ID --reason R` / `reject-change ID --reason R` | Decide a pending change from a supplement. Applying a nominee change replaces the nominees; an amended fact follows the `fix` rules; an added item is created unpublished with a pending summary, and its filing returns to `checked` so the next `obr publish` publishes it. `review next` offers these after a filing's items |
| `uv run obr review regenerate [--limit N]` | Rewrite rejected texts with Claude, one call per filing. **Costs money**; pass the API key as for `extract`. A text you edited or requeued while the call ran is left as you changed it and reported |

A change to a public value writes a correction record, which the public correction log shows: a fact fix on a published item, an edit of an approved text on a published item, approving a new version that replaces an approved text, an applied change from a supplement, or an automatic withdrawal or recommendation change on a published item.

Corrections cover only changes to approved texts. Approving a pending text that no approved text preceded writes none, since nothing checked changed.

**Reader reports.** Readers send a report about an item's summary, an argument, or its facts through the website's form, which writes to `reader_reports` with the insert-only `web_report` login. A report is a message of 10 to 2,000 characters and an optional `https://` link. Report text is untrusted: the dashboard and terminal show it escaped, and a link only as text. A filing with an open report goes to the front of the queue (tier 1, oldest open report first), even when nothing else waits, and leaves the queue when its reports are resolved. Resolve a report as `fixed` (you changed something), `no_change`, or `spam`, with an optional note. In the dashboard, an item shows its open reports, each with Resolve, and there is a Resolve all. From the terminal, use `obr review resolve-report` and `resolve-reports`. A report can't be reopened.

The form refuses a new report once an item has 20 open reports or 2,000 are open in all (message `report limit reached`). If a flood fills the limit, resolve the junk as `spam` with `resolve-reports ITEM_ID --status spam`, which frees the room.

A supplement in review has written none of its changes. Requeue it to read it again (for example, after a quote typo), or clear it to discard its changes, for one that truly changes nothing. A supplement whose changes were already recorded can't be requeued; decide its changes instead. A rejected change is not proposed again when a supplement is re-read.

#### Running the review dashboard

The dashboard runs on your laptop and writes straight to whichever database `OBR_DATABASE_URL` names. Review against **production**: its decisions are the ones the site shows. The local database is for development and tests. A decision made there never reaches the site.

**Set up (once per laptop):**

1. `uv sync` in this repo.
2. In `backend/.env` (git ignores it; `.env.example` lists the names):
   - `OBR_DATABASE_URL`: production, as `pipeline_rw`, with `sslmode=require`. The URL comes from the infrastructure runbooks (`docs/runbooks/setup-database.md`, step 5), never from git.
   - `OBR_REVIEWER`: your name, in double quotes if it has a space (`OBR_REVIEWER="Ada Lovelace"`). It is recorded on every decision, and the page can't change it. Without the quotes uv can't read the line, warns `Failed to parse environment file`, and drops the setting.
3. Keep `ANTHROPIC_API_KEY` out of `.env`. Only regenerate needs it (see step 2 below).

Docker isn't needed to review production.

**Start:**

1. From `backend/`:

   ```sh
   uv run --env-file .env obr review serve
   ```

   `--env-file` loads `.env` for this one command, so nothing stays in your shell. The command prints `Reviewing as <name> at http://127.0.0.1:8790/`; open that address. Check the name. A missing setting prints `review: …` and exits instead.
2. **To allow regenerate** (it costs money, one model call per filing), pass the key for this run only, as for `extract`:

   ```sh
   ANTHROPIC_API_KEY="$(security find-generic-password -s <keychain-item> -w)" uv run --env-file .env obr review serve
   ```

   Without the key, regenerate says it's unavailable, and every other page works.
3. If port 8790 is taken (for example, by a dashboard still running in another terminal), stop that one, or pass `--port 8791`.

Every decision is saved when you make it, so there's nothing to save before you stop. To check what's left, open the dashboard's start page ("The queue is empty." when you're done) or run `uv run --env-file .env obr review queue`. Facts of filings you cleared go public on the next `uv run --env-file .env obr publish`, or from the dashboard's Publish page.

**Stop:**

1. Press Ctrl-C in the terminal running `obr review serve`. It closes its database connection and exits.
2. Close the browser tab. Its form token was made when the server started, so a stale tab can't submit to a later run: reload it after you restart.
3. Nothing else is left running when you review production. If you started the local database for development, stop it with `docker compose stop`, which keeps its data. Never use `docker compose down -v`; see [Pausing and resuming local development](#pausing-and-resuming-local-development).

**To try it on the local database instead** (development only), start it as in [Database](#database), then point this one run at it:

```sh
OBR_DATABASE_URL="postgres://pipeline_rw:pipeline_rw_local@127.0.0.1:5432/openboardroom?sslmode=disable" OBR_REVIEWER="<your name>" uv run obr review serve
```

### Discovery notices

`obr discover` may print two kinds of notice. Neither changes the database; each asks a person to check something:

- **8-K12B** (`covered company … filed an 8-K12B`): a successor company has taken over as the filer, for example after a holding-company reorganization. The successor usually files under a new CIK.
- **CIK drift** (`EDGAR now maps this ticker to CIK …, which isn't linked`): EDGAR's ticker file maps a covered company's ticker to a CIK the company doesn't have yet. Discovery never polls an unlinked CIK, so that CIK's filings are missed until it is linked. If the notice says EDGAR's ticker file doesn't list the ticker at all, check whether the ticker changed.

To link a new CIK, confirm it from the 8-K12B or the company's filings on EDGAR, add a row to `data/company_ciks.csv` with the dates each CIK was in use and a source note, then run `uv run obr companies sync` again. Linking is always a manual edit.

### Data-quality notes

Discovery trusts EDGAR's form and item tag, which companies don't always set as they file. So, for every stored meeting held at least 7 days ago with no results filing (an 8-K or 8-K/A filed within 30 days after it), `obr discover` reads the company's untagged 8-Ks and 8-K/As from the 14 days after the meeting (up to `--until` and today) and collects any whose text has the item's heading at the start of a line: "Item 5.07" followed by its title, "Submission of Matters to a Vote". A mention of Item 5.07 elsewhere doesn't count, and a candidate whose document EDGAR doesn't have is skipped. The documents read are cached under `cache/candidates/`, so a meeting still waiting on its results costs no new downloads on later runs. Anything collected still goes through every reconcile check. Gap detection runs inside discovery's one transaction, so an EDGAR refusal late in a run rolls back the whole run; rerun it later.

Each find is recorded in the internal `data_quality_notes` table, which is never public, and counted in the output (`data-quality notes: 1 results_untagged`):

| Kind | Recorded when |
|---|---|
| `results_untagged` | A results filing whose EDGAR item tag omits 5.07, found by its heading or added by hand |
| `results_in_amendment` | Results filed as an 8-K/A |
| `results_missing` | A held meeting with no results filing found in the 14 days searched. Marked resolved, not deleted, once a later run or a manual add finds it |

A note states what was found and where (`Item 5.07 heading in the document; EDGAR item tag 5.02,9.01`), never a judgment. Rerunning discovery adds no duplicates. The notes are the evidence base for the data-quality feature (OpenBoardroom/architecture#35).

For a results filing neither path finds, add it by hand: `uv run obr discover --filing ACCESSION --company TICKER`. The accession must be in that company's EDGAR submissions and be an 8-K or 8-K/A; it is stored at `discovered`, then fetched and reconciled like any other.

### Vote-disclosure checks

`obr quality` checks every covered company's vote disclosures against written criteria in two tiers, applied the same way to every company (spec `2026-11-30-vote-disclosure-checks-design.md`, part A of OpenBoardroom/architecture#35). It reads stored data only and makes no API calls. Nothing here is public yet: publishing the findings is part C, and outreach is part B.

**Required disclosures** are what the rules require. Their citations were checked against the rule text on 2026-11-30 (#43), and the verbatim text is in the spec's update:

| Check | Basis |
|---|---|
| `results_timely` | Form 8-K Item 5.07: results within 4 business days of the meeting (weekends and federal holidays excluded) |
| `results_filed` | Form 8-K Item 5.07: results are filed |
| `frequency_decision_disclosed` | Item 5.07(d): the board's say-on-pay frequency decision, by the earlier of 150 days after the meeting and 60 days before the Rule 14a-8 proposal deadline the proxy states (150 days when none is stored). 8-Ks, 8-K/As, 10-Qs, 10-Ks and proxies in that window are read, since a decision reported in any of them satisfies the rule (Form 8-K General Instruction B.3). A deadline that, less 60 days, falls before the meeting is ignored. `unclear` until the limit passes, while discovery's coverage of the company doesn't span the window, while the meeting's own 10-Q and 10-K search hasn't reached the limit, or while a filing in it has no text |
| `vote_required_stated` | Schedule 14A Item 21(a): the vote required, except for auditor approval |
| `vote_counting_stated` | Schedule 14A Item 21(b): how votes are counted. Read from `obr procedures`. Abstentions and broker non-votes must be stated for every item, except in a plurality director election, where withheld votes and broker non-votes must be. On a routine matter, a quoted statement that brokers may vote counts. A miss names what's missing. `unclear` when the item has no procedures read, or when the read gave no answer for a part that applies |

**Filing practices** are what makes vote information simple to find, read and use, even where no rule requires it:

| Check | Practice |
|---|---|
| `results_machine_readable` | Counts are readable text in the 8-K |
| `vote_standard_plain` | The vote required names its base and threshold |
| `proxy_searchable` | The proxy is text, not scanned images (at least 20 words per 10 KB of raw document) |
| `results_tagged` | EDGAR's item tag includes 5.07 |
| `results_standalone` | Results aren't inside an amendment to an unrelated filing |
| `outcome_stated` | Each item's outcome is stated in words |

**How results work:**
- Each check has a phase. Proxy checks (`vote_required_stated`, `vote_counting_stated`, `vote_standard_plain`, `proxy_searchable`) run for every meeting in the season whose proxy is published, upcoming ones included, since a disclosure gap matters most before the vote. Results checks wait until the meeting is held.
- Every check records a result for every subject (meeting, item, results filing or proxy), passes included. The four outcomes are `meets`, `misses`, `not_applicable` and `unclear`.
- A person confirms or dismisses every `misses` with a reason, and only confirmed misses count. An `unclear` result never counts as a miss.
- A subject that leaves a season's scope (a meeting moved, or a results filing replaced by the one vote results link to) has its results superseded on the next run.
- Rerunning leaves unchanged results and their reviews alone. A changed result gets a new row, and the old one and its reviews are kept.
- Evidence comes from fixed templates with only facts filled in, never a judgment.

| Command | What it does |
|---|---|
| `uv run obr quality check [--season YYYY]` | Run every check over the season. Run `obr discover` first, so EDGAR item tags are stored and each frequency meeting's 10-Q and 10-K search is recorded (without it, frequency results are `unclear`), and `obr procedures` before it, so counting results have a read |
| `uv run obr quality review [--season YYYY] [--check ID]` | Walk the results waiting for review, upcoming meetings first (soonest first): confirm, dismiss, decide one check for a whole meeting, skip, or quit. A whole-meeting decision lists the results it covers, all with the same outcome as the one shown, and asks before deciding. An `unclear` result can only be dismissed, because its evidence states no shortfall; fix the data and re-run instead. Needs `OBR_REVIEWER`, and every decision needs a reason |
| `uv run obr quality show TICKER [--season YYYY]` | Print a company's results and their review states |
| `uv run obr quality report --season YYYY [--by-company]` | Counts per check: subjects, companies, meets, confirmed misses, not applicable, and awaiting review. There is no score or ranking. Upcoming meetings checked on their proxies are listed by name and date. Companies with no meeting to check are listed separately as not checked, with the reason ("no proxy discovered yet" while the season is open) |

#### Public findings

Part C of #35 (spec `2026-11-30-vote-disclosure-findings-design.md`; ADR-0004). A **finding** is a miss a person confirmed. It gets a stable id and a public status, and only findings name a company: unconfirmed results appear only as anonymous counts.

| Status | When |
|---|---|
| `verified` | A person confirmed the miss |
| `resolved` | A later check run found the check now passes: the company corrected it |
| `disputed` | A correction request is open |
| `withdrawn` | A person dismissed it after confirming. It stays public with the reason |

**What changes a status:**
- A confirmation stands until a person dismisses it, or a run finds the check passing.
- A re-run that only changes the wording or data puts the new result back in review. The public evidence stays what a person confirmed.
- Only dismissing evidence a person confirmed withdraws a finding. Dismissing a replacement result nobody confirmed, such as a rewording or an unclear result, clears that result and leaves the finding as it was.
- Upholding a dispute returns the finding to its status before the dispute, so a finding the company already corrected stays resolved.
- **Public text:** a dispute's summary, a dispute's close reason, and the reason for dismissing a confirmed finding are shown publicly, word for word. State them neutrally, as facts about the filing, and leave out personal details.
- Every change is kept with its date.

| Command | What it does |
|---|---|
| `uv run obr quality show TICKER` | Each result, and for findings, `finding N (status)` |
| `uv run obr quality dispute open FINDING --raised-by company\|public\|reviewer --summary TEXT` | Record a correction request; the finding shows as `disputed` |
| `uv run obr quality dispute close DISPUTE --outcome upheld\|withdrawn --reason TEXT` | `upheld`: verified again, unless the company corrected it meanwhile. `withdrawn`: records a dismissal, and the finding stays public as withdrawn. The reason is shown publicly |

The frontend reads four views as `web_ro`:
- `published_disclosure_findings`: findings with status, confirmed evidence and dates
- `published_disclosure_finding_events`: each finding's history
- `published_disclosure_counts`: anonymous counts per season and check. The buckets `meets`, `not_applicable`, `awaiting_review`, `dismissed`, `verified` and `disputed` sum to `subjects`
- `published_disclosure_checks`: the check definitions, written from the code's list by each `obr quality check`

The report pages come after the database connection (#47).

## License

Code is licensed AGPL-3.0-only; see `LICENSE`. The license for generated content is set by ADR-0002 in [OpenBoardroom/architecture](https://github.com/OpenBoardroom/architecture).
