\restrict dbmate

-- Dumped from database version 17.11
-- Dumped by pg_dump version 17.11 (Ubuntu 17.11-1.pgdg24.04+2)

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

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: assignment_ai_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assignment_ai_runs (
    id bigint NOT NULL,
    assignment_id bigint NOT NULL,
    teacher_id bigint NOT NULL,
    action text NOT NULL,
    status character varying(20) DEFAULT 'queued'::character varying NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    locked_until timestamp with time zone,
    request jsonb NOT NULL,
    progress jsonb,
    result jsonb,
    reason text,
    prompt_version text,
    model text,
    input_tokens integer DEFAULT 0 NOT NULL,
    output_tokens integer DEFAULT 0 NOT NULL,
    cost numeric(10,7) DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    closed_at timestamp with time zone,
    CONSTRAINT assignment_ai_runs_action_check CHECK ((action = ANY (ARRAY['tests'::text, 'clarity'::text, 'own_check'::text, 'restory'::text, 'solve'::text]))),
    CONSTRAINT assignment_ai_runs_attempts_check CHECK ((attempts >= 0)),
    CONSTRAINT assignment_ai_runs_cost_check CHECK ((cost >= (0)::numeric)),
    CONSTRAINT assignment_ai_runs_input_tokens_check CHECK ((input_tokens >= 0)),
    CONSTRAINT assignment_ai_runs_output_tokens_check CHECK ((output_tokens >= 0)),
    CONSTRAINT assignment_ai_runs_reason_when_failed CHECK ((((status)::text = 'failed'::text) = (reason IS NOT NULL))),
    CONSTRAINT assignment_ai_runs_result_when_done CHECK ((((status)::text = 'done'::text) = (result IS NOT NULL))),
    CONSTRAINT assignment_ai_runs_status_check CHECK (((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'done'::character varying, 'failed'::character varying])::text[])))
);


--
-- Name: assignment_ai_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.assignment_ai_runs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.assignment_ai_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: assignment_changes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assignment_changes (
    id bigint NOT NULL,
    assignment_id bigint NOT NULL,
    run_id bigint,
    step text NOT NULL,
    action text NOT NULL,
    before jsonb NOT NULL,
    after jsonb NOT NULL,
    teacher_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    undone_at timestamp with time zone,
    CONSTRAINT assignment_changes_action_check CHECK (((char_length(action) >= 1) AND (char_length(action) <= 64))),
    CONSTRAINT assignment_changes_step_check CHECK ((step = ANY (ARRAY['tekst'::text, 'resenje'::text])))
);


--
-- Name: assignment_changes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.assignment_changes ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.assignment_changes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: assignment_drafts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assignment_drafts (
    id bigint NOT NULL,
    teacher_id bigint NOT NULL,
    topic text NOT NULL,
    language text NOT NULL,
    ui_language text NOT NULL,
    status character varying(20) DEFAULT 'queued'::character varying NOT NULL,
    outcome jsonb,
    verified boolean DEFAULT false NOT NULL,
    error_reason text,
    total_cost numeric(10,7) DEFAULT 0 NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    locked_until timestamp with time zone,
    story boolean DEFAULT false NOT NULL,
    forbidden text[] DEFAULT '{}'::text[] NOT NULL,
    CONSTRAINT assignment_drafts_language_check CHECK ((language ~ '^[a-z][a-z0-9_-]{0,31}$'::text)),
    CONSTRAINT assignment_drafts_outcome_when_done CHECK ((((status)::text = 'done'::text) = (outcome IS NOT NULL))),
    CONSTRAINT assignment_drafts_reason_when_failed CHECK ((((status)::text = 'failed'::text) = (error_reason IS NOT NULL))),
    CONSTRAINT assignment_drafts_status_check CHECK (((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'done'::character varying, 'failed'::character varying])::text[]))),
    CONSTRAINT assignment_drafts_topic_check CHECK ((topic ~ '\S'::text)),
    CONSTRAINT assignment_drafts_total_cost_check CHECK ((total_cost >= (0)::numeric)),
    CONSTRAINT assignment_drafts_ui_language_check CHECK ((ui_language = ANY (ARRAY['sr'::text, 'en'::text]))),
    CONSTRAINT assignment_drafts_verified_only_when_done CHECK (((NOT verified) OR ((status)::text = 'done'::text)))
);


--
-- Name: assignment_drafts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.assignment_drafts ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.assignment_drafts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: assignments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.assignments (
    id bigint NOT NULL,
    class_id bigint NOT NULL,
    title character varying(255) NOT NULL,
    description text NOT NULL,
    reference_solution text,
    test_file text NOT NULL,
    time_limit_ms integer NOT NULL,
    memory_limit_mb integer NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    open boolean DEFAULT false NOT NULL,
    archived_at timestamp with time zone,
    reference_language text DEFAULT 'python'::text NOT NULL,
    editor_completion boolean DEFAULT true NOT NULL,
    hints_enabled boolean DEFAULT true NOT NULL,
    lesson_date date,
    first_opened_at timestamp with time zone,
    CONSTRAINT assignments_archived_is_closed CHECK (((archived_at IS NULL) OR (NOT open))),
    CONSTRAINT assignments_memory_limit_mb_check CHECK ((memory_limit_mb > 0)),
    CONSTRAINT assignments_reference_language_format CHECK ((reference_language ~ '^[a-z][a-z0-9_-]{0,31}$'::text)),
    CONSTRAINT assignments_time_limit_ms_check CHECK ((time_limit_ms > 0))
);


--
-- Name: assignments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.assignments ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.assignments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: classes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.classes (
    id bigint NOT NULL,
    teacher_id bigint NOT NULL,
    name character varying(255) NOT NULL,
    class_code character varying(10) NOT NULL,
    active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    languages text[] DEFAULT '{}'::text[] NOT NULL,
    ui_language text DEFAULT 'sr'::text NOT NULL,
    CONSTRAINT classes_class_code_format CHECK (((class_code)::text ~ '^[A-Z0-9]{10}$'::text)),
    CONSTRAINT classes_languages_format CHECK (((array_to_string(languages, ','::text) ~ '^([a-z][a-z0-9_-]{0,31}(,|$))*$'::text) AND (string_to_array(array_to_string(languages, ','::text), ','::text) = languages))),
    CONSTRAINT classes_ui_language_known CHECK ((ui_language = ANY (ARRAY['sr'::text, 'en'::text])))
);


--
-- Name: classes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.classes ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.classes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: code_drafts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.code_drafts (
    student_id bigint NOT NULL,
    assignment_id bigint NOT NULL,
    language text NOT NULL,
    code text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT code_drafts_code_check CHECK ((length(code) <= 20000))
);


--
-- Name: draft_steps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.draft_steps (
    id bigint NOT NULL,
    draft_id bigint NOT NULL,
    step_no integer NOT NULL,
    kind character varying(10) NOT NULL,
    name text NOT NULL,
    started_at timestamp with time zone NOT NULL,
    duration_ms integer NOT NULL,
    model text,
    input_tokens integer,
    output_tokens integer,
    cost numeric(10,7),
    summary text,
    answer text,
    CONSTRAINT draft_steps_answer_only_llm CHECK ((((kind)::text = 'llm'::text) OR (answer IS NULL))),
    CONSTRAINT draft_steps_cost_check CHECK ((cost >= (0)::numeric)),
    CONSTRAINT draft_steps_duration_ms_check CHECK ((duration_ms >= 0)),
    CONSTRAINT draft_steps_fields_of_kind CHECK (((((kind)::text = 'llm'::text) AND (model IS NOT NULL) AND (input_tokens IS NOT NULL) AND (output_tokens IS NOT NULL) AND (cost IS NOT NULL)) OR (((kind)::text = 'tool'::text) AND (summary IS NOT NULL) AND (model IS NULL) AND (input_tokens IS NULL) AND (output_tokens IS NULL) AND (cost IS NULL)))),
    CONSTRAINT draft_steps_input_tokens_check CHECK ((input_tokens >= 0)),
    CONSTRAINT draft_steps_kind_check CHECK (((kind)::text = ANY ((ARRAY['llm'::character varying, 'tool'::character varying])::text[]))),
    CONSTRAINT draft_steps_name_check CHECK (((char_length(name) >= 1) AND (char_length(name) <= 64))),
    CONSTRAINT draft_steps_output_tokens_check CHECK ((output_tokens >= 0)),
    CONSTRAINT draft_steps_step_no_check CHECK ((step_no > 0)),
    CONSTRAINT draft_steps_summary_check CHECK ((char_length(summary) <= 200))
);


--
-- Name: draft_steps_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.draft_steps ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.draft_steps_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: enrollments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.enrollments (
    student_id bigint NOT NULL,
    class_id bigint NOT NULL,
    enrolled_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);


--
-- Name: hint_ratings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.hint_ratings (
    id bigint NOT NULL,
    student_id bigint NOT NULL,
    hint_id bigint NOT NULL,
    rating character varying(20) NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT hint_ratings_rating_check CHECK (((rating)::text = ANY ((ARRAY['helpful'::character varying, 'not_helpful'::character varying])::text[])))
);


--
-- Name: hint_ratings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.hint_ratings ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.hint_ratings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: hints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.hints (
    id bigint NOT NULL,
    submission_id bigint NOT NULL,
    text text,
    target_test text,
    prompt_version character varying(100) NOT NULL,
    model character varying(100) NOT NULL,
    used_reference_solution boolean DEFAULT false NOT NULL,
    latency_ms integer,
    input_tokens integer,
    output_tokens integer,
    cost numeric(10,7),
    attempts integer NOT NULL,
    currency character varying(10),
    leak_check_passed boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    error_reason text,
    leak_check_reason character varying(30),
    CONSTRAINT cost_requires_currency CHECK (((cost IS NULL) OR (currency IS NOT NULL))),
    CONSTRAINT hints_attempts_check CHECK ((attempts >= 1)),
    CONSTRAINT hints_cost_check CHECK ((cost >= (0)::numeric)),
    CONSTRAINT hints_error_reason_check CHECK ((error_reason = ANY (ARRAY['invalid_output'::text, 'provider_error'::text, 'timeout'::text]))),
    CONSTRAINT hints_error_xor_content CHECK ((((error_reason IS NULL) AND (text IS NOT NULL) AND (target_test IS NOT NULL)) OR ((error_reason IS NOT NULL) AND (text IS NULL) AND (target_test IS NULL)))),
    CONSTRAINT hints_input_tokens_check CHECK ((input_tokens >= 0)),
    CONSTRAINT hints_latency_ms_check CHECK ((latency_ms >= 0)),
    CONSTRAINT hints_leak_check_reason_values CHECK (((leak_check_reason)::text = ANY ((ARRAY['code_block'::character varying, 'long_code_line'::character varying, 'reference_similarity'::character varying])::text[]))),
    CONSTRAINT hints_leak_reason_only_when_rejected CHECK (((leak_check_reason IS NULL) OR ((leak_check_passed IS FALSE) AND (error_reason IS NULL)))),
    CONSTRAINT hints_output_tokens_check CHECK ((output_tokens >= 0)),
    CONSTRAINT leak_check_requires_non_error_row CHECK (((leak_check_passed IS FALSE) OR (error_reason IS NULL)))
);


--
-- Name: hints_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.hints ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.hints_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: reference_checks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.reference_checks (
    id bigint NOT NULL,
    assignment_id bigint NOT NULL,
    code text NOT NULL,
    language text NOT NULL,
    test_file text NOT NULL,
    time_limit_ms integer NOT NULL,
    memory_limit_mb integer NOT NULL,
    status character varying(20) DEFAULT 'queued'::character varying NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    error_reason text,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    locked_until timestamp with time zone,
    results jsonb,
    CONSTRAINT reference_checks_language_check CHECK ((language ~ '^[a-z][a-z0-9_-]{0,31}$'::text)),
    CONSTRAINT reference_checks_memory_limit_mb_check CHECK ((memory_limit_mb > 0)),
    CONSTRAINT reference_checks_results_when_done CHECK ((((status)::text = 'done'::text) = (results IS NOT NULL))),
    CONSTRAINT reference_checks_status_check CHECK (((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'done'::character varying, 'failed'::character varying])::text[]))),
    CONSTRAINT reference_checks_time_limit_ms_check CHECK ((time_limit_ms > 0))
);


--
-- Name: reference_checks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.reference_checks ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.reference_checks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: roster_import_previews; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.roster_import_previews (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    staff_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    file_name text NOT NULL,
    delimiter text NOT NULL,
    class_ids bigint[] NOT NULL,
    rows jsonb NOT NULL
);


--
-- Name: schema_migrations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.schema_migrations (
    version character varying NOT NULL
);


--
-- Name: students; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.students (
    id bigint NOT NULL,
    username character varying(30) NOT NULL,
    password_hash character varying(255) NOT NULL,
    name character varying(255) NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    last_login timestamp with time zone,
    must_change_password boolean DEFAULT true NOT NULL,
    theme text DEFAULT 'system'::text NOT NULL,
    CONSTRAINT students_theme_check CHECK ((theme = ANY (ARRAY['system'::text, 'light'::text, 'dark'::text])))
);


--
-- Name: students_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.students ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.students_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: submissions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.submissions (
    id bigint NOT NULL,
    assignment_id bigint NOT NULL,
    student_id bigint NOT NULL,
    code text NOT NULL,
    status character varying(20) DEFAULT 'queued'::character varying NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    error_reason text,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    locked_until timestamp with time zone,
    hint_requested_at timestamp with time zone,
    hint_locked_until timestamp with time zone,
    time_limit_ms integer,
    memory_limit_mb integer,
    language text DEFAULT 'python'::text NOT NULL,
    hint_test text,
    hint_hidden boolean DEFAULT false NOT NULL,
    editor_completion boolean,
    hints_enabled boolean,
    CONSTRAINT submissions_code_check CHECK ((length(code) <= 20000)),
    CONSTRAINT submissions_hint_choice_one CHECK ((NOT ((hint_test IS NOT NULL) AND hint_hidden))),
    CONSTRAINT submissions_hint_request_after_finish CHECK (((hint_requested_at IS NULL) OR (finished_at IS NOT NULL))),
    CONSTRAINT submissions_language_format CHECK ((language ~ '^[a-z][a-z0-9_-]{0,31}$'::text)),
    CONSTRAINT submissions_memory_limit_mb_check CHECK ((memory_limit_mb > 0)),
    CONSTRAINT submissions_status_check CHECK (((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'done'::character varying, 'failed'::character varying])::text[]))),
    CONSTRAINT submissions_time_limit_ms_check CHECK ((time_limit_ms > 0))
);


--
-- Name: submissions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.submissions ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.submissions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: teacher_hints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.teacher_hints (
    id bigint NOT NULL,
    hint_id bigint NOT NULL,
    teacher_id bigint NOT NULL,
    text text NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);


--
-- Name: teacher_hints_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.teacher_hints ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.teacher_hints_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: teachers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.teachers (
    id bigint NOT NULL,
    is_admin boolean DEFAULT false NOT NULL,
    email character varying(255) NOT NULL,
    name character varying(255) NOT NULL,
    password_hash character varying(255) NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    theme text DEFAULT 'system'::text NOT NULL,
    CONSTRAINT teachers_theme_check CHECK ((theme = ANY (ARRAY['system'::text, 'light'::text, 'dark'::text])))
);


--
-- Name: teachers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.teachers ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.teachers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: test_results; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.test_results (
    id bigint NOT NULL,
    submission_id bigint NOT NULL,
    test_name text NOT NULL,
    outcome character varying(20) NOT NULL,
    output text,
    duration_ms integer NOT NULL,
    stderr_tail text,
    hidden boolean DEFAULT false NOT NULL,
    peak_memory_kb integer,
    CONSTRAINT test_results_duration_ms_check CHECK ((duration_ms >= 0)),
    CONSTRAINT test_results_outcome_check CHECK (((outcome)::text = ANY ((ARRAY['passed'::character varying, 'failed'::character varying, 'error'::character varying, 'tle'::character varying, 'mle'::character varying, 'correct_mle'::character varying, 'ole'::character varying, 'compile_error'::character varying])::text[]))),
    CONSTRAINT test_results_peak_memory_kb_check CHECK ((peak_memory_kb >= 0))
);


--
-- Name: test_results_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.test_results ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.test_results_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: waitlist_entries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.waitlist_entries (
    id bigint NOT NULL,
    email character varying(254) NOT NULL,
    name character varying(200) NOT NULL,
    institution character varying(200) NOT NULL,
    role text NOT NULL,
    message character varying(1000),
    language text NOT NULL,
    consented_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT waitlist_entries_language_check CHECK ((language = ANY (ARRAY['sr'::text, 'en'::text]))),
    CONSTRAINT waitlist_entries_role_check CHECK ((role = ANY (ARRAY['teacher'::text, 'school_leadership'::text, 'university'::text, 'other'::text])))
);


--
-- Name: waitlist_entries_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.waitlist_entries ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.waitlist_entries_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: assignment_ai_runs assignment_ai_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignment_ai_runs
    ADD CONSTRAINT assignment_ai_runs_pkey PRIMARY KEY (id);


--
-- Name: assignment_changes assignment_changes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignment_changes
    ADD CONSTRAINT assignment_changes_pkey PRIMARY KEY (id);


--
-- Name: assignment_drafts assignment_drafts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignment_drafts
    ADD CONSTRAINT assignment_drafts_pkey PRIMARY KEY (id);


--
-- Name: assignments assignments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignments
    ADD CONSTRAINT assignments_pkey PRIMARY KEY (id);


--
-- Name: classes classes_class_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.classes
    ADD CONSTRAINT classes_class_code_key UNIQUE (class_code);


--
-- Name: classes classes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.classes
    ADD CONSTRAINT classes_pkey PRIMARY KEY (id);


--
-- Name: code_drafts code_drafts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.code_drafts
    ADD CONSTRAINT code_drafts_pkey PRIMARY KEY (student_id, assignment_id);


--
-- Name: draft_steps draft_steps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.draft_steps
    ADD CONSTRAINT draft_steps_pkey PRIMARY KEY (id);


--
-- Name: draft_steps draft_steps_step_no_unique; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.draft_steps
    ADD CONSTRAINT draft_steps_step_no_unique UNIQUE (draft_id, step_no);


--
-- Name: enrollments enrollments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enrollments
    ADD CONSTRAINT enrollments_pkey PRIMARY KEY (student_id, class_id);


--
-- Name: hint_ratings hint_ratings_hint_id_student_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hint_ratings
    ADD CONSTRAINT hint_ratings_hint_id_student_id_key UNIQUE (hint_id, student_id);


--
-- Name: hint_ratings hint_ratings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hint_ratings
    ADD CONSTRAINT hint_ratings_pkey PRIMARY KEY (id);


--
-- Name: hints hints_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hints
    ADD CONSTRAINT hints_pkey PRIMARY KEY (id);


--
-- Name: hints hints_submission_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hints
    ADD CONSTRAINT hints_submission_id_key UNIQUE (submission_id);


--
-- Name: reference_checks reference_checks_assignment_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reference_checks
    ADD CONSTRAINT reference_checks_assignment_id_key UNIQUE (assignment_id);


--
-- Name: reference_checks reference_checks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reference_checks
    ADD CONSTRAINT reference_checks_pkey PRIMARY KEY (id);


--
-- Name: roster_import_previews roster_import_previews_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.roster_import_previews
    ADD CONSTRAINT roster_import_previews_pkey PRIMARY KEY (id);


--
-- Name: schema_migrations schema_migrations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);


--
-- Name: students students_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.students
    ADD CONSTRAINT students_pkey PRIMARY KEY (id);


--
-- Name: submissions submissions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.submissions
    ADD CONSTRAINT submissions_pkey PRIMARY KEY (id);


--
-- Name: teacher_hints teacher_hints_hint_id_teacher_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.teacher_hints
    ADD CONSTRAINT teacher_hints_hint_id_teacher_id_key UNIQUE (hint_id, teacher_id);


--
-- Name: teacher_hints teacher_hints_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.teacher_hints
    ADD CONSTRAINT teacher_hints_pkey PRIMARY KEY (id);


--
-- Name: teachers teachers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.teachers
    ADD CONSTRAINT teachers_pkey PRIMARY KEY (id);


--
-- Name: test_results test_results_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.test_results
    ADD CONSTRAINT test_results_pkey PRIMARY KEY (id);


--
-- Name: test_results test_results_submission_id_test_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.test_results
    ADD CONSTRAINT test_results_submission_id_test_name_key UNIQUE (submission_id, test_name);


--
-- Name: waitlist_entries waitlist_entries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.waitlist_entries
    ADD CONSTRAINT waitlist_entries_pkey PRIMARY KEY (id);


--
-- Name: idx_assignment_ai_runs_assignment; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_assignment_ai_runs_assignment ON public.assignment_ai_runs USING btree (assignment_id, created_at);


--
-- Name: idx_assignment_changes_assignment; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_assignment_changes_assignment ON public.assignment_changes USING btree (assignment_id, created_at);


--
-- Name: idx_assignment_drafts_teacher; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_assignment_drafts_teacher ON public.assignment_drafts USING btree (teacher_id, created_at DESC);


--
-- Name: idx_assignments_class_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_assignments_class_id ON public.assignments USING btree (class_id);


--
-- Name: idx_available_assignment_drafts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_available_assignment_drafts ON public.assignment_drafts USING btree (created_at) WHERE ((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying])::text[]));


--
-- Name: idx_available_reference_checks; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_available_reference_checks ON public.reference_checks USING btree (created_at) WHERE ((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying])::text[]));


--
-- Name: idx_available_submissions; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_available_submissions ON public.submissions USING btree (created_at) WHERE ((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying])::text[]));


--
-- Name: idx_classes_teacher_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_classes_teacher_id ON public.classes USING btree (teacher_id);


--
-- Name: idx_enrollments_class_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_enrollments_class_id ON public.enrollments USING btree (class_id);


--
-- Name: idx_students_username_lower; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_students_username_lower ON public.students USING btree (lower((username)::text));


--
-- Name: idx_submissions_assignment_created_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_submissions_assignment_created_id ON public.submissions USING btree (assignment_id, created_at DESC, id DESC);


--
-- Name: idx_submissions_assignment_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_submissions_assignment_id ON public.submissions USING btree (assignment_id);


--
-- Name: idx_submissions_student_assignment_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_submissions_student_assignment_created ON public.submissions USING btree (student_id, assignment_id, created_at);


--
-- Name: idx_submissions_student_hint_requested; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_submissions_student_hint_requested ON public.submissions USING btree (student_id, hint_requested_at) WHERE (hint_requested_at IS NOT NULL);


--
-- Name: idx_teachers_email_lower; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_teachers_email_lower ON public.teachers USING btree (lower((email)::text));


--
-- Name: idx_waitlist_entries_email_lower; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_waitlist_entries_email_lower ON public.waitlist_entries USING btree (lower((email)::text));


--
-- Name: assignment_ai_runs assignment_ai_runs_assignment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignment_ai_runs
    ADD CONSTRAINT assignment_ai_runs_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES public.assignments(id) ON DELETE CASCADE;


--
-- Name: assignment_ai_runs assignment_ai_runs_teacher_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignment_ai_runs
    ADD CONSTRAINT assignment_ai_runs_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES public.teachers(id) ON DELETE CASCADE;


--
-- Name: assignment_changes assignment_changes_assignment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignment_changes
    ADD CONSTRAINT assignment_changes_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES public.assignments(id) ON DELETE CASCADE;


--
-- Name: assignment_changes assignment_changes_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignment_changes
    ADD CONSTRAINT assignment_changes_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.assignment_ai_runs(id) ON DELETE SET NULL;


--
-- Name: assignment_changes assignment_changes_teacher_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignment_changes
    ADD CONSTRAINT assignment_changes_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES public.teachers(id) ON DELETE CASCADE;


--
-- Name: assignment_drafts assignment_drafts_teacher_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignment_drafts
    ADD CONSTRAINT assignment_drafts_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES public.teachers(id) ON DELETE CASCADE;


--
-- Name: assignments assignments_class_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.assignments
    ADD CONSTRAINT assignments_class_id_fkey FOREIGN KEY (class_id) REFERENCES public.classes(id);


--
-- Name: classes classes_teacher_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.classes
    ADD CONSTRAINT classes_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES public.teachers(id);


--
-- Name: code_drafts code_drafts_assignment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.code_drafts
    ADD CONSTRAINT code_drafts_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES public.assignments(id) ON DELETE CASCADE;


--
-- Name: code_drafts code_drafts_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.code_drafts
    ADD CONSTRAINT code_drafts_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id) ON DELETE CASCADE;


--
-- Name: draft_steps draft_steps_draft_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.draft_steps
    ADD CONSTRAINT draft_steps_draft_id_fkey FOREIGN KEY (draft_id) REFERENCES public.assignment_drafts(id) ON DELETE CASCADE;


--
-- Name: enrollments enrollments_class_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enrollments
    ADD CONSTRAINT enrollments_class_id_fkey FOREIGN KEY (class_id) REFERENCES public.classes(id);


--
-- Name: enrollments enrollments_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.enrollments
    ADD CONSTRAINT enrollments_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id);


--
-- Name: hint_ratings hint_ratings_hint_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hint_ratings
    ADD CONSTRAINT hint_ratings_hint_id_fkey FOREIGN KEY (hint_id) REFERENCES public.hints(id);


--
-- Name: hint_ratings hint_ratings_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hint_ratings
    ADD CONSTRAINT hint_ratings_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id);


--
-- Name: hints hints_submission_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hints
    ADD CONSTRAINT hints_submission_id_fkey FOREIGN KEY (submission_id) REFERENCES public.submissions(id);


--
-- Name: reference_checks reference_checks_assignment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reference_checks
    ADD CONSTRAINT reference_checks_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES public.assignments(id) ON DELETE CASCADE;


--
-- Name: roster_import_previews roster_import_previews_staff_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.roster_import_previews
    ADD CONSTRAINT roster_import_previews_staff_id_fkey FOREIGN KEY (staff_id) REFERENCES public.teachers(id) ON DELETE CASCADE;


--
-- Name: submissions submissions_assignment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.submissions
    ADD CONSTRAINT submissions_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES public.assignments(id);


--
-- Name: submissions submissions_student_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.submissions
    ADD CONSTRAINT submissions_student_id_fkey FOREIGN KEY (student_id) REFERENCES public.students(id);


--
-- Name: teacher_hints teacher_hints_hint_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.teacher_hints
    ADD CONSTRAINT teacher_hints_hint_id_fkey FOREIGN KEY (hint_id) REFERENCES public.hints(id);


--
-- Name: teacher_hints teacher_hints_teacher_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.teacher_hints
    ADD CONSTRAINT teacher_hints_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES public.teachers(id);


--
-- Name: test_results test_results_submission_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.test_results
    ADD CONSTRAINT test_results_submission_id_fkey FOREIGN KEY (submission_id) REFERENCES public.submissions(id);


--
-- PostgreSQL database dump complete
--

\unrestrict dbmate


--
-- Dbmate schema migrations
--

INSERT INTO public.schema_migrations (version) VALUES
    ('20261006222545'),
    ('20261013222813'),
    ('20261103224101'),
    ('20261116190000'),
    ('20261116190100'),
    ('20261121120000'),
    ('20261121180000'),
    ('20261123120000'),
    ('20261124120000'),
    ('20261124130000'),
    ('20261130120000'),
    ('20261202120000'),
    ('20261203120000'),
    ('20261209120000'),
    ('20261211120000'),
    ('20261211130000'),
    ('20261212120000'),
    ('20261213120000'),
    ('20261214120000'),
    ('20261218120000'),
    ('20261218130000'),
    ('20261219120000'),
    ('20261221120000'),
    ('20261221130000'),
    ('20261222120000'),
    ('20261223120000'),
    ('20261223130000');
