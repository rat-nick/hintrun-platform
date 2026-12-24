-- migrate:up
-- FR-93 (ticket 106): the teacher turns word completion on per assignment; off for
-- every existing assignment. Each submission records the setting as it was when the
-- submission was inserted; existing submissions stay null, meaning "before FR-93"
-- (unknown), not "off".
ALTER TABLE assignments ADD COLUMN editor_completion boolean NOT NULL DEFAULT false;
ALTER TABLE submissions ADD COLUMN editor_completion boolean;

-- migrate:down
-- Destroys what each submission recorded (evaluation data, section 7): back up first.
ALTER TABLE submissions DROP COLUMN editor_completion;
ALTER TABLE assignments DROP COLUMN editor_completion;
