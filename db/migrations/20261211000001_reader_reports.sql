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

-- Texts publish with their review status (ADR-0006). Per item and kind: the latest approved
-- version; otherwise the latest version when it is pending; otherwise nothing. A newer pending
-- version never hides an approved one, and a rejected or needs_manual newest version hides
-- only unapproved text. review_status is appended last so create or replace keeps the
-- existing columns and web_ro's grant.
create or replace view published_item_texts with (security_barrier) as
select distinct on (c.ballot_item_id, c.kind)
    c.ballot_item_id,
    c.kind,
    c.version,
    c.body,
    c.origin,
    c.review_status
from (
    select t.*, true as is_approved
    from item_texts t
    where t.review_status = 'approved'
    union all
    select t.*, false as is_approved
    from item_texts t
    where t.review_status = 'pending'
      and t.version = (
          select max(l.version) from item_texts l
          where l.ballot_item_id = t.ballot_item_id and l.kind = t.kind
      )
) c
join ballot_items bi on bi.id = c.ballot_item_id
where bi.published_at is not null
order by c.ballot_item_id, c.kind, c.is_approved desc, c.version desc;

-- migrate:down

-- Restore the view from 20261121000003_published_views.sql. Dropping a column needs
-- drop and create; web_ro's grant is restored with it.
drop view published_item_texts;
create view published_item_texts with (security_barrier) as
select distinct on (t.ballot_item_id, t.kind)
    t.ballot_item_id,
    t.kind,
    t.version,
    t.body,
    t.origin
from item_texts t
join ballot_items bi on bi.id = t.ballot_item_id
where t.review_status = 'approved' and bi.published_at is not null
order by t.ballot_item_id, t.kind, t.version desc;
grant select on published_item_texts to web_ro;

drop trigger reader_reports_limit on reader_reports;
drop function reader_reports_limit();
revoke select, update on reader_reports from pipeline_rw;
revoke insert (ballot_item_id, part, body, source_url) on reader_reports from web_report;
revoke usage on schema public from web_report;
drop table reader_reports;
