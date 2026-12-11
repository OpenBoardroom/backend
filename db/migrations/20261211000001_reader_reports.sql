-- migrate:up

-- Anonymous reader reports of a possible error in a published text (BR-74; spec
-- 2026-12-11-unchecked-texts-and-reader-reports-design.md, ADR-0006). The public site
-- inserts through its own login, web_report, which is created outside the migrations
-- (infrastructure's roles.sql, or db/local/roles.sql).
create table reader_reports (
    id bigint generated always as identity primary key,
    ballot_item_id bigint not null references ballot_items on delete restrict,
    part text not null check (part in ('summary', 'proponent_argument', 'board_argument', 'facts')),
    body text not null check (char_length(body) between 10 and 2000),
    -- Shown to the reviewer as text, never as a link.
    source_url text check (char_length(source_url) <= 500 and source_url like 'https://%'),
    received_at timestamptz not null default now(),
    status text not null default 'open' check (status in ('open', 'fixed', 'no_change', 'spam')),
    resolved_by text,
    resolved_at timestamptz,
    note text,
    check ((status = 'open') = (resolved_at is null))
);

create index reader_reports_open_idx on reader_reports (ballot_item_id) where status = 'open';

-- web_report may insert four columns and nothing else: no select (so no returning), and it
-- cannot set status, so every report starts open.
grant usage on schema public to web_report;
grant insert (ballot_item_id, part, body, source_url) on reader_reports to web_report;
grant select, update on reader_reports to pipeline_rw;

-- Bound the open reports: 20 per item, 2,000 in all. The function is security definer
-- because web_report cannot select, and it must still count. Resolved reports don't count.
-- The table is schema-qualified, and pg_temp comes last, so a temp table can't shadow it.
create function reader_reports_limit() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
    if (select count(*) from public.reader_reports
        where ballot_item_id = new.ballot_item_id and status = 'open') >= 20
       or (select count(*) from public.reader_reports where status = 'open') >= 2000 then
        raise exception 'report limit reached';
    end if;
    return new;
end;
$$;

create trigger reader_reports_limit before insert on reader_reports
    for each row execute function reader_reports_limit();

-- migrate:down

drop trigger reader_reports_limit on reader_reports;
drop function reader_reports_limit();
revoke select, update on reader_reports from pipeline_rw;
revoke insert (ballot_item_id, part, body, source_url) on reader_reports from web_report;
revoke usage on schema public from web_report;
drop table reader_reports;
