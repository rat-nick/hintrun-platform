-- migrate:up
-- D49 / FR-43: memory is measured, not killed at the assignment's limit. A correct
-- output over the limit gets its own outcome, which is not a pass.
ALTER TABLE test_results DROP CONSTRAINT test_results_outcome_check;
ALTER TABLE test_results ADD CONSTRAINT test_results_outcome_check
    CHECK (outcome IN ('passed', 'failed', 'error', 'tle', 'mle', 'correct_mle', 'ole'));

-- FR-42: the program's own peak memory, in KB (the idle interpreter not counted).
-- NULL for results stored before the measurement existed, and for cases the
-- container never reported.
ALTER TABLE test_results ADD COLUMN peak_memory_kb INTEGER
    CONSTRAINT test_results_peak_memory_kb_check CHECK (peak_memory_kb >= 0);

-- FR-42: the limits a submission was actually run with. Limits stay editable, so the
-- assignment's current values say nothing about an older run. NULL for submissions
-- checked before this migration, and until the worker stores the results.
ALTER TABLE submissions ADD COLUMN time_limit_ms INTEGER
    CONSTRAINT submissions_time_limit_ms_check CHECK (time_limit_ms > 0);
ALTER TABLE submissions ADD COLUMN memory_limit_mb INTEGER
    CONSTRAINT submissions_memory_limit_mb_check CHECK (memory_limit_mb > 0);

-- migrate:down
ALTER TABLE submissions DROP COLUMN memory_limit_mb;
ALTER TABLE submissions DROP COLUMN time_limit_ms;
ALTER TABLE test_results DROP COLUMN peak_memory_kb;
-- Lossy on purpose: before this migration a program over the memory limit was killed,
-- so `mle` is the closest old outcome. Without this the old check cannot be restored.
UPDATE test_results SET outcome = 'mle' WHERE outcome = 'correct_mle';
ALTER TABLE test_results DROP CONSTRAINT test_results_outcome_check;
ALTER TABLE test_results ADD CONSTRAINT test_results_outcome_check
    CHECK (outcome IN ('passed', 'failed', 'error', 'tle', 'mle', 'ole'));
