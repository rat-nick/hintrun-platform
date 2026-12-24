-- migrate:up
-- FR-96 (ticket 111): the teacher turns hints off per assignment; on for every existing
-- assignment, so nothing changes for classes already running. Each submission records
-- the setting as it was when the submission was inserted; existing submissions stay
-- null, meaning "before FR-96" (unknown), not "off".
ALTER TABLE assignments ADD COLUMN hints_enabled boolean NOT NULL DEFAULT true;
ALTER TABLE submissions ADD COLUMN hints_enabled boolean;
-- FR-93 (his decision, 2026-12-12): a new assignment starts with word completion on.
-- Only the default changes; existing assignments keep what they have.
ALTER TABLE assignments ALTER COLUMN editor_completion SET DEFAULT true;

-- migrate:down
-- Destroys what each submission recorded (evaluation data, section 7): back up first.
ALTER TABLE assignments ALTER COLUMN editor_completion SET DEFAULT false;
ALTER TABLE submissions DROP COLUMN hints_enabled;
ALTER TABLE assignments DROP COLUMN hints_enabled;
