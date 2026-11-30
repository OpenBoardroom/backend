-- migrate:up

-- Public views of vote-disclosure findings (BR-35 part C; spec
-- 2026-11-30-vote-disclosure-findings-design.md; ADR-0004). Security barriers,
-- as in 20261121000003_published_views.sql. Only findings a person confirmed
-- name a company; everything else is an anonymous count. Columns are the
-- frontend contract (tests/contract/views.json).

create view published_disclosure_findings with (security_barrier) as
with latest as (
    select distinct on (finding_id) finding_id, status, at, reason, disclosure_check_id
    from disclosure_finding_events order by finding_id, id desc
), confirmed as (
    -- The evidence a person checked: the latest confirmation's row.
    select distinct on (finding_id) finding_id, disclosure_check_id
    from disclosure_finding_events where status = 'verified' order by finding_id, id desc
)
select
    f.id as finding_id,
    f.season,
    c.ticker,
    c.name as company_name,
    f.check_id,
    f.tier,
    case
        when f.ballot_item_id is not null then 'item ' || bi.number
        when f.meeting_id is not null then 'meeting ' || m.meeting_date::text
        else fl.accession
    end as subject_label,
    coalesce(m.meeting_date, im.meeting_date, pm.meeting_date) as meeting_date,
    coalesce(fl.accession, mp.accession, ip.accession) as accession,
    l.status,
    l.at as status_at,
    l.reason as status_reason,
    f.first_verified_at,
    ce.evidence,
    ce.source_url,
    case when l.status = 'resolved' then le.evidence end as resolution_evidence
from disclosure_findings f
join companies c on c.id = f.company_id
join latest l on l.finding_id = f.id
left join confirmed cf on cf.finding_id = f.id
left join disclosure_checks ce on ce.id = cf.disclosure_check_id
left join disclosure_checks le on le.id = l.disclosure_check_id
left join ballot_items bi on bi.id = f.ballot_item_id
left join meetings im on im.id = bi.meeting_id
left join filings ip on ip.id = im.proxy_filing_id
left join meetings m on m.id = f.meeting_id
left join filings mp on mp.id = m.proxy_filing_id
left join filings fl on fl.id = f.filing_id
left join meetings pm on pm.proxy_filing_id = f.filing_id;

create view published_disclosure_finding_events with (security_barrier) as
select e.finding_id, e.status, e.at, e.reason
from disclosure_finding_events e;

create view published_disclosure_counts with (security_barrier) as
with finding_status as (
    select distinct on (finding_id) finding_id, status
    from disclosure_finding_events order by finding_id, id desc
), live as (
    select
        dc.season, dc.check_id, dc.tier, dc.company_id, dc.outcome,
        (select r.decision from disclosure_check_reviews r
         where r.disclosure_check_id = dc.id order by r.id desc limit 1) as decision,
        fs.status as finding_status,
        coalesce(dm.meeting_date, im.meeting_date, pm.meeting_date) as meeting_date,
        coalesce(dc.meeting_id, bi.meeting_id, pm.id) as meeting_id
    from disclosure_checks dc
    left join disclosure_findings f
        on f.check_id = dc.check_id
       and f.meeting_id is not distinct from dc.meeting_id
       and f.ballot_item_id is not distinct from dc.ballot_item_id
       and f.filing_id is not distinct from dc.filing_id
    left join finding_status fs on fs.finding_id = f.id
    left join meetings dm on dm.id = dc.meeting_id
    left join ballot_items bi on bi.id = dc.ballot_item_id
    left join meetings im on im.id = bi.meeting_id
    left join meetings pm on pm.proxy_filing_id = dc.filing_id
    where dc.superseded_at is null
)
select
    l.season,
    l.check_id,
    l.tier,
    count(*) as subjects,
    count(distinct l.company_id) as companies,
    count(*) filter (where l.outcome = 'meets') as meets,
    count(*) filter (where l.outcome = 'not_applicable') as not_applicable,
    count(*) filter (where l.outcome in ('misses', 'unclear') and l.decision is null)
        as awaiting_review,
    count(*) filter (where l.outcome in ('misses', 'unclear') and l.decision = 'dismissed')
        as dismissed,
    count(*) filter (where l.outcome = 'misses' and l.decision = 'confirmed'
                     and l.finding_status is distinct from 'disputed') as verified,
    count(*) filter (where l.outcome = 'misses' and l.decision = 'confirmed'
                     and l.finding_status = 'disputed') as disputed,
    (select count(*) from disclosure_findings f2 join finding_status s2 on s2.finding_id = f2.id
     where f2.season = l.season and f2.check_id = l.check_id and s2.status = 'resolved')
        as resolved,
    (select count(*) from disclosure_findings f2 join finding_status s2 on s2.finding_id = f2.id
     where f2.season = l.season and f2.check_id = l.check_id and s2.status = 'withdrawn')
        as withdrawn,
    count(distinct l.meeting_id) filter (where l.meeting_date >= current_date) as upcoming_meetings
from live l
group by l.season, l.check_id, l.tier;

create view published_disclosure_checks with (security_barrier) as
select check_id, tier, phase, subject, basis from disclosure_check_definitions;

grant select on published_disclosure_findings, published_disclosure_finding_events,
    published_disclosure_counts, published_disclosure_checks to web_ro;

-- migrate:down

drop view published_disclosure_checks;
drop view published_disclosure_counts;
drop view published_disclosure_finding_events;
drop view published_disclosure_findings;
