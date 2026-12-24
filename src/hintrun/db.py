import os

import psycopg
import psycopg.rows


def connect() -> psycopg.Connection:
    DATABASE_URL = os.environ.get("DATABASE_URL")
    if DATABASE_URL is None:
        raise RuntimeError("DATABASE_URL environment variable is not set")

    return psycopg.connect(DATABASE_URL)


# What a student may see of an enrolled class, as one rule for every student query: the
# class is active (FR-4) and the assignment is not archived (FR-39). Anything else looks
# like an id that does not exist. Needs the aliases `a` (assignments) and `c` (classes).
# FR-114: an assignment still being written (no text, or the empty test file of a first
# save) is not shown either, open or not. The two empty files are testcases.EMPTY_*_FILE.
# FR-108 (ticket 184): nor is one never opened for students. An open one is visible
# however it got opened; a closed one only if it was opened once (first_opened_at, set by
# set_assignment_open and never cleared), so closing keeps it visible under Zatvoreni.
STUDENT_CAN_SEE = (
    "(c.active AND a.archived_at IS NULL AND btrim(a.description) <> ''"
    " AND a.test_file NOT IN ('cases: []\n', E'kind: http\\ndatabase: \\'\\'\\ncases: []\\n')"
    " AND (a.open OR a.first_opened_at IS NOT NULL))"
)


def attempt_all_passed_sql(alias: str) -> str:
    """SQL for "solved" for a submission row named `alias`: finished, with at least one
    result and none that is not passed. Shared by the hint request check, the worker's
    claim, the admin's unanswered-requests count and the teacher pages (ALL_PASSED).
    `alias` is a constant of the calling query, never user input."""
    return f"""{alias}.status = 'done'
      AND EXISTS (SELECT 1 FROM test_results AS t WHERE t.submission_id = {alias}.id)
      AND NOT EXISTS (
          SELECT 1 FROM test_results AS t
          WHERE t.submission_id = {alias}.id AND t.outcome <> 'passed'
      )"""  # noqa: S608 - constants only; values are bound parameters
