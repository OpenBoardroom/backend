-- migrate:up

-- Public findings (BR-35 part C; spec 2026-11-30-vote-disclosure-findings-design.md;
-- ADR-0004). A finding is the check and subject a person first confirmed, with a
-- stable id. Its status history is a log that is only ever added to; the latest
-- event is its status. Unconfirmed results never become findings, so no company
-- is named on an unchecked claim. Internal tables; web_ro reads views only.

create table disclosure_findings (
    id bigint generated always as identity primary key,
    check_id text not null check (check_id ~ '^[a-z_]+$'),
    tier text not null check (tier in ('required', 'practice')),
    season int not null check (season between 2000 and 2100),
    company_id bigint not null references companies on delete restrict,
    meeting_id bigint references meetings on delete restrict,
    ballot_item_id bigint references ballot_items on delete restrict,
    filing_id bigint references filings on delete restrict,
    first_verified_at timestamptz not null default now(),
    constraint disclosure_findings_one_subject check (
        num_nonnulls(meeting_id, ballot_item_id, filing_id) = 1
    ),
    constraint disclosure_findings_subject_key
        unique nulls not distinct (check_id, meeting_id, ballot_item_id, filing_id)
);
create index disclosure_findings_company_season_idx on disclosure_findings (company_id, season);

create table disclosure_finding_events (
    id bigint generated always as identity primary key,
    finding_id bigint not null references disclosure_findings on delete restrict,
    status text not null check (status in ('verified', 'resolved', 'disputed', 'withdrawn')),
    at timestamptz not null default now(),
    -- The result row whose evidence applies (the confirmed row, or the passing one).
    disclosure_check_id bigint references disclosure_checks on delete restrict,
    reason text check (reason is null or reason <> ''),
    actor text not null check (actor <> ''),
    constraint disclosure_finding_events_reason_required check (
        status not in ('withdrawn', 'disputed') or reason is not null
    )
);
create index disclosure_finding_events_finding_idx on disclosure_finding_events (finding_id, id);

create table disclosure_disputes (
    id bigint generated always as identity primary key,
    finding_id bigint not null references disclosure_findings on delete restrict,
    raised_by text not null check (raised_by in ('company', 'public', 'reviewer')),
    summary text not null check (summary <> ''),
    received_at timestamptz not null default now(),
    closed_at timestamptz,
    outcome text check (outcome in ('upheld', 'withdrawn')),
    close_reason text check (close_reason is null or close_reason <> ''),
    constraint disclosure_disputes_closed_check check (
        (closed_at is null) = (outcome is null) and (outcome is null) = (close_reason is null)
    )
);
create index disclosure_disputes_finding_idx on disclosure_disputes (finding_id);

-- Reserved for part B (ADR-0004): no command and no view until part B decides.
create table disclosure_reports (
    id bigint generated always as identity primary key,
    finding_id bigint not null references disclosure_findings on delete restrict,
    channel text not null check (channel <> ''),
    reported_at timestamptz not null
);

-- The checks' definitions, written from the code's registry by each check run,
-- so the published methodology has one source.
create table disclosure_check_definitions (
    check_id text primary key check (check_id ~ '^[a-z_]+$'),
    tier text not null check (tier in ('required', 'practice')),
    phase text not null check (phase in ('proxy', 'results')),
    subject text not null check (subject in ('meeting', 'item', 'filing', 'proxy')),
    basis text not null check (basis <> '')
);

grant select, insert on disclosure_findings, disclosure_finding_events, disclosure_disputes,
    disclosure_reports, disclosure_check_definitions to pipeline_rw;
grant update (closed_at, outcome, close_reason) on disclosure_disputes to pipeline_rw;
grant update on disclosure_check_definitions to pipeline_rw;

-- migrate:down

drop table disclosure_check_definitions;
drop table disclosure_reports;
drop table disclosure_disputes;
drop table disclosure_finding_events;
drop table disclosure_findings;
