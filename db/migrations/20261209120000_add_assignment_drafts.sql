-- migrate:up
-- FR-90 (ticket 097, D67): a teacher asks for an assignment draft; the worker's draft
-- agent writes it as a job of its own kind. Queue fields work as in reference_checks
-- (D25: lease, attempts, ownership check on every write). New tables only: no existing
-- row changes.
CREATE TABLE assignment_drafts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- Who asked. The agent never receives it (it gets only the topic and languages).
    teacher_id bigint NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    -- The teacher's words, shown back to them; never logged. Its length is checked
    -- against drafts.topic_max_chars when it is queued.
    topic text NOT NULL CHECK (topic ~ '\S'),
    language text NOT NULL CHECK (language ~ '^[a-z][a-z0-9_-]{0,31}$'),
    -- The language of the draft's title and description.
    ui_language text NOT NULL CHECK (ui_language IN ('sr', 'en')),
    status varchar(20) NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed')),
    -- {"draft": {title, description_md, cases_yaml, reference_solution, time_limit_ms,
    -- memory_limit_mb} or null when the agent gave up, "note": text for the teacher}.
    -- Set exactly when the draft is done.
    outcome jsonb,
    -- Decided by the job, never by the agent (ticket 098); only a done draft can be.
    verified boolean NOT NULL DEFAULT false,
    -- A fixed reason or an exception's class name, never its message.
    error_reason text,
    -- The sum of the cost of its steps (draft_steps), kept up to date with each step,
    -- so a failed or abandoned draft still shows what it spent.
    total_cost numeric(10, 7) NOT NULL DEFAULT 0 CHECK (total_cost >= 0),
    attempts integer NOT NULL DEFAULT 0,
    created_at timestamp with time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    locked_until timestamp with time zone,
    CONSTRAINT assignment_drafts_outcome_when_done
        CHECK ((status = 'done') = (outcome IS NOT NULL)),
    CONSTRAINT assignment_drafts_reason_when_failed
        CHECK ((status = 'failed') = (error_reason IS NOT NULL)),
    CONSTRAINT assignment_drafts_verified_only_when_done
        CHECK (NOT verified OR status = 'done')
);

CREATE INDEX idx_available_assignment_drafts ON assignment_drafts (created_at)
    WHERE status IN ('queued', 'running');
-- A teacher's own drafts, newest first (ticket 099).
CREATE INDEX idx_assignment_drafts_teacher
    ON assignment_drafts (teacher_id, created_at DESC);

-- What a draft's agent did, one row per LLM call or tool call, in order. Written by
-- the LLM and the tools the job gives the agent, never by the agent itself. Steps of
-- an attempt that lost its lease stay: their cost was spent.
CREATE TABLE draft_steps (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    draft_id bigint NOT NULL REFERENCES assignment_drafts (id) ON DELETE CASCADE,
    step_no integer NOT NULL CHECK (step_no > 0),
    kind varchar(10) NOT NULL CHECK (kind IN ('llm', 'tool')),
    -- A tool's or call's name ("run_cases"), not free text.
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 64),
    started_at timestamp with time zone NOT NULL,
    duration_ms integer NOT NULL CHECK (duration_ms >= 0),
    model text,
    input_tokens integer CHECK (input_tokens >= 0),
    output_tokens integer CHECK (output_tokens >= 0),
    cost numeric(10, 7) CHECK (cost >= 0),
    -- A short outcome ("3 of 4 cases passed"); the same bound is
    -- drafts.steps.SUMMARY_MAX_CHARS, which cuts it before it is written.
    summary text CHECK (char_length(summary) <= 200),
    CONSTRAINT draft_steps_step_no_unique UNIQUE (draft_id, step_no),
    CONSTRAINT draft_steps_fields_of_kind CHECK (
        (kind = 'llm' AND model IS NOT NULL AND input_tokens IS NOT NULL
            AND output_tokens IS NOT NULL AND cost IS NOT NULL)
        OR (kind = 'tool' AND summary IS NOT NULL AND model IS NULL
            AND input_tokens IS NULL AND output_tokens IS NULL AND cost IS NULL)
    )
);

-- migrate:down
DROP TABLE draft_steps;
DROP TABLE assignment_drafts;
