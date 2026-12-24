-- migrate:up
-- FR-108 (ticket 184): when the assignment was first opened for students. NULL means it
-- never was, and students do not see it, closed or not (STUDENT_CAN_SEE in db.py); once
-- set it never changes, so closing it later keeps it visible. set_assignment_open sets it.
ALTER TABLE assignments ADD COLUMN first_opened_at timestamptz;

-- Backfill. No history of `open` exists, so an assignment counts as opened once when it
-- is open now or some student has work on it (a submission or a saved code draft). The
-- time is that of the earliest such work; an open one without any gets the time of this
-- migration. Every other closed assignment stays NULL and is hidden from students: one
-- opened in the past with no work on it cannot be told apart from one never opened.
UPDATE assignments AS a
SET first_opened_at = COALESCE(
    LEAST(
        (SELECT MIN(s.created_at) FROM submissions AS s WHERE s.assignment_id = a.id),
        (SELECT MIN(d.updated_at) FROM code_drafts AS d WHERE d.assignment_id = a.id)
    ),
    NOW()
)
WHERE a.open
   OR EXISTS (SELECT 1 FROM submissions AS s WHERE s.assignment_id = a.id)
   OR EXISTS (SELECT 1 FROM code_drafts AS d WHERE d.assignment_id = a.id);

-- migrate:down
-- Loses only the opening times; closed assignments then show to students again as before.
ALTER TABLE assignments DROP COLUMN first_opened_at;
