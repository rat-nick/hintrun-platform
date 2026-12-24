-- migrate:up
-- FR-87 (ticket 080): which failing test the student chose when asking for a hint.
-- hint_test is the real name of a visible failing test; hint_hidden means "hidden tests"
-- as one choice. At most one of them. Existing rows: null and false, no choice, which is
-- what every request so far was.
ALTER TABLE submissions ADD COLUMN hint_test text;
ALTER TABLE submissions ADD COLUMN hint_hidden boolean NOT NULL DEFAULT false;
ALTER TABLE submissions ADD CONSTRAINT submissions_hint_choice_one
    CHECK (NOT (hint_test IS NOT NULL AND hint_hidden));

-- migrate:down
ALTER TABLE submissions DROP CONSTRAINT submissions_hint_choice_one;
ALTER TABLE submissions DROP COLUMN hint_hidden;
ALTER TABLE submissions DROP COLUMN hint_test;
