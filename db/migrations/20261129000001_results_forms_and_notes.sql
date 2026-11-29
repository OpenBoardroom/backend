-- migrate:up

-- Results filed as an amendment (BR-34; spec 2026-11-29-results-discovery-gaps):
-- BNY filed its 2026 vote results inside an 8-K/A.
alter table filings drop constraint filings_form_check;
alter table filings add constraint filings_form_check
    check (form in ('DEF 14A', 'DEFA14A', '8-K', '8-K/A'));

-- Internal record of what discovery finds about how companies file their
-- results: the evidence base for the data-quality feature (#35). Never public:
-- no grant to web_ro, and no view reads it. A note states what was found and
-- where, never a judgment.
create table data_quality_notes (
    id bigint generated always as identity primary key,
    kind text not null
        check (kind in ('results_untagged', 'results_in_amendment', 'results_missing')),
    company_id bigint not null references companies on delete restrict,
    filing_id bigint references filings on delete restrict,
    meeting_id bigint references meetings on delete restrict,
    evidence text not null check (evidence <> ''),
    found_at timestamptz not null default now(),
    -- Set when a later run finds the results of a meeting noted as missing.
    resolved_at timestamptz,
    constraint data_quality_notes_subject_check check (
        case kind
            when 'results_missing' then meeting_id is not null and filing_id is null
            else filing_id is not null
        end
    ),
    constraint data_quality_notes_subject_key unique nulls not distinct (kind, filing_id, meeting_id)
);
create index data_quality_notes_company_id_idx on data_quality_notes (company_id);

grant select, insert on data_quality_notes to pipeline_rw;
grant update (resolved_at) on data_quality_notes to pipeline_rw;

-- migrate:down

do $$
begin
    if exists (select 1 from filings where form = '8-K/A') then
        raise exception '8-K/A filings exist; delete them before rolling back';
    end if;
end $$;

drop table data_quality_notes;

alter table filings drop constraint filings_form_check;
alter table filings add constraint filings_form_check
    check (form in ('DEF 14A', 'DEFA14A', '8-K'));
