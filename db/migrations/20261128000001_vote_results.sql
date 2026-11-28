-- migrate:up

-- Vote results from 8-K Item 5.07 (spec §6.5 and its update of 2026-11-28;
-- Plan 4). Plurality elections report "withheld", which isn't a vote against.
-- The company's stated outcome and the one computed from the counts are kept
-- side by side, with the quote that states the outcome.

alter table vote_results add column votes_withheld bigint check (votes_withheld >= 0);
alter table vote_results add column computed_outcome text;
alter table vote_results add column outcome_quote text;
alter table vote_results add column extraction_run_id bigint
    references extraction_runs on delete restrict;

alter table vote_results add constraint vote_results_outcome_check check (
    outcome in (
        'passed', 'failed', 'elected', 'not_elected', 'one_year', 'two_years', 'three_years',
        'not_presented'
    )
);
alter table vote_results add constraint vote_results_computed_outcome_check check (
    computed_outcome in (
        'passed', 'failed', 'elected', 'not_elected', 'one_year', 'two_years', 'three_years',
        'not_presented'
    )
);

-- The public results show withheld votes and the words stating each outcome.
-- New columns go at the end: an addition, not a breaking change (ADR-0003 §6).
create or replace view published_vote_results with (security_barrier) as
select
    vr.id,
    vr.ballot_item_id,
    vr.nominee_id,
    n.name as nominee_name,
    n.position as nominee_position,
    vr.votes_for,
    vr.votes_against,
    vr.abstentions,
    vr.broker_non_votes,
    vr.votes_one_year,
    vr.votes_two_years,
    vr.votes_three_years,
    vr.outcome,
    f.source_url,
    vr.published_at,
    vr.votes_withheld,
    vr.outcome_quote
from vote_results vr
join ballot_items bi on bi.id = vr.ballot_item_id
join filings f on f.id = vr.source_filing_id
left join nominees n on n.id = vr.nominee_id
where vr.published_at is not null and bi.published_at is not null;

-- migrate:down

-- A view can't drop columns in place; rebuild it as 20261121000003 had it.
drop view published_vote_results;
create view published_vote_results with (security_barrier) as
select
    vr.id,
    vr.ballot_item_id,
    vr.nominee_id,
    n.name as nominee_name,
    n.position as nominee_position,
    vr.votes_for,
    vr.votes_against,
    vr.abstentions,
    vr.broker_non_votes,
    vr.votes_one_year,
    vr.votes_two_years,
    vr.votes_three_years,
    vr.outcome,
    f.source_url,
    vr.published_at
from vote_results vr
join ballot_items bi on bi.id = vr.ballot_item_id
join filings f on f.id = vr.source_filing_id
left join nominees n on n.id = vr.nominee_id
where vr.published_at is not null and bi.published_at is not null;
grant select on published_vote_results to web_ro;


alter table vote_results drop constraint vote_results_computed_outcome_check;
alter table vote_results drop constraint vote_results_outcome_check;
alter table vote_results drop column extraction_run_id;
alter table vote_results drop column outcome_quote;
alter table vote_results drop column computed_outcome;
alter table vote_results drop column votes_withheld;
