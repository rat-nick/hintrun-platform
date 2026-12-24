-- migrate:up
-- FR-82 (ticket 065): the worker runs an assignment's reference solution against its
-- cases, as a job of its own kind. One row per assignment: a save deletes the old row
-- and inserts a new one, so a run of an outdated version cannot write its result (the
-- id it finishes by is gone). The row holds a copy of what it checks (code, language,
-- test file, limits), so a run never reads an assignment that changed under it.
-- Queue fields work as in submissions (D25). A new table only: no existing row
-- changes, and assignments saved before this migration get a check on their next save.
CREATE TABLE reference_checks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    assignment_id bigint NOT NULL UNIQUE REFERENCES assignments (id) ON DELETE CASCADE,
    code text NOT NULL,
    language text NOT NULL CHECK (language ~ '^[a-z][a-z0-9_-]{0,31}$'),
    test_file text NOT NULL,
    time_limit_ms integer NOT NULL CHECK (time_limit_ms > 0),
    memory_limit_mb integer NOT NULL CHECK (memory_limit_mb > 0),
    status varchar(20) NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts integer NOT NULL DEFAULT 0,
    error_reason text,
    created_at timestamp with time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    locked_until timestamp with time zone,
    -- One object per case, in the test file's order: name, hidden, outcome, output,
    -- stderr_tail, duration_ms, peak_memory_kb. Set exactly when the check is done.
    results jsonb,
    CONSTRAINT reference_checks_results_when_done
        CHECK ((status = 'done') = (results IS NOT NULL))
);

CREATE INDEX idx_available_reference_checks ON reference_checks (created_at)
    WHERE status IN ('queued', 'running');

-- migrate:down
DROP TABLE reference_checks;
