-- migrate:up
-- FR-103 (ticket 133): the day of the lesson an assignment belongs to ("Datum časa"),
-- which the Napredak grid opens on. The app sets it the first time the teacher opens
-- the assignment for students; the teacher can change or clear it. NULL means no date.
ALTER TABLE assignments ADD COLUMN lesson_date date;

-- Backfill. No history of `open` exists, so an assignment that is open or has a
-- submission gets the day of its first submission, else the day it was created.
-- Never-opened assignments with no submission stay NULL and get today when opened.
-- The day is counted in the school's timezone, the value of llm.budget_timezone in
-- config.toml when this ran (a migration cannot read the config; a test checks they
-- match, so the two cannot drift apart unnoticed).
UPDATE assignments AS a
SET lesson_date = (
    COALESCE(
        (SELECT MIN(s.created_at) FROM submissions AS s WHERE s.assignment_id = a.id),
        a.created_at
    ) AT TIME ZONE 'Europe/Belgrade'
)::date
WHERE a.open
   OR EXISTS (SELECT 1 FROM submissions AS s WHERE s.assignment_id = a.id);

-- migrate:down
-- Loses only the lesson dates; nothing else reads them yet.
ALTER TABLE assignments DROP COLUMN lesson_date;
