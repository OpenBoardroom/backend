#!/bin/sh
# Run dbmate against the laptop's Compose database, and only that one:
#   scripts/dbmate-dev.sh status
#   scripts/dbmate-dev.sh up
# Bare `dbmate` takes its URL from DATABASE_URL or from `.env`, either of which
# may name production. This wrapper passes the local URL itself (its password is
# the public one in compose.yaml) and reads no `.env`. It never dumps the schema:
# regenerate db/schema.sql only with scripts/dump-schema.sh.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)

# dbmate lets a later flag win, so refuse any that would choose another database.
for arg in "$@"; do
    case $arg in
        --url | --url=* | -u | -u=* | --env | --env=* | -e | -e=* | --env-file | --env-file=*)
            echo "dbmate-dev.sh only reaches the local database; drop $arg, or run dbmate itself for another one." >&2
            exit 2
            ;;
    esac
done

exec dbmate \
    --url "postgres://obr_owner:obr_owner_local@127.0.0.1:5432/openboardroom?sslmode=disable" \
    --env-file /dev/null \
    --migrations-dir "$ROOT/db/migrations" \
    --no-dump-schema \
    "$@"
