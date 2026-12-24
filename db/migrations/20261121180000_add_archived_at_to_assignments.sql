-- migrate:up
-- FR-39 / D50: an assignment is archived, never deleted. NULL means not archived.
-- Students never see an archived assignment; its submissions stay for the evaluation.
ALTER TABLE assignments ADD COLUMN archived_at TIMESTAMPTZ;

-- Archiving closes the assignment, and it stays closed until restored. Enforced here
-- too, so neither the CLI nor a forgotten route check can open an archived one.
ALTER TABLE assignments ADD CONSTRAINT assignments_archived_is_closed
    CHECK (archived_at IS NULL OR NOT open);

-- migrate:down
ALTER TABLE assignments DROP CONSTRAINT assignments_archived_is_closed;
ALTER TABLE assignments DROP COLUMN archived_at;
