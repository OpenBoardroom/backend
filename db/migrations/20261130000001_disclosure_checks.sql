-- migrate:up

-- Vote-disclosure checks (BR-35, part A of #35; spec
-- 2026-11-30-vote-disclosure-checks-design.md). One row per check and subject,
-- passes included, so tallies have a denominator. A changed result gets a new
-- row and the old one is kept (superseded_at); reviews are only ever added.
-- Internal: no grant to web_ro (part C decides what is published).

alter table filings add column edgar_items text;

create table disclosure_checks (
    id bigint generated always as identity primary key,
    check_id text not null check (check_id ~ '^[a-z_]+$'),
    tier text not null check (tier in ('required', 'practice')),
    season int not null check (season between 2000 and 2100),
    company_id bigint not null references companies on delete restrict,
    meeting_id bigint references meetings on delete restrict,
    ballot_item_id bigint references ballot_items on delete restrict,
    filing_id bigint references filings on delete restrict,
    outcome text not null check (outcome in ('meets', 'misses', 'not_applicable', 'unclear')),
    evidence text not null check (evidence <> ''),
    source_url text,
    measured_at timestamptz not null default now(),
    superseded_at timestamptz,
    constraint disclosure_checks_one_subject check (
        num_nonnulls(meeting_id, ballot_item_id, filing_id) = 1
    )
);
create unique index disclosure_checks_live_key
    on disclosure_checks (check_id, meeting_id, ballot_item_id, filing_id) nulls not distinct
    where superseded_at is null;
create index disclosure_checks_company_season_idx on disclosure_checks (company_id, season);

create table disclosure_check_reviews (
    id bigint generated always as identity primary key,
    disclosure_check_id bigint not null references disclosure_checks on delete restrict,
    decision text not null check (decision in ('confirmed', 'dismissed')),
    reviewer text not null check (reviewer <> ''),
    reason text not null check (reason <> ''),
    decided_at timestamptz not null default now()
);
create index disclosure_check_reviews_check_idx on disclosure_check_reviews (disclosure_check_id);

grant select, insert, update on disclosure_checks to pipeline_rw;
grant select, insert on disclosure_check_reviews to pipeline_rw;

-- migrate:down

drop table disclosure_check_reviews;
drop table disclosure_checks;
alter table filings drop column edgar_items;
