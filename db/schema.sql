\restrict dbmate

-- Dumped from database version 17.12 (Debian 17.12-1.pgdg13+1)
-- Dumped by pg_dump version 17.12 (Debian 17.12-1.pgdg13+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: reader_reports_limit(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.reader_reports_limit() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
begin
    if (select count(*) from public.reader_reports
        where ballot_item_id = new.ballot_item_id and status = 'open') >= 20
       or (select count(*) from public.reader_reports where status = 'open') >= 2000 then
        raise exception 'report limit reached';
    end if;
    return new;
end;
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: ballot_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ballot_items (
    id bigint NOT NULL,
    meeting_id bigint NOT NULL,
    number text NOT NULL,
    title text,
    type text,
    category text,
    effect text,
    lead_filer text,
    representative text,
    co_filers text[] DEFAULT '{}'::text[] NOT NULL,
    board_recommendation text,
    recommendation_quote text,
    vote_base text,
    vote_threshold_pct numeric,
    abstentions_count_against boolean,
    vote_standard_text text,
    vote_standard_quote text,
    request text,
    status text DEFAULT 'active'::text NOT NULL,
    source_quote text,
    extraction_run_id bigint NOT NULL,
    published_at timestamp with time zone,
    CONSTRAINT ballot_items_board_recommendation_check CHECK ((board_recommendation = ANY (ARRAY['for'::text, 'against'::text, 'abstain'::text, 'none'::text, 'for_each_nominee'::text, 'one_year'::text, 'two_years'::text, 'three_years'::text]))),
    CONSTRAINT ballot_items_category_check CHECK ((category = ANY (ARRAY['director_election'::text, 'say_on_pay'::text, 'say_on_pay_frequency'::text, 'auditor_ratification'::text, 'equity_plan'::text, 'charter_bylaw_amendment'::text, 'share_capital_authority'::text, 'shareholder_proposal'::text, 'other'::text]))),
    CONSTRAINT ballot_items_effect_check CHECK ((effect = ANY (ARRAY['binding'::text, 'advisory'::text, 'precatory'::text]))),
    CONSTRAINT ballot_items_status_check CHECK ((status = ANY (ARRAY['active'::text, 'withdrawn'::text]))),
    CONSTRAINT ballot_items_type_check CHECK ((type = ANY (ARRAY['management'::text, 'shareholder'::text]))),
    CONSTRAINT ballot_items_vote_base_check CHECK ((vote_base = ANY (ARRAY['votes_cast'::text, 'shares_present_and_voting'::text, 'shares_present'::text, 'shares_outstanding'::text, 'plurality'::text, 'other'::text]))),
    CONSTRAINT ballot_items_vote_threshold_pct_check CHECK (((vote_threshold_pct > (0)::numeric) AND (vote_threshold_pct <= (100)::numeric)))
);


--
-- Name: ballot_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.ballot_items ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.ballot_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: check_results; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.check_results (
    id bigint NOT NULL,
    extraction_run_id bigint NOT NULL,
    check_name text NOT NULL,
    passed boolean NOT NULL,
    detail text
);


--
-- Name: COLUMN check_results.check_name; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.check_results.check_name IS 'Spec §8.1 column `check`, renamed because CHECK is a reserved SQL word.';


--
-- Name: check_results_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.check_results ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.check_results_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: companies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.companies (
    id bigint NOT NULL,
    cik text NOT NULL,
    ticker text NOT NULL,
    name text NOT NULL,
    CONSTRAINT companies_cik_check CHECK ((cik ~ '^[0-9]{10}$'::text))
);


--
-- Name: companies_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.companies ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.companies_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: company_ciks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.company_ciks (
    id bigint NOT NULL,
    company_id bigint NOT NULL,
    cik text NOT NULL,
    valid_from date NOT NULL,
    valid_to date,
    note text,
    CONSTRAINT company_ciks_check CHECK (((valid_to IS NULL) OR (valid_to >= valid_from))),
    CONSTRAINT company_ciks_cik_check CHECK ((cik ~ '^[0-9]{10}$'::text))
);


--
-- Name: COLUMN company_ciks.valid_from; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.company_ciks.valid_from IS 'First day the company filed under this CIK. 1900-01-01 means the start is not recorded: in use since before coverage began.';


--
-- Name: COLUMN company_ciks.valid_to; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.company_ciks.valid_to IS 'Last day the company filed under this CIK; null while it is the current one.';


--
-- Name: company_ciks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.company_ciks ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.company_ciks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: corrections; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.corrections (
    id bigint NOT NULL,
    ballot_item_id bigint NOT NULL,
    field text NOT NULL,
    before jsonb,
    after jsonb,
    reason text NOT NULL,
    review_id bigint,
    corrected_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: corrections_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.corrections ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.corrections_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: data_quality_notes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.data_quality_notes (
    id bigint NOT NULL,
    kind text NOT NULL,
    company_id bigint NOT NULL,
    filing_id bigint,
    meeting_id bigint,
    evidence text NOT NULL,
    found_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone,
    CONSTRAINT data_quality_notes_evidence_check CHECK ((evidence <> ''::text)),
    CONSTRAINT data_quality_notes_kind_check CHECK ((kind = ANY (ARRAY['results_untagged'::text, 'results_in_amendment'::text, 'results_missing'::text]))),
    CONSTRAINT data_quality_notes_subject_check CHECK (
CASE kind
    WHEN 'results_missing'::text THEN ((meeting_id IS NOT NULL) AND (filing_id IS NULL))
    ELSE (filing_id IS NOT NULL)
END)
);


--
-- Name: data_quality_notes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.data_quality_notes ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.data_quality_notes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: disclosure_check_definitions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.disclosure_check_definitions (
    check_id text NOT NULL,
    tier text NOT NULL,
    phase text NOT NULL,
    subject text NOT NULL,
    basis text NOT NULL,
    CONSTRAINT disclosure_check_definitions_basis_check CHECK ((basis <> ''::text)),
    CONSTRAINT disclosure_check_definitions_check_id_check CHECK ((check_id ~ '^[a-z_]+$'::text)),
    CONSTRAINT disclosure_check_definitions_phase_check CHECK ((phase = ANY (ARRAY['proxy'::text, 'results'::text]))),
    CONSTRAINT disclosure_check_definitions_subject_check CHECK ((subject = ANY (ARRAY['meeting'::text, 'item'::text, 'filing'::text, 'proxy'::text]))),
    CONSTRAINT disclosure_check_definitions_tier_check CHECK ((tier = ANY (ARRAY['required'::text, 'practice'::text])))
);


--
-- Name: disclosure_check_reviews; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.disclosure_check_reviews (
    id bigint NOT NULL,
    disclosure_check_id bigint NOT NULL,
    decision text NOT NULL,
    reviewer text NOT NULL,
    reason text NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT disclosure_check_reviews_decision_check CHECK ((decision = ANY (ARRAY['confirmed'::text, 'dismissed'::text]))),
    CONSTRAINT disclosure_check_reviews_reason_check CHECK ((reason <> ''::text)),
    CONSTRAINT disclosure_check_reviews_reviewer_check CHECK ((reviewer <> ''::text))
);


--
-- Name: disclosure_check_reviews_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.disclosure_check_reviews ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.disclosure_check_reviews_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: disclosure_checks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.disclosure_checks (
    id bigint NOT NULL,
    check_id text NOT NULL,
    tier text NOT NULL,
    season integer NOT NULL,
    company_id bigint NOT NULL,
    meeting_id bigint,
    ballot_item_id bigint,
    filing_id bigint,
    outcome text NOT NULL,
    evidence text NOT NULL,
    source_url text,
    measured_at timestamp with time zone DEFAULT now() NOT NULL,
    superseded_at timestamp with time zone,
    CONSTRAINT disclosure_checks_check_id_check CHECK ((check_id ~ '^[a-z_]+$'::text)),
    CONSTRAINT disclosure_checks_evidence_check CHECK ((evidence <> ''::text)),
    CONSTRAINT disclosure_checks_one_subject CHECK ((num_nonnulls(meeting_id, ballot_item_id, filing_id) = 1)),
    CONSTRAINT disclosure_checks_outcome_check CHECK ((outcome = ANY (ARRAY['meets'::text, 'misses'::text, 'not_applicable'::text, 'unclear'::text]))),
    CONSTRAINT disclosure_checks_season_check CHECK (((season >= 2000) AND (season <= 2100))),
    CONSTRAINT disclosure_checks_tier_check CHECK ((tier = ANY (ARRAY['required'::text, 'practice'::text])))
);


--
-- Name: disclosure_checks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.disclosure_checks ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.disclosure_checks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: disclosure_disputes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.disclosure_disputes (
    id bigint NOT NULL,
    finding_id bigint NOT NULL,
    raised_by text NOT NULL,
    summary text NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    closed_at timestamp with time zone,
    outcome text,
    close_reason text,
    CONSTRAINT disclosure_disputes_close_reason_check CHECK (((close_reason IS NULL) OR (close_reason <> ''::text))),
    CONSTRAINT disclosure_disputes_closed_check CHECK ((((closed_at IS NULL) = (outcome IS NULL)) AND ((outcome IS NULL) = (close_reason IS NULL)))),
    CONSTRAINT disclosure_disputes_outcome_check CHECK ((outcome = ANY (ARRAY['upheld'::text, 'withdrawn'::text]))),
    CONSTRAINT disclosure_disputes_raised_by_check CHECK ((raised_by = ANY (ARRAY['company'::text, 'public'::text, 'reviewer'::text]))),
    CONSTRAINT disclosure_disputes_summary_check CHECK ((summary <> ''::text))
);


--
-- Name: disclosure_disputes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.disclosure_disputes ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.disclosure_disputes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: disclosure_finding_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.disclosure_finding_events (
    id bigint NOT NULL,
    finding_id bigint NOT NULL,
    status text NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    disclosure_check_id bigint,
    reason text,
    actor text NOT NULL,
    CONSTRAINT disclosure_finding_events_actor_check CHECK ((actor <> ''::text)),
    CONSTRAINT disclosure_finding_events_reason_check CHECK (((reason IS NULL) OR (reason <> ''::text))),
    CONSTRAINT disclosure_finding_events_reason_required CHECK (((status <> ALL (ARRAY['withdrawn'::text, 'disputed'::text])) OR (reason IS NOT NULL))),
    CONSTRAINT disclosure_finding_events_status_check CHECK ((status = ANY (ARRAY['verified'::text, 'resolved'::text, 'disputed'::text, 'withdrawn'::text])))
);


--
-- Name: disclosure_finding_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.disclosure_finding_events ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.disclosure_finding_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: disclosure_findings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.disclosure_findings (
    id bigint NOT NULL,
    check_id text NOT NULL,
    tier text NOT NULL,
    season integer NOT NULL,
    company_id bigint NOT NULL,
    meeting_id bigint,
    ballot_item_id bigint,
    filing_id bigint,
    first_verified_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT disclosure_findings_check_id_check CHECK ((check_id ~ '^[a-z_]+$'::text)),
    CONSTRAINT disclosure_findings_one_subject CHECK ((num_nonnulls(meeting_id, ballot_item_id, filing_id) = 1)),
    CONSTRAINT disclosure_findings_season_check CHECK (((season >= 2000) AND (season <= 2100))),
    CONSTRAINT disclosure_findings_tier_check CHECK ((tier = ANY (ARRAY['required'::text, 'practice'::text])))
);


--
-- Name: disclosure_findings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.disclosure_findings ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.disclosure_findings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: disclosure_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.disclosure_reports (
    id bigint NOT NULL,
    finding_id bigint NOT NULL,
    channel text NOT NULL,
    reported_at timestamp with time zone NOT NULL,
    CONSTRAINT disclosure_reports_channel_check CHECK ((channel <> ''::text))
);


--
-- Name: disclosure_reports_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.disclosure_reports ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.disclosure_reports_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: discovery_coverage; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.discovery_coverage (
    company_id bigint NOT NULL,
    polled_from date NOT NULL,
    polled_through date NOT NULL,
    CONSTRAINT discovery_coverage_span_check CHECK ((polled_from <= polled_through))
);


--
-- Name: extraction_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.extraction_runs (
    id bigint NOT NULL,
    filing_id bigint NOT NULL,
    kind text NOT NULL,
    model text,
    effort text,
    prompt_version text,
    schema_version text,
    input_tokens bigint,
    output_tokens bigint,
    output jsonb,
    status text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    batch_id text,
    detail text,
    CONSTRAINT extraction_runs_input_tokens_check CHECK ((input_tokens >= 0)),
    CONSTRAINT extraction_runs_kind_check CHECK ((kind = ANY (ARRAY['regex'::text, 'llm'::text, 'reconcile'::text, 'texts'::text, 'supplement'::text, 'procedures'::text]))),
    CONSTRAINT extraction_runs_output_tokens_check CHECK ((output_tokens >= 0)),
    CONSTRAINT extraction_runs_status_check CHECK ((status = ANY (ARRAY['submitted'::text, 'succeeded'::text, 'refused'::text, 'failed'::text])))
);


--
-- Name: extraction_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.extraction_runs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.extraction_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: filings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.filings (
    id bigint NOT NULL,
    accession text NOT NULL,
    company_id bigint NOT NULL,
    form text NOT NULL,
    filed_at timestamp with time zone NOT NULL,
    source_url text NOT NULL,
    primary_document text,
    raw_sha256 text,
    text_sha256 text,
    stage text DEFAULT 'discovered'::text NOT NULL,
    stage_updated_at timestamp with time zone DEFAULT now() NOT NULL,
    cik text NOT NULL,
    edgar_items text,
    CONSTRAINT filings_accession_check CHECK ((accession ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'::text)),
    CONSTRAINT filings_cik_check CHECK ((cik ~ '^[0-9]{10}$'::text)),
    CONSTRAINT filings_form_check CHECK ((form = ANY (ARRAY['DEF 14A'::text, 'DEFA14A'::text, '8-K'::text, '8-K/A'::text, '10-Q'::text, '10-K'::text]))),
    CONSTRAINT filings_raw_sha256_check CHECK ((raw_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT filings_stage_check CHECK ((stage = ANY (ARRAY['discovered'::text, 'fetched'::text, 'extracted'::text, 'checked'::text, 'in_review'::text, 'published'::text, 'reconciled'::text, 'out_of_scope'::text]))),
    CONSTRAINT filings_text_sha256_check CHECK ((text_sha256 ~ '^[0-9a-f]{64}$'::text))
);


--
-- Name: COLUMN filings.cik; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.filings.cik IS 'The CIK the filing was filed under, which may differ from companies.cik (the company''s current CIK).';


--
-- Name: filings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.filings ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.filings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: index_memberships; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.index_memberships (
    id bigint NOT NULL,
    company_id bigint NOT NULL,
    index_name text NOT NULL,
    start_date date NOT NULL,
    end_date date,
    dates_approximate boolean DEFAULT false NOT NULL,
    CONSTRAINT index_memberships_check CHECK (((end_date IS NULL) OR (end_date >= start_date))),
    CONSTRAINT index_memberships_index_name_check CHECK ((index_name = ANY (ARRAY['sp100'::text, 'sp500'::text])))
);


--
-- Name: COLUMN index_memberships.index_name; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.index_memberships.index_name IS 'Spec §8.1 column `index`, renamed because INDEX is an SQL keyword.';


--
-- Name: index_memberships_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.index_memberships ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.index_memberships_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: item_texts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.item_texts (
    id bigint NOT NULL,
    ballot_item_id bigint NOT NULL,
    kind text NOT NULL,
    version integer NOT NULL,
    body text,
    origin text NOT NULL,
    extraction_run_id bigint,
    review_status text DEFAULT 'pending'::text NOT NULL,
    CONSTRAINT item_texts_kind_check CHECK ((kind = ANY (ARRAY['summary'::text, 'proponent_argument'::text, 'board_argument'::text]))),
    CONSTRAINT item_texts_origin_check CHECK ((origin = ANY (ARRAY['model'::text, 'reviewer'::text]))),
    CONSTRAINT item_texts_review_status_check CHECK ((review_status = ANY (ARRAY['pending'::text, 'approved'::text, 'rejected'::text, 'needs_manual'::text]))),
    CONSTRAINT item_texts_version_check CHECK ((version > 0))
);


--
-- Name: item_texts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.item_texts ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.item_texts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: item_vote_procedures; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.item_vote_procedures (
    id bigint NOT NULL,
    ballot_item_id bigint NOT NULL,
    extraction_run_id bigint,
    abstentions_effect text,
    abstentions_quote text,
    broker_non_votes_effect text,
    broker_non_votes_quote text,
    withheld_effect text,
    withheld_quote text,
    CONSTRAINT item_vote_procedures_effects_check CHECK (((COALESCE(abstentions_effect, 'not_stated'::text) = ANY (ARRAY['counted_against'::text, 'no_effect'::text, 'not_counted'::text, 'counted_for_quorum_only'::text, 'not_applicable'::text, 'not_stated'::text])) AND (COALESCE(broker_non_votes_effect, 'not_stated'::text) = ANY (ARRAY['counted_against'::text, 'no_effect'::text, 'not_counted'::text, 'counted_for_quorum_only'::text, 'not_applicable'::text, 'not_stated'::text])) AND (COALESCE(withheld_effect, 'not_stated'::text) = ANY (ARRAY['counted_against'::text, 'no_effect'::text, 'not_counted'::text, 'counted_for_quorum_only'::text, 'not_applicable'::text, 'not_stated'::text])))),
    CONSTRAINT item_vote_procedures_quotes_check CHECK ((((COALESCE(abstentions_effect, 'not_stated'::text) = 'not_stated'::text) OR (COALESCE(abstentions_quote, ''::text) <> ''::text)) AND ((COALESCE(broker_non_votes_effect, 'not_stated'::text) = 'not_stated'::text) OR (COALESCE(broker_non_votes_quote, ''::text) <> ''::text)) AND ((COALESCE(withheld_effect, 'not_stated'::text) = 'not_stated'::text) OR (COALESCE(withheld_quote, ''::text) <> ''::text))))
);


--
-- Name: item_vote_procedures_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.item_vote_procedures ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.item_vote_procedures_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: meetings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.meetings (
    id bigint NOT NULL,
    company_id bigint NOT NULL,
    proxy_filing_id bigint NOT NULL,
    kind text,
    meeting_date date,
    meeting_time text,
    format text,
    record_date date,
    shares_outstanding bigint,
    date_quote text,
    proposal_deadline date,
    proposal_deadline_quote text,
    frequency_searched_through date,
    CONSTRAINT meetings_format_check CHECK ((format = ANY (ARRAY['virtual'::text, 'in_person'::text, 'hybrid'::text]))),
    CONSTRAINT meetings_kind_check CHECK ((kind = ANY (ARRAY['annual'::text, 'special'::text]))),
    CONSTRAINT meetings_proposal_deadline_check CHECK (((proposal_deadline IS NULL) = (proposal_deadline_quote IS NULL))),
    CONSTRAINT meetings_shares_outstanding_check CHECK ((shares_outstanding >= 0))
);


--
-- Name: meetings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.meetings ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.meetings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: nominees; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.nominees (
    id bigint NOT NULL,
    ballot_item_id bigint NOT NULL,
    name text NOT NULL,
    "position" integer NOT NULL,
    CONSTRAINT nominees_position_check CHECK (("position" > 0))
);


--
-- Name: nominees_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.nominees ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.nominees_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: pending_changes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.pending_changes (
    id bigint NOT NULL,
    ballot_item_id bigint,
    field text NOT NULL,
    proposed jsonb,
    source_quote text,
    extraction_run_id bigint NOT NULL,
    reason text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    meeting_id bigint NOT NULL,
    decided_at timestamp with time zone,
    review_id bigint,
    CONSTRAINT pending_changes_reason_check CHECK ((reason = ANY (ARRAY['rerun'::text, 'supplement'::text, 'reconciliation'::text]))),
    CONSTRAINT pending_changes_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'applied'::text, 'rejected'::text]))),
    CONSTRAINT pending_changes_target_check CHECK (((ballot_item_id IS NOT NULL) <> (field = 'item'::text)))
);


--
-- Name: pending_changes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.pending_changes ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.pending_changes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: public_corrections; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.public_corrections WITH (security_barrier='true') AS
 SELECT co.id,
    co.ballot_item_id,
    bi.number,
    bi.title,
    c.ticker,
    m.meeting_date,
    co.field,
    co.before,
    co.after,
    co.reason,
    co.corrected_at
   FROM (((public.corrections co
     JOIN public.ballot_items bi ON ((bi.id = co.ballot_item_id)))
     JOIN public.meetings m ON ((m.id = bi.meeting_id)))
     JOIN public.companies c ON ((c.id = m.company_id)))
  WHERE (bi.published_at IS NOT NULL);


--
-- Name: published_ballot_items; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.published_ballot_items WITH (security_barrier='true') AS
 SELECT bi.id,
    bi.meeting_id,
    c.cik,
    f.cik AS filer_cik,
    c.ticker,
    c.name AS company_name,
    m.meeting_date,
    m.date_quote,
    f.source_url,
    bi.number,
    bi.title,
    bi.type,
    bi.category,
    bi.effect,
    bi.lead_filer,
    bi.representative,
    bi.co_filers,
    ARRAY( SELECT n.name
           FROM public.nominees n
          WHERE (n.ballot_item_id = bi.id)
          ORDER BY n."position") AS nominees,
    bi.board_recommendation,
    bi.recommendation_quote,
    bi.vote_base,
    bi.vote_threshold_pct,
    bi.abstentions_count_against,
    bi.vote_standard_text,
    bi.vote_standard_quote,
    bi.request,
    bi.status,
    bi.source_quote,
    bi.published_at,
    (EXISTS ( SELECT 1
           FROM public.pending_changes pc
          WHERE ((pc.ballot_item_id = bi.id) AND (pc.status = 'pending'::text)))) AS has_pending_change
   FROM (((public.ballot_items bi
     JOIN public.meetings m ON ((m.id = bi.meeting_id)))
     JOIN public.companies c ON ((c.id = m.company_id)))
     JOIN public.filings f ON ((f.id = m.proxy_filing_id)))
  WHERE (bi.published_at IS NOT NULL);


--
-- Name: published_disclosure_checks; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.published_disclosure_checks WITH (security_barrier='true') AS
 SELECT check_id,
    tier,
    phase,
    subject,
    basis
   FROM public.disclosure_check_definitions;


--
-- Name: published_disclosure_counts; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.published_disclosure_counts WITH (security_barrier='true') AS
 WITH finding_status AS (
         SELECT DISTINCT ON (disclosure_finding_events.finding_id) disclosure_finding_events.finding_id,
            disclosure_finding_events.status
           FROM public.disclosure_finding_events
          ORDER BY disclosure_finding_events.finding_id, disclosure_finding_events.id DESC
        ), live AS (
         SELECT dc.season,
            dc.check_id,
            dc.tier,
            dc.company_id,
            dc.outcome,
            ( SELECT r.decision
                   FROM public.disclosure_check_reviews r
                  WHERE (r.disclosure_check_id = dc.id)
                  ORDER BY r.id DESC
                 LIMIT 1) AS decision,
            fs.status AS finding_status,
            COALESCE(dm.meeting_date, im.meeting_date, pm.meeting_date) AS meeting_date,
            COALESCE(dc.meeting_id, bi.meeting_id, pm.id) AS meeting_id
           FROM ((((((public.disclosure_checks dc
             LEFT JOIN public.disclosure_findings f ON (((f.check_id = dc.check_id) AND (NOT (f.meeting_id IS DISTINCT FROM dc.meeting_id)) AND (NOT (f.ballot_item_id IS DISTINCT FROM dc.ballot_item_id)) AND (NOT (f.filing_id IS DISTINCT FROM dc.filing_id)))))
             LEFT JOIN finding_status fs ON ((fs.finding_id = f.id)))
             LEFT JOIN public.meetings dm ON ((dm.id = dc.meeting_id)))
             LEFT JOIN public.ballot_items bi ON ((bi.id = dc.ballot_item_id)))
             LEFT JOIN public.meetings im ON ((im.id = bi.meeting_id)))
             LEFT JOIN public.meetings pm ON ((pm.proxy_filing_id = dc.filing_id)))
          WHERE (dc.superseded_at IS NULL)
        )
 SELECT season,
    check_id,
    tier,
    count(*) AS subjects,
    count(DISTINCT company_id) AS companies,
    count(*) FILTER (WHERE (outcome = 'meets'::text)) AS meets,
    count(*) FILTER (WHERE (outcome = 'not_applicable'::text)) AS not_applicable,
    count(*) FILTER (WHERE ((outcome = ANY (ARRAY['misses'::text, 'unclear'::text])) AND (decision IS NULL))) AS awaiting_review,
    count(*) FILTER (WHERE ((outcome = ANY (ARRAY['misses'::text, 'unclear'::text])) AND (decision = 'dismissed'::text))) AS dismissed,
    count(*) FILTER (WHERE ((outcome = 'misses'::text) AND (decision = 'confirmed'::text) AND (finding_status IS DISTINCT FROM 'disputed'::text))) AS verified,
    count(*) FILTER (WHERE ((outcome = 'misses'::text) AND (decision = 'confirmed'::text) AND (finding_status = 'disputed'::text))) AS disputed,
    ( SELECT count(*) AS count
           FROM (public.disclosure_findings f2
             JOIN finding_status s2 ON ((s2.finding_id = f2.id)))
          WHERE ((f2.season = l.season) AND (f2.check_id = l.check_id) AND (s2.status = 'resolved'::text))) AS resolved,
    ( SELECT count(*) AS count
           FROM (public.disclosure_findings f2
             JOIN finding_status s2 ON ((s2.finding_id = f2.id)))
          WHERE ((f2.season = l.season) AND (f2.check_id = l.check_id) AND (s2.status = 'withdrawn'::text))) AS withdrawn,
    count(DISTINCT meeting_id) FILTER (WHERE (meeting_date >= CURRENT_DATE)) AS upcoming_meetings
   FROM live l
  GROUP BY season, check_id, tier;


--
-- Name: published_disclosure_finding_events; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.published_disclosure_finding_events WITH (security_barrier='true') AS
 SELECT finding_id,
    status,
    at,
    reason
   FROM public.disclosure_finding_events e;


--
-- Name: published_disclosure_findings; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.published_disclosure_findings WITH (security_barrier='true') AS
 WITH latest AS (
         SELECT DISTINCT ON (disclosure_finding_events.finding_id) disclosure_finding_events.finding_id,
            disclosure_finding_events.status,
            disclosure_finding_events.at,
            disclosure_finding_events.reason,
            disclosure_finding_events.disclosure_check_id
           FROM public.disclosure_finding_events
          ORDER BY disclosure_finding_events.finding_id, disclosure_finding_events.id DESC
        ), confirmed AS (
         SELECT DISTINCT ON (disclosure_finding_events.finding_id) disclosure_finding_events.finding_id,
            disclosure_finding_events.disclosure_check_id
           FROM public.disclosure_finding_events
          WHERE (disclosure_finding_events.status = 'verified'::text)
          ORDER BY disclosure_finding_events.finding_id, disclosure_finding_events.id DESC
        )
 SELECT f.id AS finding_id,
    f.season,
    c.ticker,
    c.name AS company_name,
    f.check_id,
    f.tier,
        CASE
            WHEN (f.ballot_item_id IS NOT NULL) THEN ('item '::text || bi.number)
            WHEN (f.meeting_id IS NOT NULL) THEN ('meeting '::text || (m.meeting_date)::text)
            ELSE fl.accession
        END AS subject_label,
    COALESCE(m.meeting_date, im.meeting_date, pm.meeting_date) AS meeting_date,
    COALESCE(fl.accession, mp.accession, ip.accession) AS accession,
    l.status,
    l.at AS status_at,
    l.reason AS status_reason,
    f.first_verified_at,
    ce.evidence,
    ce.source_url,
        CASE
            WHEN (l.status = 'resolved'::text) THEN le.evidence
            ELSE NULL::text
        END AS resolution_evidence
   FROM ((((((((((((public.disclosure_findings f
     JOIN public.companies c ON ((c.id = f.company_id)))
     JOIN latest l ON ((l.finding_id = f.id)))
     LEFT JOIN confirmed cf ON ((cf.finding_id = f.id)))
     LEFT JOIN public.disclosure_checks ce ON ((ce.id = cf.disclosure_check_id)))
     LEFT JOIN public.disclosure_checks le ON ((le.id = l.disclosure_check_id)))
     LEFT JOIN public.ballot_items bi ON ((bi.id = f.ballot_item_id)))
     LEFT JOIN public.meetings im ON ((im.id = bi.meeting_id)))
     LEFT JOIN public.filings ip ON ((ip.id = im.proxy_filing_id)))
     LEFT JOIN public.meetings m ON ((m.id = f.meeting_id)))
     LEFT JOIN public.filings mp ON ((mp.id = m.proxy_filing_id)))
     LEFT JOIN public.filings fl ON ((fl.id = f.filing_id)))
     LEFT JOIN public.meetings pm ON ((pm.proxy_filing_id = f.filing_id)));


--
-- Name: published_item_texts; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.published_item_texts WITH (security_barrier='true') AS
 SELECT DISTINCT ON (c.ballot_item_id, c.kind) c.ballot_item_id,
    c.kind,
    c.version,
    c.body,
    c.origin,
    c.review_status
   FROM (( SELECT t.id,
            t.ballot_item_id,
            t.kind,
            t.version,
            t.body,
            t.origin,
            t.extraction_run_id,
            t.review_status,
            true AS is_approved
           FROM public.item_texts t
          WHERE (t.review_status = 'approved'::text)
        UNION ALL
         SELECT t.id,
            t.ballot_item_id,
            t.kind,
            t.version,
            t.body,
            t.origin,
            t.extraction_run_id,
            t.review_status,
            false AS is_approved
           FROM public.item_texts t
          WHERE ((t.review_status = 'pending'::text) AND (t.version = ( SELECT max(l.version) AS max
                   FROM public.item_texts l
                  WHERE ((l.ballot_item_id = t.ballot_item_id) AND (l.kind = t.kind)))))) c
     JOIN public.ballot_items bi ON ((bi.id = c.ballot_item_id)))
  WHERE (bi.published_at IS NOT NULL)
  ORDER BY c.ballot_item_id, c.kind, c.is_approved DESC, c.version DESC;


--
-- Name: vote_results; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.vote_results (
    id bigint NOT NULL,
    ballot_item_id bigint NOT NULL,
    nominee_id bigint,
    votes_for bigint,
    votes_against bigint,
    abstentions bigint,
    broker_non_votes bigint,
    votes_one_year bigint,
    votes_two_years bigint,
    votes_three_years bigint,
    outcome text,
    source_filing_id bigint NOT NULL,
    published_at timestamp with time zone,
    votes_withheld bigint,
    computed_outcome text,
    outcome_quote text,
    extraction_run_id bigint,
    CONSTRAINT vote_results_abstentions_check CHECK ((abstentions >= 0)),
    CONSTRAINT vote_results_broker_non_votes_check CHECK ((broker_non_votes >= 0)),
    CONSTRAINT vote_results_computed_outcome_check CHECK ((computed_outcome = ANY (ARRAY['passed'::text, 'failed'::text, 'elected'::text, 'not_elected'::text, 'one_year'::text, 'two_years'::text, 'three_years'::text, 'not_presented'::text]))),
    CONSTRAINT vote_results_outcome_check CHECK ((outcome = ANY (ARRAY['passed'::text, 'failed'::text, 'elected'::text, 'not_elected'::text, 'one_year'::text, 'two_years'::text, 'three_years'::text, 'not_presented'::text]))),
    CONSTRAINT vote_results_votes_against_check CHECK ((votes_against >= 0)),
    CONSTRAINT vote_results_votes_for_check CHECK ((votes_for >= 0)),
    CONSTRAINT vote_results_votes_one_year_check CHECK ((votes_one_year >= 0)),
    CONSTRAINT vote_results_votes_three_years_check CHECK ((votes_three_years >= 0)),
    CONSTRAINT vote_results_votes_two_years_check CHECK ((votes_two_years >= 0)),
    CONSTRAINT vote_results_votes_withheld_check CHECK ((votes_withheld >= 0))
);


--
-- Name: published_meetings; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.published_meetings WITH (security_barrier='true') AS
 SELECT m.id,
    m.company_id,
    c.cik,
    c.ticker,
    c.name AS company_name,
    m.kind,
    m.meeting_date,
    m.meeting_time,
    m.format,
    m.record_date,
    m.shares_outstanding,
    m.date_quote,
    f.source_url,
    f.filed_at AS proxy_filed_at,
    r.filed_at AS results_filed_at,
        CASE
            WHEN (r.filed_at IS NULL) THEN NULL::boolean
            ELSE ((r.form = '8-K/A'::text) AND (r.filings > 1))
        END AS results_amended,
    r.source_url AS results_source_url
   FROM (((public.meetings m
     JOIN public.companies c ON ((c.id = m.company_id)))
     JOIN public.filings f ON ((f.id = m.proxy_filing_id)))
     LEFT JOIN LATERAL ( SELECT (array_agg(rf.filed_at ORDER BY rf.filed_at DESC, rf.id DESC))[1] AS filed_at,
            (array_agg(rf.form ORDER BY rf.filed_at DESC, rf.id DESC))[1] AS form,
            (array_agg(rf.source_url ORDER BY rf.filed_at DESC, rf.id DESC))[1] AS source_url,
            count(*) AS filings
           FROM ( SELECT DISTINCT rf_1.id,
                    rf_1.filed_at,
                    rf_1.form,
                    rf_1.source_url
                   FROM ((public.vote_results vr
                     JOIN public.ballot_items bi ON ((bi.id = vr.ballot_item_id)))
                     JOIN public.filings rf_1 ON ((rf_1.id = vr.source_filing_id)))
                  WHERE ((bi.meeting_id = m.id) AND (vr.published_at IS NOT NULL) AND (bi.published_at IS NOT NULL))) rf) r ON (true))
  WHERE ((m.meeting_date IS NOT NULL) AND (m.kind IS NOT NULL) AND (EXISTS ( SELECT 1
           FROM public.ballot_items bi
          WHERE ((bi.meeting_id = m.id) AND (bi.published_at IS NOT NULL)))));


--
-- Name: published_vote_results; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.published_vote_results WITH (security_barrier='true') AS
 SELECT vr.id,
    vr.ballot_item_id,
    vr.nominee_id,
    n.name AS nominee_name,
    n."position" AS nominee_position,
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
   FROM (((public.vote_results vr
     JOIN public.ballot_items bi ON ((bi.id = vr.ballot_item_id)))
     JOIN public.filings f ON ((f.id = vr.source_filing_id)))
     LEFT JOIN public.nominees n ON ((n.id = vr.nominee_id)))
  WHERE ((vr.published_at IS NOT NULL) AND (bi.published_at IS NOT NULL));


--
-- Name: reader_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.reader_reports (
    id bigint NOT NULL,
    ballot_item_id bigint NOT NULL,
    part text NOT NULL,
    body text NOT NULL,
    source_url text,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    resolved_by text,
    resolved_at timestamp with time zone,
    note text,
    CONSTRAINT reader_reports_body_check CHECK (((char_length(body) >= 10) AND (char_length(body) <= 2000))),
    CONSTRAINT reader_reports_check CHECK (((status = 'open'::text) = (resolved_at IS NULL))),
    CONSTRAINT reader_reports_part_check CHECK ((part = ANY (ARRAY['summary'::text, 'proponent_argument'::text, 'board_argument'::text, 'facts'::text]))),
    CONSTRAINT reader_reports_source_url_check CHECK (((char_length(source_url) <= 500) AND (source_url ~~ 'https://%'::text))),
    CONSTRAINT reader_reports_status_check CHECK ((status = ANY (ARRAY['open'::text, 'fixed'::text, 'no_change'::text, 'spam'::text])))
);


--
-- Name: reader_reports_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.reader_reports ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.reader_reports_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: reviews; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.reviews (
    id bigint NOT NULL,
    filing_id bigint NOT NULL,
    item_text_id bigint,
    decision text NOT NULL,
    reason text,
    reviewer text NOT NULL,
    before jsonb,
    after jsonb,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    ballot_item_id bigint,
    CONSTRAINT reviews_decision_check CHECK ((decision = ANY (ARRAY['approve'::text, 'edit'::text, 'reject'::text, 'fix'::text, 'clear'::text, 'requeue'::text, 'apply_change'::text, 'reject_change'::text, 'set_aside'::text])))
);


--
-- Name: reviews_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.reviews ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.reviews_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: schema_migrations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.schema_migrations (
    version character varying NOT NULL
);


--
-- Name: vote_results_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.vote_results ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.vote_results_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ballot_items ballot_items_meeting_id_number_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ballot_items
    ADD CONSTRAINT ballot_items_meeting_id_number_key UNIQUE (meeting_id, number);


--
-- Name: ballot_items ballot_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ballot_items
    ADD CONSTRAINT ballot_items_pkey PRIMARY KEY (id);


--
-- Name: check_results check_results_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.check_results
    ADD CONSTRAINT check_results_pkey PRIMARY KEY (id);


--
-- Name: companies companies_cik_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.companies
    ADD CONSTRAINT companies_cik_key UNIQUE (cik);


--
-- Name: companies companies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.companies
    ADD CONSTRAINT companies_pkey PRIMARY KEY (id);


--
-- Name: company_ciks company_ciks_cik_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.company_ciks
    ADD CONSTRAINT company_ciks_cik_key UNIQUE (cik);


--
-- Name: company_ciks company_ciks_company_id_cik_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.company_ciks
    ADD CONSTRAINT company_ciks_company_id_cik_key UNIQUE (company_id, cik);


--
-- Name: company_ciks company_ciks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.company_ciks
    ADD CONSTRAINT company_ciks_pkey PRIMARY KEY (id);


--
-- Name: corrections corrections_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.corrections
    ADD CONSTRAINT corrections_pkey PRIMARY KEY (id);


--
-- Name: data_quality_notes data_quality_notes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.data_quality_notes
    ADD CONSTRAINT data_quality_notes_pkey PRIMARY KEY (id);


--
-- Name: data_quality_notes data_quality_notes_subject_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.data_quality_notes
    ADD CONSTRAINT data_quality_notes_subject_key UNIQUE NULLS NOT DISTINCT (kind, filing_id, meeting_id);


--
-- Name: disclosure_check_definitions disclosure_check_definitions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_check_definitions
    ADD CONSTRAINT disclosure_check_definitions_pkey PRIMARY KEY (check_id);


--
-- Name: disclosure_check_reviews disclosure_check_reviews_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_check_reviews
    ADD CONSTRAINT disclosure_check_reviews_pkey PRIMARY KEY (id);


--
-- Name: disclosure_checks disclosure_checks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_checks
    ADD CONSTRAINT disclosure_checks_pkey PRIMARY KEY (id);


--
-- Name: disclosure_disputes disclosure_disputes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_disputes
    ADD CONSTRAINT disclosure_disputes_pkey PRIMARY KEY (id);


--
-- Name: disclosure_finding_events disclosure_finding_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_finding_events
    ADD CONSTRAINT disclosure_finding_events_pkey PRIMARY KEY (id);


--
-- Name: disclosure_findings disclosure_findings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_findings
    ADD CONSTRAINT disclosure_findings_pkey PRIMARY KEY (id);


--
-- Name: disclosure_findings disclosure_findings_subject_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_findings
    ADD CONSTRAINT disclosure_findings_subject_key UNIQUE NULLS NOT DISTINCT (check_id, meeting_id, ballot_item_id, filing_id);


--
-- Name: disclosure_reports disclosure_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_reports
    ADD CONSTRAINT disclosure_reports_pkey PRIMARY KEY (id);


--
-- Name: discovery_coverage discovery_coverage_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.discovery_coverage
    ADD CONSTRAINT discovery_coverage_pkey PRIMARY KEY (company_id);


--
-- Name: extraction_runs extraction_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_runs
    ADD CONSTRAINT extraction_runs_pkey PRIMARY KEY (id);


--
-- Name: filings filings_accession_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.filings
    ADD CONSTRAINT filings_accession_key UNIQUE (accession);


--
-- Name: filings filings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.filings
    ADD CONSTRAINT filings_pkey PRIMARY KEY (id);


--
-- Name: index_memberships index_memberships_company_id_index_name_start_date_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.index_memberships
    ADD CONSTRAINT index_memberships_company_id_index_name_start_date_key UNIQUE (company_id, index_name, start_date);


--
-- Name: index_memberships index_memberships_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.index_memberships
    ADD CONSTRAINT index_memberships_pkey PRIMARY KEY (id);


--
-- Name: item_texts item_texts_ballot_item_id_kind_version_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.item_texts
    ADD CONSTRAINT item_texts_ballot_item_id_kind_version_key UNIQUE (ballot_item_id, kind, version);


--
-- Name: item_texts item_texts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.item_texts
    ADD CONSTRAINT item_texts_pkey PRIMARY KEY (id);


--
-- Name: item_vote_procedures item_vote_procedures_ballot_item_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.item_vote_procedures
    ADD CONSTRAINT item_vote_procedures_ballot_item_id_key UNIQUE (ballot_item_id);


--
-- Name: item_vote_procedures item_vote_procedures_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.item_vote_procedures
    ADD CONSTRAINT item_vote_procedures_pkey PRIMARY KEY (id);


--
-- Name: meetings meetings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meetings
    ADD CONSTRAINT meetings_pkey PRIMARY KEY (id);


--
-- Name: meetings meetings_proxy_filing_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meetings
    ADD CONSTRAINT meetings_proxy_filing_id_key UNIQUE (proxy_filing_id);


--
-- Name: nominees nominees_ballot_item_id_position_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nominees
    ADD CONSTRAINT nominees_ballot_item_id_position_key UNIQUE (ballot_item_id, "position");


--
-- Name: nominees nominees_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nominees
    ADD CONSTRAINT nominees_pkey PRIMARY KEY (id);


--
-- Name: pending_changes pending_changes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pending_changes
    ADD CONSTRAINT pending_changes_pkey PRIMARY KEY (id);


--
-- Name: reader_reports reader_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reader_reports
    ADD CONSTRAINT reader_reports_pkey PRIMARY KEY (id);


--
-- Name: reviews reviews_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reviews
    ADD CONSTRAINT reviews_pkey PRIMARY KEY (id);


--
-- Name: schema_migrations schema_migrations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);


--
-- Name: vote_results vote_results_ballot_item_id_nominee_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vote_results
    ADD CONSTRAINT vote_results_ballot_item_id_nominee_id_key UNIQUE NULLS NOT DISTINCT (ballot_item_id, nominee_id);


--
-- Name: vote_results vote_results_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vote_results
    ADD CONSTRAINT vote_results_pkey PRIMARY KEY (id);


--
-- Name: ballot_items_extraction_run_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ballot_items_extraction_run_id_idx ON public.ballot_items USING btree (extraction_run_id);


--
-- Name: check_results_extraction_run_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX check_results_extraction_run_id_idx ON public.check_results USING btree (extraction_run_id);


--
-- Name: company_ciks_company_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX company_ciks_company_id_idx ON public.company_ciks USING btree (company_id);


--
-- Name: corrections_ballot_item_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX corrections_ballot_item_id_idx ON public.corrections USING btree (ballot_item_id);


--
-- Name: data_quality_notes_company_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX data_quality_notes_company_id_idx ON public.data_quality_notes USING btree (company_id);


--
-- Name: disclosure_check_reviews_check_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX disclosure_check_reviews_check_idx ON public.disclosure_check_reviews USING btree (disclosure_check_id);


--
-- Name: disclosure_checks_company_season_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX disclosure_checks_company_season_idx ON public.disclosure_checks USING btree (company_id, season);


--
-- Name: disclosure_checks_live_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX disclosure_checks_live_key ON public.disclosure_checks USING btree (check_id, meeting_id, ballot_item_id, filing_id) NULLS NOT DISTINCT WHERE (superseded_at IS NULL);


--
-- Name: disclosure_disputes_finding_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX disclosure_disputes_finding_idx ON public.disclosure_disputes USING btree (finding_id);


--
-- Name: disclosure_finding_events_finding_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX disclosure_finding_events_finding_idx ON public.disclosure_finding_events USING btree (finding_id, id);


--
-- Name: disclosure_findings_company_season_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX disclosure_findings_company_season_idx ON public.disclosure_findings USING btree (company_id, season);


--
-- Name: extraction_runs_filing_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX extraction_runs_filing_id_idx ON public.extraction_runs USING btree (filing_id);


--
-- Name: filings_company_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX filings_company_id_idx ON public.filings USING btree (company_id);


--
-- Name: filings_stage_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX filings_stage_idx ON public.filings USING btree (stage);


--
-- Name: meetings_company_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX meetings_company_id_idx ON public.meetings USING btree (company_id);


--
-- Name: pending_changes_ballot_item_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX pending_changes_ballot_item_id_idx ON public.pending_changes USING btree (ballot_item_id);


--
-- Name: pending_changes_meeting_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX pending_changes_meeting_id_idx ON public.pending_changes USING btree (meeting_id);


--
-- Name: reader_reports_open_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX reader_reports_open_idx ON public.reader_reports USING btree (ballot_item_id) WHERE (status = 'open'::text);


--
-- Name: reviews_ballot_item_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX reviews_ballot_item_id_idx ON public.reviews USING btree (ballot_item_id);


--
-- Name: reviews_filing_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX reviews_filing_id_idx ON public.reviews USING btree (filing_id);


--
-- Name: reader_reports reader_reports_limit; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER reader_reports_limit BEFORE INSERT ON public.reader_reports FOR EACH ROW EXECUTE FUNCTION public.reader_reports_limit();


--
-- Name: ballot_items ballot_items_extraction_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ballot_items
    ADD CONSTRAINT ballot_items_extraction_run_id_fkey FOREIGN KEY (extraction_run_id) REFERENCES public.extraction_runs(id) ON DELETE RESTRICT;


--
-- Name: ballot_items ballot_items_meeting_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ballot_items
    ADD CONSTRAINT ballot_items_meeting_id_fkey FOREIGN KEY (meeting_id) REFERENCES public.meetings(id) ON DELETE RESTRICT;


--
-- Name: check_results check_results_extraction_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.check_results
    ADD CONSTRAINT check_results_extraction_run_id_fkey FOREIGN KEY (extraction_run_id) REFERENCES public.extraction_runs(id) ON DELETE RESTRICT;


--
-- Name: company_ciks company_ciks_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.company_ciks
    ADD CONSTRAINT company_ciks_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE RESTRICT;


--
-- Name: corrections corrections_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.corrections
    ADD CONSTRAINT corrections_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE RESTRICT;


--
-- Name: corrections corrections_review_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.corrections
    ADD CONSTRAINT corrections_review_id_fkey FOREIGN KEY (review_id) REFERENCES public.reviews(id) ON DELETE RESTRICT;


--
-- Name: data_quality_notes data_quality_notes_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.data_quality_notes
    ADD CONSTRAINT data_quality_notes_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE RESTRICT;


--
-- Name: data_quality_notes data_quality_notes_filing_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.data_quality_notes
    ADD CONSTRAINT data_quality_notes_filing_id_fkey FOREIGN KEY (filing_id) REFERENCES public.filings(id) ON DELETE RESTRICT;


--
-- Name: data_quality_notes data_quality_notes_meeting_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.data_quality_notes
    ADD CONSTRAINT data_quality_notes_meeting_id_fkey FOREIGN KEY (meeting_id) REFERENCES public.meetings(id) ON DELETE RESTRICT;


--
-- Name: disclosure_check_reviews disclosure_check_reviews_disclosure_check_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_check_reviews
    ADD CONSTRAINT disclosure_check_reviews_disclosure_check_id_fkey FOREIGN KEY (disclosure_check_id) REFERENCES public.disclosure_checks(id) ON DELETE RESTRICT;


--
-- Name: disclosure_checks disclosure_checks_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_checks
    ADD CONSTRAINT disclosure_checks_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE RESTRICT;


--
-- Name: disclosure_checks disclosure_checks_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_checks
    ADD CONSTRAINT disclosure_checks_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE RESTRICT;


--
-- Name: disclosure_checks disclosure_checks_filing_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_checks
    ADD CONSTRAINT disclosure_checks_filing_id_fkey FOREIGN KEY (filing_id) REFERENCES public.filings(id) ON DELETE RESTRICT;


--
-- Name: disclosure_checks disclosure_checks_meeting_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_checks
    ADD CONSTRAINT disclosure_checks_meeting_id_fkey FOREIGN KEY (meeting_id) REFERENCES public.meetings(id) ON DELETE RESTRICT;


--
-- Name: disclosure_disputes disclosure_disputes_finding_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_disputes
    ADD CONSTRAINT disclosure_disputes_finding_id_fkey FOREIGN KEY (finding_id) REFERENCES public.disclosure_findings(id) ON DELETE RESTRICT;


--
-- Name: disclosure_finding_events disclosure_finding_events_disclosure_check_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_finding_events
    ADD CONSTRAINT disclosure_finding_events_disclosure_check_id_fkey FOREIGN KEY (disclosure_check_id) REFERENCES public.disclosure_checks(id) ON DELETE RESTRICT;


--
-- Name: disclosure_finding_events disclosure_finding_events_finding_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_finding_events
    ADD CONSTRAINT disclosure_finding_events_finding_id_fkey FOREIGN KEY (finding_id) REFERENCES public.disclosure_findings(id) ON DELETE RESTRICT;


--
-- Name: disclosure_findings disclosure_findings_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_findings
    ADD CONSTRAINT disclosure_findings_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE RESTRICT;


--
-- Name: disclosure_findings disclosure_findings_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_findings
    ADD CONSTRAINT disclosure_findings_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE RESTRICT;


--
-- Name: disclosure_findings disclosure_findings_filing_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_findings
    ADD CONSTRAINT disclosure_findings_filing_id_fkey FOREIGN KEY (filing_id) REFERENCES public.filings(id) ON DELETE RESTRICT;


--
-- Name: disclosure_findings disclosure_findings_meeting_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_findings
    ADD CONSTRAINT disclosure_findings_meeting_id_fkey FOREIGN KEY (meeting_id) REFERENCES public.meetings(id) ON DELETE RESTRICT;


--
-- Name: disclosure_reports disclosure_reports_finding_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.disclosure_reports
    ADD CONSTRAINT disclosure_reports_finding_id_fkey FOREIGN KEY (finding_id) REFERENCES public.disclosure_findings(id) ON DELETE RESTRICT;


--
-- Name: discovery_coverage discovery_coverage_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.discovery_coverage
    ADD CONSTRAINT discovery_coverage_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE RESTRICT;


--
-- Name: extraction_runs extraction_runs_filing_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.extraction_runs
    ADD CONSTRAINT extraction_runs_filing_id_fkey FOREIGN KEY (filing_id) REFERENCES public.filings(id) ON DELETE RESTRICT;


--
-- Name: filings filings_company_id_cik_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.filings
    ADD CONSTRAINT filings_company_id_cik_fkey FOREIGN KEY (company_id, cik) REFERENCES public.company_ciks(company_id, cik) ON DELETE RESTRICT;


--
-- Name: filings filings_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.filings
    ADD CONSTRAINT filings_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE RESTRICT;


--
-- Name: index_memberships index_memberships_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.index_memberships
    ADD CONSTRAINT index_memberships_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE RESTRICT;


--
-- Name: item_texts item_texts_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.item_texts
    ADD CONSTRAINT item_texts_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE RESTRICT;


--
-- Name: item_texts item_texts_extraction_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.item_texts
    ADD CONSTRAINT item_texts_extraction_run_id_fkey FOREIGN KEY (extraction_run_id) REFERENCES public.extraction_runs(id) ON DELETE RESTRICT;


--
-- Name: item_vote_procedures item_vote_procedures_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.item_vote_procedures
    ADD CONSTRAINT item_vote_procedures_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE RESTRICT;


--
-- Name: item_vote_procedures item_vote_procedures_extraction_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.item_vote_procedures
    ADD CONSTRAINT item_vote_procedures_extraction_run_id_fkey FOREIGN KEY (extraction_run_id) REFERENCES public.extraction_runs(id) ON DELETE RESTRICT;


--
-- Name: meetings meetings_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meetings
    ADD CONSTRAINT meetings_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE RESTRICT;


--
-- Name: meetings meetings_proxy_filing_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.meetings
    ADD CONSTRAINT meetings_proxy_filing_id_fkey FOREIGN KEY (proxy_filing_id) REFERENCES public.filings(id) ON DELETE RESTRICT;


--
-- Name: nominees nominees_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nominees
    ADD CONSTRAINT nominees_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE RESTRICT;


--
-- Name: pending_changes pending_changes_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pending_changes
    ADD CONSTRAINT pending_changes_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE RESTRICT;


--
-- Name: pending_changes pending_changes_extraction_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pending_changes
    ADD CONSTRAINT pending_changes_extraction_run_id_fkey FOREIGN KEY (extraction_run_id) REFERENCES public.extraction_runs(id) ON DELETE RESTRICT;


--
-- Name: pending_changes pending_changes_meeting_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pending_changes
    ADD CONSTRAINT pending_changes_meeting_id_fkey FOREIGN KEY (meeting_id) REFERENCES public.meetings(id) ON DELETE RESTRICT;


--
-- Name: pending_changes pending_changes_review_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pending_changes
    ADD CONSTRAINT pending_changes_review_id_fkey FOREIGN KEY (review_id) REFERENCES public.reviews(id) ON DELETE SET NULL;


--
-- Name: reader_reports reader_reports_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reader_reports
    ADD CONSTRAINT reader_reports_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE RESTRICT;


--
-- Name: reviews reviews_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reviews
    ADD CONSTRAINT reviews_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE SET NULL;


--
-- Name: reviews reviews_filing_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reviews
    ADD CONSTRAINT reviews_filing_id_fkey FOREIGN KEY (filing_id) REFERENCES public.filings(id) ON DELETE RESTRICT;


--
-- Name: reviews reviews_item_text_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reviews
    ADD CONSTRAINT reviews_item_text_id_fkey FOREIGN KEY (item_text_id) REFERENCES public.item_texts(id) ON DELETE SET NULL;


--
-- Name: vote_results vote_results_ballot_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vote_results
    ADD CONSTRAINT vote_results_ballot_item_id_fkey FOREIGN KEY (ballot_item_id) REFERENCES public.ballot_items(id) ON DELETE RESTRICT;


--
-- Name: vote_results vote_results_extraction_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vote_results
    ADD CONSTRAINT vote_results_extraction_run_id_fkey FOREIGN KEY (extraction_run_id) REFERENCES public.extraction_runs(id) ON DELETE RESTRICT;


--
-- Name: vote_results vote_results_nominee_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vote_results
    ADD CONSTRAINT vote_results_nominee_id_fkey FOREIGN KEY (nominee_id) REFERENCES public.nominees(id) ON DELETE RESTRICT;


--
-- Name: vote_results vote_results_source_filing_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vote_results
    ADD CONSTRAINT vote_results_source_filing_id_fkey FOREIGN KEY (source_filing_id) REFERENCES public.filings(id) ON DELETE RESTRICT;


--
-- PostgreSQL database dump complete
--

\unrestrict dbmate


--
-- Dbmate schema migrations
--

INSERT INTO public.schema_migrations (version) VALUES
    ('20261121000001'),
    ('20261121000002'),
    ('20261121000003'),
    ('20261121000004'),
    ('20261121000005'),
    ('20261121000006'),
    ('20261122000001'),
    ('20261124000001'),
    ('20261125000001'),
    ('20261125000002'),
    ('20261128000001'),
    ('20261129000001'),
    ('20261130000001'),
    ('20261130000002'),
    ('20261130000003'),
    ('20261130000004'),
    ('20261130000005'),
    ('20261201000001'),
    ('20261204000001'),
    ('20261204000002'),
    ('20261211000001'),
    ('20261219000001');
