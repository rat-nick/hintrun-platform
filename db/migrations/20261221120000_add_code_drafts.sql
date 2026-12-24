-- migrate:up
-- FR-110 (ticket 147): the code a student is typing, saved on the server so it follows
-- them to any PC; never in browser storage, because school PCs are shared. One draft per
-- student and assignment, overwritten, no history. Not shown to teachers, not exported.
-- The code limit is the submissions' one (submissions.max_code_chars in config.toml).
CREATE TABLE code_drafts (
    student_id bigint NOT NULL REFERENCES students (id) ON DELETE CASCADE,
    assignment_id bigint NOT NULL REFERENCES assignments (id) ON DELETE CASCADE,
    language text NOT NULL,
    code text NOT NULL CONSTRAINT code_drafts_code_check CHECK (length(code) <= 20000),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (student_id, assignment_id)
);

-- migrate:down
-- Loses only unsent drafts; every page falls back to the latest submission's code.
DROP TABLE code_drafts;
