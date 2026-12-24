-- migrate:up
-- FR-55 (ticket 031): a program that does not build (assemble or link) gets its own
-- outcome on every test. No existing row changes: before this only Python ran, which
-- has no build.
ALTER TABLE test_results DROP CONSTRAINT test_results_outcome_check;
ALTER TABLE test_results ADD CONSTRAINT test_results_outcome_check
    CHECK (outcome IN (
        'passed', 'failed', 'error', 'tle', 'mle', 'correct_mle', 'ole', 'compile_error'
    ));

-- migrate:down
-- Lossy on purpose: before this migration a failed build was judged `error`, so that is
-- the closest old outcome. Without this the old check cannot be restored.
UPDATE test_results SET outcome = 'error' WHERE outcome = 'compile_error';
ALTER TABLE test_results DROP CONSTRAINT test_results_outcome_check;
ALTER TABLE test_results ADD CONSTRAINT test_results_outcome_check
    CHECK (outcome IN ('passed', 'failed', 'error', 'tle', 'mle', 'correct_mle', 'ole'));
