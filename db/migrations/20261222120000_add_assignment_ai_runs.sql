-- migrate:up
-- FR-115 (ticket 174, D69): the AI actions of the assignment form run as a worker job
-- of their own kind. Queue fields work as in assignment_drafts (D25: lease, attempts,
-- ownership check on every write). New tables only: no existing row changes.
CREATE TABLE assignment_ai_runs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    assignment_id bigint NOT NULL REFERENCES assignments (id) ON DELETE CASCADE,
    -- Who asked. The action never receives it.
    teacher_id bigint NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    action text NOT NULL CHECK (action IN ('tests', 'clarity', 'own_check')),
    status varchar(20) NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    locked_until timestamp with time zone,
    -- What the action needs, copied from the assignment when the run was queued, so a
    -- later edit does not change a run in flight. Never student data.
    request jsonb NOT NULL,
    -- What the action reports while it runs, for the form's page.
    progress jsonb,
    -- The action's proposals. Set exactly when the run is done.
    result jsonb,
    -- A fixed reason or an exception's class name, never its message. Set exactly when
    -- the run failed.
    reason text,
    prompt_version text,
    -- The model the last LLM call reported; null while none was made.
    model text,
    -- Sums over every LLM call of every attempt, kept up to date with each call, so a
    -- failed or abandoned run still shows what it spent.
    input_tokens integer NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens integer NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    cost numeric(10, 7) NOT NULL DEFAULT 0 CHECK (cost >= 0),
    created_at timestamp with time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    -- When the teacher added or discarded the proposals (tickets 176, 180).
    closed_at timestamp with time zone,
    CONSTRAINT assignment_ai_runs_result_when_done
        CHECK ((status = 'done') = (result IS NOT NULL)),
    CONSTRAINT assignment_ai_runs_reason_when_failed
        CHECK ((status = 'failed') = (reason IS NOT NULL))
);

-- An assignment's runs in order: its spending, the form's latest run per action.
CREATE INDEX idx_assignment_ai_runs_assignment
    ON assignment_ai_runs (assignment_id, created_at);

-- FR-118 (ticket 177 writes it): every AI change the teacher accepted, with the step's
-- fields before and after, so Poništi can put the step back.
CREATE TABLE assignment_changes (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    assignment_id bigint NOT NULL REFERENCES assignments (id) ON DELETE CASCADE,
    -- The run whose proposal was accepted, when there was one.
    run_id bigint REFERENCES assignment_ai_runs (id) ON DELETE SET NULL,
    step text NOT NULL CHECK (step IN ('tekst', 'resenje')),
    -- What was accepted ("tests_added"), a fixed name, not free text.
    action text NOT NULL CHECK (char_length(action) BETWEEN 1 AND 64),
    before jsonb NOT NULL,
    after jsonb NOT NULL,
    teacher_id bigint NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    created_at timestamp with time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    undone_at timestamp with time zone
);

CREATE INDEX idx_assignment_changes_assignment
    ON assignment_changes (assignment_id, created_at);

-- migrate:down
-- Loses the runs' records and their costs (the month's draft spending drops by them)
-- and every kept change, so Poništi has nothing to restore.
DROP TABLE assignment_changes;
DROP TABLE assignment_ai_runs;
