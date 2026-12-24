-- migrate:up
-- FR-112 (ticket 156): a roster file that passed every check is held here between the
-- preview and the import, so the teacher uploads it once. Only password hashes are kept,
-- never the passwords themselves, and only for rows that will create an account. One
-- record per preview; the import deletes it. Expired records are deleted by the next
-- upload, by opening or importing any preview, and by the worker's main loop about
-- once a minute (worker.preview_sweep_interval_s), so they never wait for the next
-- roster import. rows is a list of {line, username, firstname, lastname, password_hash,
-- action}; class_ids are the courses chosen on the form, checked again at import.
CREATE TABLE roster_import_previews (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    staff_id bigint NOT NULL REFERENCES teachers (id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    file_name text NOT NULL,
    delimiter text NOT NULL,
    class_ids bigint[] NOT NULL,
    rows jsonb NOT NULL
);

-- migrate:down
-- Loses only previews not yet imported; the teacher uploads the file again.
DROP TABLE roster_import_previews;
