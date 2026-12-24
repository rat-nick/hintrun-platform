-- migrate:up
-- FR-64 (ticket 042): a teacher's own, better version of a model hint. One per hint and
-- teacher; editing it updates the row. Never shown to students. A new table only: no
-- existing row changes. The route refuses an empty text and one longer than
-- hints.teacher_hint_max_chars (config.toml), so changing the limit needs no migration.
CREATE TABLE teacher_hints (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hint_id bigint NOT NULL REFERENCES hints (id),
    teacher_id bigint NOT NULL REFERENCES teachers (id),
    text text NOT NULL,
    created_at timestamp with time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamp with time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (hint_id, teacher_id)
);

-- migrate:down
DROP TABLE teacher_hints;
