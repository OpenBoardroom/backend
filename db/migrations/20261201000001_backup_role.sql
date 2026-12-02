-- migrate:up

-- A read-only role for backups (BR-47; spec 2026-12-01-production-database-design.md).
-- pg_dump needs select on every table and sequence, dbmate's schema_migrations
-- included. The default privileges cover tables later migrations create, for
-- whichever role runs the migrations (obr_owner in production). The role is
-- created outside the migrations: infrastructure's roles.sql, or db/local/roles.sql.
grant usage on schema public to backup_ro;
grant select on all tables in schema public to backup_ro;
grant select on all sequences in schema public to backup_ro;
alter default privileges in schema public grant select on tables to backup_ro;
alter default privileges in schema public grant select on sequences to backup_ro;

-- migrate:down

alter default privileges in schema public revoke select on sequences from backup_ro;
alter default privileges in schema public revoke select on tables from backup_ro;
revoke select on all sequences in schema public from backup_ro;
revoke select on all tables in schema public from backup_ro;
revoke usage on schema public from backup_ro;
