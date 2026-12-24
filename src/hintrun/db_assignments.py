import datetime
from dataclasses import dataclass, field

import psycopg
import psycopg.rows

from hintrun.db import STUDENT_CAN_SEE
from hintrun.languages import DEFAULT_LANGUAGE
from hintrun.reference_checks import queue_reference_check


@dataclass(frozen=True)
class Assignment:
    """An assignment row from the database."""

    test_file: str
    time_limit_ms: int
    memory_limit_mb: int


def get_assignment(conn: psycopg.Connection, assignment_id: int) -> Assignment | None:
    """Get an assignment from the database.

    Returns the assignment row as a Assignment instance, or None if the assignment does not exist
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(Assignment)) as cur:
        cur.execute(
            "SELECT test_file, time_limit_ms, memory_limit_mb FROM assignments WHERE id = %s",
            (assignment_id,),
        )
        row = cur.fetchone()
        return row


@dataclass(frozen=True)
class AssignmentWithSubmissionStatus:
    """An assignment row from the database."""

    id: int
    title: str
    open: bool
    submission_id: int | None = None
    submission_status: str | None = None
    submission_error_reason: str | None = None
    # Counts over all test results of the latest attempt, hidden cases included (as in
    # S-6). None while the attempt has no results (not checked yet, or failed).
    tests_passed: int | None = None
    tests_total: int | None = None


def get_assignments_for_class(
    conn: psycopg.Connection, class_id: int, student_id: int
) -> list[AssignmentWithSubmissionStatus]:
    """Get assignments for a class, including submission status for a student.

    Only what the student may see (STUDENT_CAN_SEE): no archived assignments, and
    nothing of an inactive class.
    """
    rows = conn.execute(
        f"""
        SELECT 
            a.id, 
            a.title, 
            a.open,
            s.id AS submission_id,
            s.status AS submission_status,
            s.error_reason AS submission_error_reason,
            s.tests_passed,
            s.tests_total
        FROM assignments AS a
        JOIN classes AS c ON c.id = a.class_id
        LEFT JOIN LATERAL (
            SELECT
                s.id, s.status, s.error_reason,
                (SELECT COUNT(*) FILTER (WHERE t.outcome = 'passed')
                   FROM test_results AS t WHERE t.submission_id = s.id) AS tests_passed,
                (SELECT COUNT(*)
                   FROM test_results AS t WHERE t.submission_id = s.id) AS tests_total
            FROM submissions AS s
            WHERE a.id = s.assignment_id AND s.student_id = %s
            ORDER BY s.created_at DESC, s.id DESC
            LIMIT 1 
        ) AS s ON TRUE
        WHERE a.class_id = %s AND {STUDENT_CAN_SEE}
        ORDER BY a.id
        """,  # noqa: S608 - constants only; values are bound parameters
        (student_id, class_id),
    ).fetchall()
    return [
        AssignmentWithSubmissionStatus(
            id=row[0],
            title=row[1],
            open=row[2],
            submission_id=row[3],
            submission_status=row[4],
            submission_error_reason=row[5],
            tests_passed=row[6] if row[7] else None,
            tests_total=row[7] or None,
        )
        for row in rows
    ]


@dataclass(frozen=True)
class AssignmentRecord:
    """A full assignment row, as returned by insert_assignment.

    Separate from Assignment, which is the worker's narrow view of a row.
    """

    id: int
    class_id: int
    title: str
    description: str
    test_file: str
    reference_solution: str | None
    time_limit_ms: int
    memory_limit_mb: int
    reference_language: str
    editor_completion: bool
    hints_enabled: bool


def insert_assignment(
    conn: psycopg.Connection,
    class_id: int,
    title: str,
    description: str,
    reference_solution: str | None,
    test_file: str,
    time_limit_ms: int,
    memory_limit_mb: int,
    reference_language: str = DEFAULT_LANGUAGE,
    *,
    editor_completion: bool = True,
    hints_enabled: bool = True,
    lesson_date: datetime.date | None = None,
) -> AssignmentRecord:
    """Create a new assignment in this class.

    Returns the stored row. reference_solution may be None. The assignment starts
    closed (the column default). With a reference solution, its check is queued in
    the same transaction (FR-82). The caller owns the transaction and decides whether
    to commit. Completion and hints are on unless the teacher turned them off (FR-93,
    FR-96: product rules, not settings); the CLI and the seed never turn them off.
    `lesson_date` is one the teacher typed on the form (FR-103); without one, the
    first opening sets it.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(AssignmentRecord)) as cur:
        cur.execute(
            """
            INSERT INTO assignments (class_id, title, description, test_file, reference_solution, time_limit_ms, memory_limit_mb, reference_language, editor_completion, hints_enabled, lesson_date)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id, class_id, title, description, test_file, reference_solution, time_limit_ms, memory_limit_mb, reference_language, editor_completion, hints_enabled
            """,
            (
                class_id,
                title,
                description,
                test_file,
                reference_solution,
                time_limit_ms,
                memory_limit_mb,
                reference_language,
                editor_completion,
                hints_enabled,
                lesson_date,
            ),
        )
        row = cur.fetchone()
        if row is None:
            raise RuntimeError("Failed to insert assignment into the database")
    queue_reference_check(conn, row.id)
    return row


def set_assignment_open(
    conn: psycopg.Connection, assignment_id: int, is_open: bool, today: datetime.date
) -> bool:
    """Open or close an assignment for submissions.

    Opening an assignment without a lesson date gives it `today` (FR-103: the school's
    day, config.school_today), also one that is already open; a date it already has is
    kept, so reopening never moves it. The first opening also sets first_opened_at
    (FR-108: from then on students see it, also when closed); closing and reopening
    never change it. Returns False if no assignment has this ID, or when opening one
    that is archived: it stays closed until restored (FR-39). Setting the state it
    already has is not an error. The caller owns the transaction and decides whether
    to commit.
    """
    cursor = conn.execute(
        """
        UPDATE assignments
        SET open = %(open)s,
            lesson_date = CASE
                WHEN %(open)s THEN COALESCE(lesson_date, %(today)s)
                ELSE lesson_date
            END,
            -- `open` here is the value before this update: closing a row that is open
            -- but was never stamped (opened by the old app during a deploy, or by SQL)
            -- stamps it, so its students keep seeing it under Zatvoreni.
            first_opened_at = CASE
                WHEN %(open)s OR open THEN COALESCE(first_opened_at, NOW())
                ELSE first_opened_at
            END
        WHERE id = %(id)s AND (archived_at IS NULL OR NOT %(open)s)
        """,
        {"open": is_open, "id": assignment_id, "today": today},
    )
    return cursor.rowcount == 1


@dataclass(frozen=True)
class AssignmentPage:
    """What a student sees on an assignment page."""

    id: int
    class_id: int
    class_name: str
    teacher_name: str
    title: str
    description: str
    open: bool
    time_limit_ms: int
    memory_limit_mb: int
    # FR-52: the class's allowed languages as stored; empty means all.
    class_languages: list[str] = field(default_factory=list)
    # FR-93: whether the student editor offers word completion on this assignment.
    editor_completion: bool = False


def get_assignment_for_student(
    conn: psycopg.Connection, assignment_id: int, student_id: int
) -> AssignmentPage | None:
    """Get an assignment as this student may see it.

    Returns None if the assignment does not exist, the student is not enrolled in its
    class, the class is inactive (FR-4), or the assignment is archived (FR-39). They
    all look the same on purpose: a student must not learn that the id exists. Never
    selects the test file or the reference solution.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(AssignmentPage)) as cur:
        cur.execute(
            f"""
            SELECT a.id, a.class_id, c.name AS class_name, t.name AS teacher_name,
                   a.title, a.description, a.open, a.time_limit_ms, a.memory_limit_mb,
                   c.languages AS class_languages, a.editor_completion
            FROM assignments AS a
            JOIN enrollments AS e ON e.class_id = a.class_id AND e.student_id = %s
            JOIN classes AS c ON c.id = a.class_id
            JOIN teachers AS t ON t.id = c.teacher_id
            WHERE a.id = %s AND {STUDENT_CAN_SEE}
            """,  # noqa: S608 - constants only; values are bound parameters
            (student_id, assignment_id),
        )
        return cur.fetchone()
