"""What the two checks of the assignment form leave behind (FR-117, ticket 180).

Kept apart from `checks` because `tests_review` needs `own_check_disagrees` to block
"Generiši testove", and `checks` needs `tests_review` for money: no import cycle.
"""

import psycopg

# The `action` of the change kept when the teacher adds text from a check (FR-118).
CLARITY_ADDED = "clarity_added"
OWN_CHECK_ADDED = "own_check_added"


def own_check_disagrees(conn: psycopg.Connection, assignment_id: int) -> bool:
    """Whether the assignment's newest finished "own_check" run found a disagreement
    that is still open: tests are not generated then (FR-117). It ends when a later run
    agrees (it becomes the newest) or when the teacher applied that run's "Dopuni
    tekst" (a change in force that names the run). A failed run says nothing, so it
    leaves the earlier one standing."""
    row = conn.execute(
        "SELECT id, coalesce((result->>'differing')::int, 0) FROM assignment_ai_runs "
        "WHERE assignment_id = %s AND action = 'own_check' AND status = 'done' "
        "ORDER BY id DESC LIMIT 1",
        (assignment_id,),
    ).fetchone()
    if row is None or row[1] <= 0:
        return False
    clarified = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM assignment_changes WHERE assignment_id = %s "
        "AND run_id = %s AND action = %s AND undone_at IS NULL)",
        (assignment_id, row[0], OWN_CHECK_ADDED),
    ).fetchone()
    return not (clarified and clarified[0])
