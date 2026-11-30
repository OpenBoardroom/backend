-- migrate:up

-- Voting procedures and discovery coverage (BR-45; spec
-- 2026-11-30-check-refinements-design.md). A small model read records, per
-- item, how abstentions, broker non-votes and withheld votes are counted (Item
-- 21(b)), each with a verified quote, and the Rule 14a-8 proposal deadline the
-- proxy states (Item 5.07(d)'s 60-day limit). 10-Qs and 10-Ks are collected for
-- meetings with a say-on-pay frequency vote (5.07(d) via General Instruction
-- B.3). Internal: no grant to web_ro.

alter table filings drop constraint filings_form_check;
alter table filings add constraint filings_form_check
    check (form in ('DEF 14A', 'DEFA14A', '8-K', '8-K/A', '10-Q', '10-K'));

alter table extraction_runs drop constraint extraction_runs_kind_check;
alter table extraction_runs add constraint extraction_runs_kind_check
    check (kind in ('regex', 'llm', 'reconcile', 'texts', 'supplement', 'procedures'));

create table item_vote_procedures (
    id bigint generated always as identity primary key,
    ballot_item_id bigint not null unique references ballot_items on delete restrict,
    extraction_run_id bigint references extraction_runs on delete restrict,
    abstentions_effect text,
    abstentions_quote text,
    broker_non_votes_effect text,
    broker_non_votes_quote text,
    withheld_effect text,
    withheld_quote text,
    constraint item_vote_procedures_effects_check check (
        coalesce(abstentions_effect, 'not_stated') in ('counted_against', 'no_effect', 'not_counted',
            'counted_for_quorum_only', 'not_applicable', 'not_stated')
        and coalesce(broker_non_votes_effect, 'not_stated') in ('counted_against', 'no_effect',
            'not_counted', 'counted_for_quorum_only', 'not_applicable', 'not_stated')
        and coalesce(withheld_effect, 'not_stated') in ('counted_against', 'no_effect',
            'not_counted', 'counted_for_quorum_only', 'not_applicable', 'not_stated')
    ),
    -- Every effect but not_stated carries its quote (spec anti-goal).
    constraint item_vote_procedures_quotes_check check (
        (coalesce(abstentions_effect, 'not_stated') = 'not_stated' or coalesce(abstentions_quote, '') <> '')
        and (coalesce(broker_non_votes_effect, 'not_stated') = 'not_stated'
             or coalesce(broker_non_votes_quote, '') <> '')
        and (coalesce(withheld_effect, 'not_stated') = 'not_stated' or coalesce(withheld_quote, '') <> '')
    )
);

alter table meetings add column proposal_deadline date;
alter table meetings add column proposal_deadline_quote text;
alter table meetings add constraint meetings_proposal_deadline_check
    check ((proposal_deadline is null) = (proposal_deadline_quote is null));

-- The contiguous span discovery has searched for each company, so a check can
-- tell our own gap from a company's (a frequency result stays unclear until
-- the span covers its window).
create table discovery_coverage (
    company_id bigint primary key references companies on delete restrict,
    polled_from date not null,
    polled_through date not null,
    constraint discovery_coverage_span_check check (polled_from <= polled_through)
);

grant select, insert, update on item_vote_procedures, discovery_coverage to pipeline_rw;

-- migrate:down

do $$
begin
    if exists (select 1 from filings where form in ('10-Q', '10-K'))
       or exists (select 1 from extraction_runs where kind = 'procedures') then
        raise exception '10-Q/10-K filings or procedures runs exist; delete them before rolling back';
    end if;
end $$;

drop table discovery_coverage;
alter table meetings drop constraint meetings_proposal_deadline_check;
alter table meetings drop column proposal_deadline_quote;
alter table meetings drop column proposal_deadline;
drop table item_vote_procedures;
alter table extraction_runs drop constraint extraction_runs_kind_check;
alter table extraction_runs add constraint extraction_runs_kind_check
    check (kind in ('regex', 'llm', 'reconcile', 'texts', 'supplement'));
alter table filings drop constraint filings_form_check;
alter table filings add constraint filings_form_check
    check (form in ('DEF 14A', 'DEFA14A', '8-K', '8-K/A'));
