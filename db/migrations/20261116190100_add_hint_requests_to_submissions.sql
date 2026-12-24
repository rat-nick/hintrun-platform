-- migrate:up
-- A hint is generated only when the student asks for it (D47). The request lives on the
-- submission: one hint per submission already (hints.submission_id is unique).
ALTER TABLE submissions ADD COLUMN hint_requested_at TIMESTAMPTZ;
-- Lease for the hint thread working on the request, like locked_until for jobs.
ALTER TABLE submissions ADD COLUMN hint_locked_until TIMESTAMPTZ;
-- Only a checked submission can ask for a hint.
ALTER TABLE submissions ADD CONSTRAINT submissions_hint_request_after_finish
    CHECK (hint_requested_at IS NULL OR finished_at IS NOT NULL);

-- The daily limit counts a student's requests since the school's midnight.
CREATE INDEX idx_submissions_student_hint_requested
    ON submissions (student_id, hint_requested_at)
    WHERE hint_requested_at IS NOT NULL;

-- migrate:down
DROP INDEX idx_submissions_student_hint_requested;
ALTER TABLE submissions DROP CONSTRAINT submissions_hint_request_after_finish;
ALTER TABLE submissions DROP COLUMN hint_locked_until;
ALTER TABLE submissions DROP COLUMN hint_requested_at;
