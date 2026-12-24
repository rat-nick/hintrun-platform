-- migrate:up
-- FR-106 (ticket 137): the course's Predaje tab lists the submissions to the course's
-- assignments newest first, paged by the keyset (created_at, id). This index serves that
-- order per assignment. Plain CREATE INDEX, not CONCURRENTLY: dbmate runs a migration in
-- a transaction, and one school's submissions build in well under a second.
CREATE INDEX idx_submissions_assignment_created_id
    ON submissions (assignment_id, created_at DESC, id DESC);

-- migrate:down
DROP INDEX idx_submissions_assignment_created_id;
