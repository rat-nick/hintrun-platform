import datetime
from dataclasses import dataclass

import psycopg
import psycopg.rows

from hintrun.db import STUDENT_CAN_SEE
from hintrun.languages import DEFAULT_LANGUAGE
from hintrun.results import JudgeResult
from hintrun.testcases import example_case, parse_test_file
from hintrun.wakeup import notify_worker

# FR-93, FR-96: the assignment's completion and hints settings are copied in the same
# statement that reads the row, so the submission records the values it was sent under,
# even if the teacher flips one a moment later. "Sent under" is the value when this
# statement started: a flip committed while the insert waits on the assignment's row
# lock is not seen, as with `a.open`.
CREATE_SUBMISSION_QUERY = f"""
    INSERT INTO submissions (
        assignment_id, student_id, code, language, editor_completion, hints_enabled
    )
    SELECT a.id, %s, %s, %s, a.editor_completion, a.hints_enabled
    FROM assignments AS a
    JOIN classes AS c ON c.id = a.class_id
    JOIN enrollments AS e ON e.class_id = c.id
    WHERE a.id = %s AND a.open AND {STUDENT_CAN_SEE} AND e.student_id = %s
    RETURNING id, editor_completion, hints_enabled
"""  # noqa: S608 - constants only; values are bound parameters


@dataclass(frozen=True)
class QueuedSubmission:
    """A submission just inserted, with what it recorded of its assignment (FR-93,
    FR-96)."""

    id: int
    editor_completion: bool
    hints_enabled: bool


def seconds_until_next_submission(
    conn: psycopg.Connection, student_id: int, cooldown_s: int
) -> int:
    """How many whole seconds the student must still wait before submitting (FR-12).

    0 means go ahead. The limit is per student across all assignments. The caller owns
    the transaction and must call this before `create_submission` in the same one: the
    lock on the student's row is held until commit, so two submits at the same moment
    take turns and the second sees the first. The window is measured with the database
    clock, the same one that stamps `created_at`.
    """
    if cooldown_s <= 0:
        return 0
    conn.execute("SELECT 1 FROM students WHERE id = %s FOR UPDATE", (student_id,))
    row = conn.execute(
        """
        SELECT CEIL(%s - EXTRACT(EPOCH FROM (NOW() - MAX(created_at))))
        FROM submissions
        WHERE student_id = %s
        """,
        (cooldown_s, student_id),
    ).fetchone()
    # MAX over no rows is NULL: the first submission is never too soon.
    if row is None or row[0] is None:
        return 0
    return max(0, int(row[0]))


def create_submission(
    conn: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    code: str,
    language: str = DEFAULT_LANGUAGE,
) -> QueuedSubmission | None:
    """Queue a new submission for an open assignment.

    Returns the new submission, or None if the assignment does not exist, is closed,
    the student may not see it (STUDENT_CAN_SEE), or the student is not enrolled. The
    caller has checked that the class allows `language` (FR-53) and owns the
    transaction; its commit wakes the worker (NFR-17).
    """
    row = conn.execute(
        CREATE_SUBMISSION_QUERY, (student_id, code, language, assignment_id, student_id)
    ).fetchone()
    if row is None:
        return None
    notify_worker(conn, "submission")
    return QueuedSubmission(
        id=int(row[0]), editor_completion=bool(row[1]), hints_enabled=bool(row[2])
    )


@dataclass(frozen=True)
class SubmissionStatus:
    status: str
    error_reason: str | None
    test_results: list[JudgeResult] | None


def get_submission_status(
    conn: psycopg.Connection, submission_id: int
) -> SubmissionStatus | None:
    """Get the status of a submission.

    Returns the status as a string, or None if the submission does not exist.
    """
    row = conn.execute(
        "SELECT status, error_reason FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    if not row:
        return None
    status, error_reason = row
    test_results = conn.execute(
        "SELECT test_name, outcome, output, duration_ms, hidden, stderr_tail, peak_memory_kb FROM test_results WHERE submission_id = %s ORDER BY id",
        (submission_id,),
    ).fetchall()
    test_results_list = (
        [JudgeResult(*r) for r in test_results] if test_results else None
    )
    return SubmissionStatus(status, error_reason, test_results_list)


@dataclass(frozen=True)
class LatestSubmission:
    """The student's newest submission for one assignment (FR-34)."""

    code: str
    created_at: datetime.datetime
    # 1 for the first submission, counted the same way as the other attempt numbers.
    attempt: int
    language: str = DEFAULT_LANGUAGE
    # The submission's id: a draft save names the newest one its page knew (FR-110).
    id: int = 0


def get_latest_submission(
    conn: psycopg.Connection, student_id: int, assignment_id: int
) -> LatestSubmission | None:
    """The student's latest submission for this assignment, or None if there is none.

    The window count runs before LIMIT, so one query gives both the newest row and the
    number of submissions, which is its attempt number.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(LatestSubmission)) as cur:
        cur.execute(
            """
            SELECT s.code, s.created_at, COUNT(*) OVER () AS attempt, s.language, s.id
            FROM submissions AS s
            WHERE s.student_id = %s AND s.assignment_id = %s
            ORDER BY s.created_at DESC, s.id DESC
            LIMIT 1
            """,
            (student_id, assignment_id),
        )
        return cur.fetchone()


@dataclass(frozen=True)
class CodeDraft:
    """The code a student was typing for one assignment, saved by the page (FR-110)."""

    code: str
    language: str
    updated_at: datetime.datetime


# FR-110: saved only while the assignment takes submissions, by the same rule as
# CREATE_SUBMISSION_QUERY, so a closed or hidden assignment never gets a draft. Nor
# does a save written before the student's newest submission (a slow request landing
# after the submit deleted the draft): the page names the newest one it knew.
SAVE_CODE_DRAFT_QUERY = f"""
    INSERT INTO code_drafts (student_id, assignment_id, language, code)
    SELECT e.student_id, a.id, %s, %s
    FROM assignments AS a
    JOIN classes AS c ON c.id = a.class_id
    JOIN enrollments AS e ON e.class_id = c.id
    WHERE a.id = %s AND a.open AND {STUDENT_CAN_SEE} AND e.student_id = %s
      AND NOT EXISTS (
          SELECT 1 FROM submissions AS s
          WHERE s.student_id = e.student_id AND s.assignment_id = a.id AND s.id > %s
      )
    ON CONFLICT (student_id, assignment_id) DO UPDATE
    SET language = EXCLUDED.language, code = EXCLUDED.code, updated_at = now()
    RETURNING updated_at
"""  # noqa: S608 - constants only; values are bound parameters


@dataclass(frozen=True)
class DraftSave:
    """What a draft save did. `newer_submission_id`: refused because the student
    submitted after the submission the saving page knew; this is the newest one."""

    saved: bool
    newer_submission_id: int | None = None


def save_code_draft(
    conn: psycopg.Connection,
    student_id: int,
    assignment_id: int,
    language: str,
    code: str,
    after_submission_id: int,
) -> DraftSave:
    """Store the student's draft for this assignment, replacing the one before.

    Nothing is stored if the assignment is closed, hidden from the student, the student
    is not enrolled, or they submitted after `after_submission_id` (0: none yet); the
    last case names that newer submission. The caller owns the transaction.

    The student's row is locked first, as a submit locks it (`delete_code_draft`): a
    save and a submit take turns, so a save never lands between a submit's delete and
    its commit, and the insert below sees any submission committed before it.
    """
    conn.execute("SELECT 1 FROM students WHERE id = %s FOR UPDATE", (student_id,))
    row = conn.execute(
        SAVE_CODE_DRAFT_QUERY,
        (language, code, assignment_id, student_id, after_submission_id),
    ).fetchone()
    if row is not None:
        return DraftSave(saved=True)
    newest = conn.execute(
        "SELECT max(id) FROM submissions WHERE student_id = %s AND assignment_id = %s",
        (student_id, assignment_id),
    ).fetchone()
    newest_id = newest[0] if newest is not None else None
    if newest_id is not None and int(newest_id) > after_submission_id:
        return DraftSave(saved=False, newer_submission_id=int(newest_id))
    return DraftSave(saved=False)


def get_code_draft(
    conn: psycopg.Connection, student_id: int, assignment_id: int
) -> CodeDraft | None:
    """The student's own draft for this assignment, or None."""
    with conn.cursor(row_factory=psycopg.rows.class_row(CodeDraft)) as cur:
        cur.execute(
            """
            SELECT code, language, updated_at FROM code_drafts
            WHERE student_id = %s AND assignment_id = %s
            """,
            (student_id, assignment_id),
        )
        return cur.fetchone()


def delete_code_draft(
    conn: psycopg.Connection, student_id: int, assignment_id: int
) -> None:
    """Drop the draft once its code was submitted (FR-110). The caller commits.

    Locks the student's row (also when the submit cooldown, which locks it too, is
    off), so a concurrent `save_code_draft` waits for the submit's commit."""
    conn.execute("SELECT 1 FROM students WHERE id = %s FOR UPDATE", (student_id,))
    conn.execute(
        "DELETE FROM code_drafts WHERE student_id = %s AND assignment_id = %s",
        (student_id, assignment_id),
    )


@dataclass(frozen=True)
class AttemptRow:
    """One line of the student's attempt history (FR-36)."""

    submission_id: int
    created_at: datetime.datetime
    status: str
    # Counts over all test results, hidden cases included (as on S-4 and S-6). None
    # while the attempt has no results (not checked yet, or the check failed).
    tests_passed: int | None
    tests_total: int | None
    # True only for a hint that passed the leak check. A rejected or failed hint is the
    # same as no hint here, so the page cannot reveal that one was rejected (FR-16).
    hint_shown: bool
    # Same numbering as get_submission_summary: (created_at, id), 1 = first.
    attempt: int
    language: str = DEFAULT_LANGUAGE


def get_attempts(
    conn: psycopg.Connection, student_id: int, assignment_id: int
) -> list[AttemptRow]:
    """The student's own submissions for one assignment, newest first, in one query.

    The caller checks that the student may see the assignment. Only rows of this
    student are read, so another student's work cannot appear.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(AttemptRow)) as cur:
        cur.execute(
            """
            SELECT
                s.id AS submission_id,
                s.created_at,
                s.status,
                CASE WHEN r.total > 0 THEN r.passed END AS tests_passed,
                CASE WHEN r.total > 0 THEN r.total END AS tests_total,
                EXISTS (
                    SELECT 1 FROM hints AS h
                    WHERE h.submission_id = s.id
                      AND h.leak_check_passed AND h.error_reason IS NULL
                ) AS hint_shown,
                ROW_NUMBER() OVER (ORDER BY s.created_at, s.id) AS attempt,
                s.language
            FROM submissions AS s
            LEFT JOIN LATERAL (
                SELECT COUNT(*) FILTER (WHERE t.outcome = 'passed') AS passed,
                       COUNT(*) AS total
                FROM test_results AS t WHERE t.submission_id = s.id
            ) AS r ON TRUE
            WHERE s.student_id = %s AND s.assignment_id = %s
            ORDER BY s.created_at DESC, s.id DESC
            """,
            (student_id, assignment_id),
        )
        return cur.fetchall()


@dataclass(frozen=True)
class ExampleCase:
    """The one test case a student may see before submitting (FR-31)."""

    name: str
    input: str
    expected_output: str


def get_example_case(
    conn: psycopg.Connection, assignment_id: int
) -> ExampleCase | None:
    """The first visible test case in file order, or None if all are hidden.

    Hidden cases are never copied into the result, so they cannot reach a template.
    A test file that does not parse gives no example: the page must still open.
    """
    row = conn.execute(
        "SELECT test_file FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    if row is None:
        return None
    try:
        case = example_case(parse_test_file(row[0]))
    except ValueError:
        return None
    if case is None:
        return None
    return ExampleCase(case.name, case.input, case.expected_output)


@dataclass(frozen=True)
class SubmissionSummary:
    """One of the student's own submissions: its assignment, code and attempt number."""

    assignment_id: int
    assignment_title: str
    code: str
    created_at: datetime.datetime
    # Counted like every other attempt number: the student's submissions for this
    # assignment ordered by (created_at, id).
    attempt: int
    # FR-96: the assignment's hints setting now, which decides whether a hint can be
    # asked for; not the value the submission recorded when it was sent.
    assignment_hints_enabled: bool
    # The limits this submission was run with (FR-42), not the assignment's current
    # ones; None for submissions from before they were stored.
    time_limit_ms: int | None = None
    memory_limit_mb: int | None = None
    language: str = DEFAULT_LANGUAGE


def get_submission_summary(
    conn: psycopg.Connection, student_id: int, submission_id: int
) -> SubmissionSummary | None:
    """Get the assignment of a submission, if this student made the submission.

    Returns None if the submission does not exist, belongs to someone else, is in an
    inactive class (FR-4), or its assignment is archived (FR-39). They all look the
    same on purpose. Every student route that reads a submission goes through this.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(SubmissionSummary)) as cur:
        cur.execute(
            f"""
            SELECT s.assignment_id, a.title AS assignment_title, s.code, s.created_at,
                   (SELECT COUNT(*) FROM submissions AS o
                    WHERE o.student_id = s.student_id
                      AND o.assignment_id = s.assignment_id
                      AND (o.created_at, o.id) <= (s.created_at, s.id)) AS attempt,
                   s.time_limit_ms, s.memory_limit_mb, s.language,
                   a.hints_enabled AS assignment_hints_enabled
            FROM submissions AS s
            JOIN assignments AS a ON a.id = s.assignment_id
            JOIN classes AS c ON c.id = a.class_id
            WHERE s.id = %s AND s.student_id = %s AND {STUDENT_CAN_SEE}
            """,  # noqa: S608 - constants only; values are bound parameters
            (submission_id, student_id),
        )
        return cur.fetchone()
