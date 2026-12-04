-- migrate:up
-- The site orders companies by their latest filing (BR-56, spec
-- 2026-12-04-ballot-pages-design.md), so each published meeting says when its
-- proxy and its latest published results were filed. Columns are appended;
-- existing ones keep their order (the frontend contract). Item addresses
-- include the meeting date, so a meeting without a date or kind isn't exposed.
create or replace view published_meetings with (security_barrier) as
select
    m.id,
    m.company_id,
    c.cik,
    c.ticker,
    c.name as company_name,
    m.kind,
    m.meeting_date,
    m.meeting_time,
    m.format,
    m.record_date,
    m.shares_outstanding,
    m.date_quote,
    f.source_url,
    f.filed_at as proxy_filed_at,
    r.filed_at as results_filed_at,
    -- "Amended" only when the latest report amends an earlier one: BNY's first
    -- and only 2026 report is an 8-K/A amending an unrelated filing (#35).
    case when r.filed_at is null then null
         else r.form = '8-K/A' and r.filings > 1
    end as results_amended
from meetings m
join companies c on c.id = m.company_id
join filings f on f.id = m.proxy_filing_id
left join lateral (
    select
        (array_agg(rf.filed_at order by rf.filed_at desc, rf.id desc))[1] as filed_at,
        (array_agg(rf.form order by rf.filed_at desc, rf.id desc))[1] as form,
        count(*) as filings
    from (
        select distinct rf.id, rf.filed_at, rf.form
        from vote_results vr
        join ballot_items bi on bi.id = vr.ballot_item_id
        join filings rf on rf.id = vr.source_filing_id
        where bi.meeting_id = m.id
          and vr.published_at is not null
          and bi.published_at is not null
    ) rf
) r on true
where m.meeting_date is not null
  and m.kind is not null
  and exists (
    select 1 from ballot_items bi
    where bi.meeting_id = m.id and bi.published_at is not null
);

-- migrate:down
-- Postgres can't drop columns with `create or replace`, so the view is
-- recreated as in 20261121000003_published_views.sql, with its grant.
drop view published_meetings;

create view published_meetings with (security_barrier) as
select
    m.id,
    m.company_id,
    c.cik,
    c.ticker,
    c.name as company_name,
    m.kind,
    m.meeting_date,
    m.meeting_time,
    m.format,
    m.record_date,
    m.shares_outstanding,
    m.date_quote,
    f.source_url
from meetings m
join companies c on c.id = m.company_id
join filings f on f.id = m.proxy_filing_id
where exists (
    select 1 from ballot_items bi
    where bi.meeting_id = m.id and bi.published_at is not null
);

grant select on published_meetings to web_ro;
