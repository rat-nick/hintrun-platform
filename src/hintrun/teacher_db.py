"""Queries for the teacher pages (FR-1, FR-2c, FR-5, FR-6, FR-24 to FR-26).

Access rule (D40): a teacher sees the classes they own; the admin sees every class.
Every query that takes `teacher_id` and `is_admin` applies that rule in SQL, so a route
cannot forget it. A row the teacher may not see comes back as None, the same as a row
that does not exist, and the route answers 404 for both.
"""

import datetime
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal

import psycopg
import psycopg.rows
from psycopg import sql

from hintrun.db import attempt_all_passed_sql
from hintrun.languages import DEFAULT_LANGUAGE
from hintrun.list_params import (
    ListParams,
    ListSpec,
    SortOption,
    one_of,
    page_count,
    parse_date,
    parse_positive_int,
)
from hintrun.progress_state import (
    CellState,
    CheckedAttempt,
    EarlierSummary,
    ProgressRail,
    build_rail,
    cell_state,
    earlier_summary,
)
from hintrun.reference_checks import queue_reference_check

# Reused in every query below. Named parameters, so one dict serves the whole query.
CAN_SEE_CLASS = "(%(is_admin)s OR c.teacher_id = %(teacher_id)s)"

# --- shared per-attempt SQL --------------------------------------------------------------
# One definition of an attempt (number, passed/total, hint state), used by the student
# progress query, list_attempts and the submission list, so the pages cannot disagree.

# FR-37 "solved", for the CTE below, whose alias is `a`.
ALL_PASSED = sql.SQL(attempt_all_passed_sql("a"))

# "shown" | "rejected" | "failed" from the hints row (a failed call first, then the
# leak check), "requested" when the student asked but there is no hints row (skipped
# at the cost cap, expired, or still waiting), NULL when they never asked.
HINT_STATE = sql.SQL(
    """
    COALESCE(
        (SELECT CASE
                    WHEN h.error_reason IS NOT NULL THEN 'failed'
                    WHEN h.leak_check_passed THEN 'shown'
                    ELSE 'rejected'
                END
         FROM hints AS h WHERE h.submission_id = s.id LIMIT 1),
        CASE WHEN s.hint_requested_at IS NOT NULL THEN 'requested' END
    )
    """
)

_ATTEMPTS_TEMPLATE = """
    WITH a AS (
        SELECT
            s.id, s.student_id, s.assignment_id, s.status, s.created_at, s.language,
            ROW_NUMBER() OVER (
                PARTITION BY s.assignment_id, s.student_id ORDER BY s.created_at, s.id
            ) AS number,
            (SELECT COUNT(*) FROM test_results AS t
             WHERE t.submission_id = s.id AND t.outcome = 'passed') AS passed,
            (SELECT COUNT(*) FROM test_results AS t
             WHERE t.submission_id = s.id) AS total,
            {hint_state} AS hint_state
        FROM submissions AS s
        WHERE {which_assignments}{only_student}
    )
    """


_ONE_ASSIGNMENT = sql.SQL("s.assignment_id = %(assignment_id)s")
# The not archived assignments of the class `%(class_id)s` (the class page grid).
_CLASS_ASSIGNMENTS = sql.SQL(
    """s.assignment_id IN (
        SELECT id FROM assignments WHERE class_id = %(class_id)s AND archived_at IS NULL
    )"""
)


def attempts_cte(only_student: bool = False, whole_class: bool = False) -> sql.Composed:
    """`WITH a AS (...)`: every attempt of the assignment `%(assignment_id)s`, or with
    `whole_class` of every not archived assignment of `%(class_id)s`. With
    `only_student`, only that `%(student_id)s`; the attempt number is per student and
    assignment, so filtering before the window changes nothing."""
    only = (
        sql.SQL(" AND s.student_id = %(student_id)s") if only_student else sql.SQL("")
    )
    return sql.SQL(_ATTEMPTS_TEMPLATE).format(
        hint_state=HINT_STATE,
        only_student=only,
        which_assignments=_CLASS_ASSIGNMENTS if whole_class else _ONE_ASSIGNMENT,
    )


@dataclass(frozen=True)
class StaffMember:
    """The logged-in teacher, loaded on every teacher request.

    is_admin is read from the database each time, not from the session, so removing
    the flag takes effect on the next request.
    """

    id: int
    name: str = field(repr=False)
    is_admin: bool


def get_staff_member(conn: psycopg.Connection, teacher_id: int) -> StaffMember | None:
    with conn.cursor(row_factory=psycopg.rows.class_row(StaffMember)) as cur:
        cur.execute(
            "SELECT id, name, is_admin FROM teachers WHERE id = %s", (teacher_id,)
        )
        return cur.fetchone()


# --- classes ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TeacherClass:
    id: int
    name: str
    class_code: str
    active: bool
    teacher_name: str
    student_count: int
    assignment_count: int  # archived ones included: they still exist (D50)
    # FR-85: the language the class's students see, "sr" or "en".
    ui_language: str
    # Only get_class fills these (the class page head); the class list leaves them None.
    open_count: int | None = None
    archived_count: int | None = None
    # FR-52: the allowed languages as stored; empty means every configured language.
    languages: list[str] = field(default_factory=list)


CLASS_COLUMNS = """
    c.id, c.name, c.class_code, c.active, t.name AS teacher_name, c.languages,
    c.ui_language,
    (SELECT COUNT(*) FROM enrollments AS e WHERE e.class_id = c.id) AS student_count,
    ac.*
"""

# One pass over the class's assignments per class. The list needs only the total.
_LIST_ASSIGNMENT_COUNTS = """
    CROSS JOIN LATERAL (
        SELECT COUNT(*) AS assignment_count
        FROM assignments AS a WHERE a.class_id = c.id
    ) AS ac
"""
_PAGE_ASSIGNMENT_COUNTS = """
    CROSS JOIN LATERAL (
        SELECT COUNT(*) AS assignment_count,
               COUNT(*) FILTER (WHERE a.open) AS open_count,
               COUNT(*) FILTER (WHERE a.archived_at IS NOT NULL) AS archived_count
        FROM assignments AS a WHERE a.class_id = c.id
    ) AS ac
"""


def list_classes(
    conn: psycopg.Connection, teacher_id: int, is_admin: bool
) -> list[TeacherClass]:
    """Classes this teacher may see, newest first."""
    with conn.cursor(row_factory=psycopg.rows.class_row(TeacherClass)) as cur:
        cur.execute(
            f"""
            SELECT {CLASS_COLUMNS}
            FROM classes AS c
            JOIN teachers AS t ON t.id = c.teacher_id
            {_LIST_ASSIGNMENT_COUNTS}
            WHERE {CAN_SEE_CLASS}
            ORDER BY c.created_at DESC, c.id DESC
            """,  # noqa: S608 - constants only; values are bound parameters
            {"teacher_id": teacher_id, "is_admin": is_admin},
        )
        return cur.fetchall()


def get_class(
    conn: psycopg.Connection, class_id: int, teacher_id: int, is_admin: bool
) -> TeacherClass | None:
    with conn.cursor(row_factory=psycopg.rows.class_row(TeacherClass)) as cur:
        cur.execute(
            f"""
            SELECT {CLASS_COLUMNS}
            FROM classes AS c
            JOIN teachers AS t ON t.id = c.teacher_id
            {_PAGE_ASSIGNMENT_COUNTS}
            WHERE c.id = %(class_id)s AND {CAN_SEE_CLASS}
            """,  # noqa: S608 - constants only; values are bound parameters
            {"class_id": class_id, "teacher_id": teacher_id, "is_admin": is_admin},
        )
        return cur.fetchone()


@dataclass(frozen=True)
class ClassAssignment:
    id: int
    title: str
    open: bool
    archived: bool
    created_at: datetime.datetime
    submission_count: int
    student_count: int  # students who submitted at least once


# FR-46: the class page's assignment list. No "state" filter means open and closed,
# that is everything not archived (an archived assignment is always closed).
CLASS_ASSIGNMENT_LIST_SPEC = ListSpec(
    sorts={
        "created": SortOption((sql.SQL("a.created_at"),), "asc"),
        "title": SortOption((sql.SQL("lower(a.title)"),), "asc"),
        "submissions": SortOption((sql.SQL("COUNT(s.id)"),), "desc"),
    },
    default_sort="created",
    default_direction="asc",
    filters={"state": one_of("open", "closed", "archived")},
)

# Fixed conditions per filter value; the value itself never reaches the SQL text.
_ASSIGNMENT_STATE_CONDITIONS = {
    None: sql.SQL("a.archived_at IS NULL"),
    "open": sql.SQL("a.archived_at IS NULL AND a.open"),
    "closed": sql.SQL("a.archived_at IS NULL AND NOT a.open"),
    "archived": sql.SQL("a.archived_at IS NOT NULL"),
}


def list_class_assignments(
    conn: psycopg.Connection,
    class_id: int,
    params: ListParams,
    teacher_id: int,
    is_admin: bool,
) -> list[ClassAssignment]:
    """Assignments of a class, filtered and sorted as `params` asks (FR-46). The access
    rule is in the SQL too (D40), not only in the route's earlier check."""
    query = sql.SQL(
        """
        SELECT
            a.id, a.title, a.open, a.archived_at IS NOT NULL AS archived,
            a.created_at,
            COUNT(s.id) AS submission_count,
            COUNT(DISTINCT s.student_id) AS student_count
        FROM assignments AS a
        JOIN classes AS c ON c.id = a.class_id
        LEFT JOIN submissions AS s ON s.assignment_id = a.id
        WHERE a.class_id = %(class_id)s AND {can_see} AND {state}
        GROUP BY a.id
        {order}
        """
    ).format(
        can_see=sql.SQL(CAN_SEE_CLASS),
        state=_ASSIGNMENT_STATE_CONDITIONS[params.filters.get("state")],
        order=params.order_by(sql.SQL("a.id")),
    )
    with conn.cursor(row_factory=psycopg.rows.class_row(ClassAssignment)) as cur:
        cur.execute(
            query,
            {"class_id": class_id, "teacher_id": teacher_id, "is_admin": is_admin},
        )
        return cur.fetchall()


@dataclass(frozen=True)
class EnrolledStudent:
    id: int
    username: str
    name: str
    last_login: datetime.datetime | None


def list_class_students(
    conn: psycopg.Connection, class_id: int
) -> list[EnrolledStudent]:
    with conn.cursor(row_factory=psycopg.rows.class_row(EnrolledStudent)) as cur:
        cur.execute(
            """
            SELECT st.id, st.username, st.name, st.last_login
            FROM enrollments AS e
            JOIN students AS st ON st.id = e.student_id
            WHERE e.class_id = %s
            ORDER BY lower(st.username)
            """,
            (class_id,),
        )
        return cur.fetchall()


def get_class_student(
    conn: psycopg.Connection, class_id: int, student_id: int
) -> EnrolledStudent | None:
    """The student, if enrolled in this class. FR-2c: a teacher resets only the
    passwords of students in their own classes (D40)."""
    with conn.cursor(row_factory=psycopg.rows.class_row(EnrolledStudent)) as cur:
        cur.execute(
            """
            SELECT st.id, st.username, st.name, st.last_login
            FROM enrollments AS e
            JOIN students AS st ON st.id = e.student_id
            WHERE e.class_id = %s AND st.id = %s
            """,
            (class_id, student_id),
        )
        return cur.fetchone()


# --- assignments -----------------------------------------------------------------------


@dataclass(frozen=True)
class TeacherAssignment:
    id: int
    class_id: int
    class_name: str
    title: str
    description: str
    reference_solution: str | None
    test_file: str
    time_limit_ms: int
    memory_limit_mb: int
    open: bool
    has_submissions: bool
    # FR-93. No default: a query that forgot the column must fail, not read "off" and
    # let the edit form switch it off on the next save.
    editor_completion: bool
    # FR-96, no default for the same reason.
    hints_enabled: bool
    # FR-103, no default for the same reason: a forgotten column must not clear it.
    lesson_date: datetime.date | None
    # FR-108 (ticket 184): None while never opened, so students do not see it yet.
    first_opened_at: datetime.datetime | None
    archived_at: datetime.datetime | None = None
    reference_language: str = DEFAULT_LANGUAGE


def get_assignment(
    conn: psycopg.Connection, assignment_id: int, teacher_id: int, is_admin: bool
) -> TeacherAssignment | None:
    with conn.cursor(row_factory=psycopg.rows.class_row(TeacherAssignment)) as cur:
        cur.execute(
            f"""
            SELECT
                a.id, a.class_id, c.name AS class_name, a.title, a.description,
                a.reference_solution, a.test_file, a.time_limit_ms, a.memory_limit_mb,
                a.open,
                EXISTS (SELECT 1 FROM submissions AS s WHERE s.assignment_id = a.id)
                    AS has_submissions,
                a.archived_at, a.reference_language, a.editor_completion,
                a.hints_enabled, a.lesson_date, a.first_opened_at
            FROM assignments AS a
            JOIN classes AS c ON c.id = a.class_id
            WHERE a.id = %(assignment_id)s AND {CAN_SEE_CLASS}
            """,  # noqa: S608 - constants only; values are bound parameters
            {
                "assignment_id": assignment_id,
                "teacher_id": teacher_id,
                "is_admin": is_admin,
            },
        )
        return cur.fetchone()


def count_submissions(conn: psycopg.Connection, assignment_id: int) -> int:
    """How many submissions the assignment has (the warning on step 2, FR-114)."""
    row = conn.execute(
        "SELECT COUNT(*) FROM submissions WHERE assignment_id = %s", (assignment_id,)
    ).fetchone()
    return int(row[0]) if row is not None else 0


# (SET, the state a row must be in for the change to apply). A row already in the
# target state is not matched, so a repeated archive or restore changes and logs nothing.
# Archiving closes the row; one open but never stamped (opened by the old app during a
# deploy, or by SQL) is stamped first, so after a restore its students still see it.
_ARCHIVE = (
    sql.SQL(
        "archived_at = NOW(), open = FALSE,"
        " first_opened_at = CASE WHEN a.open"
        " THEN COALESCE(a.first_opened_at, NOW()) ELSE a.first_opened_at END"
    ),
    sql.SQL("a.archived_at IS NULL"),
)
_RESTORE = (sql.SQL("archived_at = NULL"), sql.SQL("a.archived_at IS NOT NULL"))


def set_assignment_archived(
    conn: psycopg.Connection,
    assignment_id: int,
    archived: bool,
    teacher_id: int,
    is_admin: bool,
) -> bool:
    """Archive or restore an assignment (FR-39, D50). Nothing is deleted.

    Archiving also closes it, in the same statement. Restoring leaves it closed and
    keeps first_opened_at (FR-108), so students see it again only if it was opened.
    Returns True only if the row changed: False if it was already in that state, does
    not exist, or the teacher may not see its class. The access rule (D40) is in the
    SQL, not only in the route. The caller owns the transaction.
    """
    change, before = _ARCHIVE if archived else _RESTORE
    query = sql.SQL(
        """
        UPDATE assignments AS a
        SET {change}
        FROM classes AS c
        WHERE c.id = a.class_id AND a.id = %(assignment_id)s AND {before}
          AND {can_see}
        RETURNING a.id
        """
    ).format(change=change, before=before, can_see=sql.SQL(CAN_SEE_CLASS))
    params = {
        "assignment_id": assignment_id,
        "teacher_id": teacher_id,
        "is_admin": is_admin,
    }
    return conn.execute(query, params).fetchone() is not None


COPY_TITLE_SUFFIX = " (kopija)"
TITLE_COLUMN_LENGTH = 255  # assignments.title is varchar(255)


def copy_assignment(
    conn: psycopg.Connection, source_id: int, target_class_id: int
) -> int | None:
    """Copy an assignment into a class as a new, closed one (FR-38, D50).

    Keeps description, test file, reference solution with its language, limits and
    the editor's completion setting (FR-93); never submissions. The copy gets its own reference check (FR-82).
    It has no lesson date (FR-103): the other course has its own lesson, and opening
    the copy gives it one. Nor a first opening (FR-108): students of the other course
    do not see it until the teacher opens it there.
    One INSERT ... SELECT, so the copy is made from one consistent row. The title is
    cut so the suffix always fits the column. Returns the new id, or None if the source
    does not exist. The caller has already checked ownership of both ends and owns the
    transaction.
    """
    keep = TITLE_COLUMN_LENGTH - len(COPY_TITLE_SUFFIX)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO assignments (
                class_id, title, description, test_file, reference_solution,
                reference_language, time_limit_ms, memory_limit_mb, editor_completion,
                hints_enabled, open
            )
            SELECT %(target)s, left(title, %(keep)s) || %(suffix)s, description,
                   test_file, reference_solution, reference_language, time_limit_ms,
                   memory_limit_mb, editor_completion, hints_enabled, FALSE
            FROM assignments
            WHERE id = %(source)s
            RETURNING id
            """,
            {
                "target": target_class_id,
                "keep": keep,
                "suffix": COPY_TITLE_SUFFIX,
                "source": source_id,
            },
        )
        row = cur.fetchone()
    if row is None:
        return None
    copy_id = int(row[0])
    queue_reference_check(conn, copy_id)
    return copy_id


@dataclass(frozen=True)
class SavedEdit:
    """The lesson date before and after a saved edit, both read under the row lock."""

    previous_lesson_date: datetime.date | None
    lesson_date: datetime.date | None


def update_assignment(
    conn: psycopg.Connection,
    assignment_id: int,
    *,
    title: str,
    description: str,
    reference_solution: str | None,
    time_limit_ms: int,
    memory_limit_mb: int,
    test_file: str | None,
    reference_language: str = DEFAULT_LANGUAGE,
    editor_completion: bool,
    hints_enabled: bool,
    lesson_date: datetime.date | None,
) -> SavedEdit | None:
    """Save an edited assignment. `test_file` None means "keep the stored one".

    Returns None, and writes nothing, if a new test file was given but the assignment
    already has submissions (FR-5b). Everything else, `editor_completion` (FR-93),
    `hints_enabled` (FR-96) and `lesson_date` (FR-103, None clears it) included, stays
    editable after submissions. An open assignment keeps its lesson date when None is
    given: the route refuses that, but a first opening in another tab can land between
    its check and this lock. The caller owns the transaction and must roll back on
    None.
    """
    # FOR UPDATE on the assignment blocks new submissions until we commit: inserting a
    # submission takes a KEY SHARE lock on the assignment row through the foreign key,
    # and that conflicts with FOR UPDATE. Without it, a submission could arrive between
    # the check below and the update, and be judged against a test file that changed
    # under it. After the lock, the EXISTS check sees every committed submission
    # (READ COMMITTED takes a new snapshot per statement).
    locked = conn.execute(
        """
        SELECT open, lesson_date, reference_solution, reference_language,
               time_limit_ms, memory_limit_mb, test_file
        FROM assignments WHERE id = %s FOR UPDATE
        """,
        (assignment_id,),
    ).fetchone()
    is_open, stored_date = (locked[0], locked[1]) if locked else (False, None)
    # What the reference check copies (queue_reference_check): a save that changes
    # none of it, such as a typo in the title saved by autosave, keeps the check.
    check_inputs_changed = locked is None or tuple(locked[2:6]) != (
        reference_solution,
        reference_language,
        time_limit_ms,
        memory_limit_mb,
    )
    if locked is not None and test_file is not None and test_file != locked[6]:
        check_inputs_changed = True
    if test_file is not None:
        row = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM submissions WHERE assignment_id = %s)",
            (assignment_id,),
        ).fetchone()
        if row is not None and row[0]:
            return None
    if lesson_date is None and is_open:
        lesson_date = stored_date

    conn.execute(
        """
        UPDATE assignments
        SET title = %s, description = %s, reference_solution = %s,
            reference_language = %s, time_limit_ms = %s, memory_limit_mb = %s,
            editor_completion = %s, hints_enabled = %s, lesson_date = %s,
            test_file = COALESCE(%s, test_file)
        WHERE id = %s
        """,
        (
            title,
            description,
            reference_solution,
            reference_language,
            time_limit_ms,
            memory_limit_mb,
            editor_completion,
            hints_enabled,
            lesson_date,
            test_file,
            assignment_id,
        ),
    )
    # A save replaces the check (FR-82), unless what the check runs is as it was and
    # the assignment has one: the form saves as the teacher types (FR-114), and a new
    # run for every typo in the title would flash "Pokreće se…" all the time.
    has_check = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM reference_checks WHERE assignment_id = %s)",
        (assignment_id,),
    ).fetchone()
    if check_inputs_changed or not (has_check and has_check[0]):
        queue_reference_check(conn, assignment_id)
    return SavedEdit(previous_lesson_date=stored_date, lesson_date=lesson_date)


def change_tests(
    conn: psycopg.Connection,
    assignment_id: int,
    change: Callable[[str], str | None],
) -> bool:
    """Replace the stored test file by `change(stored)`, even after submissions: the
    AI tests of the assignment form add tests and switch tests off then (FR-116, ticket
    176), and the solution is re-run on every test (FR-82). `change` gets the file as
    stored now, under the row lock, so a save in another tab cannot be overwritten;
    None from it, or an unknown assignment, writes nothing and returns False. Old
    submissions keep their stored results. The caller owns the transaction."""
    row = conn.execute(
        "SELECT test_file FROM assignments WHERE id = %s FOR UPDATE", (assignment_id,)
    ).fetchone()
    if row is None:
        return False
    new_file = change(row[0])
    if new_file is None:
        return False
    conn.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s", (new_file, assignment_id)
    )
    queue_reference_check(conn, assignment_id)
    return True


# --- statistics (FR-24, FR-26) -----------------------------------------------------------


@dataclass(frozen=True)
class StudentProgress:
    """One enrolled student's attempts at one assignment."""

    student_id: int
    username: str
    name: str
    attempts: int
    latest_submission_id: int | None
    latest_status: str | None
    latest_at: datetime.datetime | None
    best_passed: int | None  # most cases passed in one checked attempt
    total: int | None  # number of cases in that assignment's checked attempts
    solved_at: int | None  # attempt number of the first all-passed attempt
    # Per checked attempt (status done), oldest first, as in `ClassProgressCell`.
    checked_passed: list[int]
    checked_solved: list[bool]

    @property
    def state(self) -> CellState:
        return cell_state(
            [
                CheckedAttempt(p, s)
                for p, s in zip(self.checked_passed, self.checked_solved, strict=True)
            ]
        )


def get_student_progress(
    conn: psycopg.Connection, assignment_id: int, class_id: int
) -> list[StudentProgress]:
    """Every enrolled student, including those who have not submitted (attempts 0)."""
    query = sql.SQL(
        """
            {cte}
            SELECT
                st.id AS student_id, st.username, st.name,
                COUNT(a.id) AS attempts,
                (ARRAY_AGG(a.id ORDER BY a.number DESC))[1] AS latest_submission_id,
                (ARRAY_AGG(a.status ORDER BY a.number DESC))[1] AS latest_status,
                (ARRAY_AGG(a.created_at ORDER BY a.number DESC))[1] AS latest_at,
                MAX(a.passed) FILTER (WHERE a.status = 'done') AS best_passed,
                MAX(a.total) FILTER (WHERE a.status = 'done') AS total,
                MIN(a.number) FILTER (WHERE {solved}) AS solved_at,
                COALESCE(
                    ARRAY_AGG(a.passed ORDER BY a.number) FILTER (WHERE a.status = 'done'),
                    '{{}}'
                ) AS checked_passed,
                COALESCE(
                    ARRAY_AGG(({solved}) ORDER BY a.number) FILTER (WHERE a.status = 'done'),
                    '{{}}'
                ) AS checked_solved
            FROM enrollments AS e
            JOIN students AS st ON st.id = e.student_id
            LEFT JOIN a ON a.student_id = st.id
            WHERE e.class_id = %(class_id)s
            GROUP BY st.id
            ORDER BY lower(st.username)
            """
    ).format(cte=attempts_cte(), solved=ALL_PASSED)
    with conn.cursor(row_factory=psycopg.rows.class_row(StudentProgress)) as cur:
        cur.execute(query, {"assignment_id": assignment_id, "class_id": class_id})
        return cur.fetchall()


@dataclass(frozen=True)
class GridAssignment:
    id: int
    title: str


def list_grid_assignments(
    conn: psycopg.Connection, class_id: int
) -> list[GridAssignment]:
    """The open and closed assignments of a class, oldest first (the order they were
    taught). The caller has checked access to the class."""
    with conn.cursor(row_factory=psycopg.rows.class_row(GridAssignment)) as cur:
        cur.execute(
            """
            SELECT id, title FROM assignments
            WHERE class_id = %s AND archived_at IS NULL
            ORDER BY created_at, id
            """,
            (class_id,),
        )
        return cur.fetchall()


@dataclass(frozen=True)
class ClassProgressCell:
    """One student's attempts at one assignment; only pairs with attempts exist."""

    student_id: int
    assignment_id: int
    attempts: int
    latest_submission_id: int
    last_at: datetime.datetime
    best_passed: int | None
    total: int | None
    solved_at: int | None
    # Per checked attempt (status done), oldest first: tests passed, and whether all did.
    checked_passed: list[int]
    checked_solved: list[bool]

    @property
    def state(self) -> CellState:
        return cell_state(
            [
                CheckedAttempt(p, s)
                for p, s in zip(self.checked_passed, self.checked_solved, strict=True)
            ]
        )


def get_class_progress(
    conn: psycopg.Connection, class_id: int
) -> dict[tuple[int, int], ClassProgressCell]:
    """T-2 grid: the cells with attempts, keyed (student_id, assignment_id), for the
    class's not archived assignments. One query whatever the class size. Same
    definitions as `get_student_progress`, so the grid and T-4 agree."""
    query = sql.SQL(
        """
            {cte}
            SELECT
                a.student_id, a.assignment_id,
                COUNT(*) AS attempts,
                (ARRAY_AGG(a.id ORDER BY a.number DESC))[1] AS latest_submission_id,
                MAX(a.created_at) AS last_at,
                MAX(a.passed) FILTER (WHERE a.status = 'done') AS best_passed,
                MAX(a.total) FILTER (WHERE a.status = 'done') AS total,
                MIN(a.number) FILTER (WHERE {solved}) AS solved_at,
                COALESCE(
                    ARRAY_AGG(a.passed ORDER BY a.number) FILTER (WHERE a.status = 'done'),
                    '{{}}'
                ) AS checked_passed,
                COALESCE(
                    ARRAY_AGG(({solved}) ORDER BY a.number) FILTER (WHERE a.status = 'done'),
                    '{{}}'
                ) AS checked_solved
            FROM a
            JOIN enrollments AS e
                ON e.student_id = a.student_id AND e.class_id = %(class_id)s
            GROUP BY a.student_id, a.assignment_id
            """
    ).format(cte=attempts_cte(whole_class=True), solved=ALL_PASSED)
    with conn.cursor(row_factory=psycopg.rows.class_row(ClassProgressCell)) as cur:
        cur.execute(query, {"class_id": class_id})
        return {(c.student_id, c.assignment_id): c for c in cur.fetchall()}


@dataclass(frozen=True)
class ClassLive:
    """The live Napredak data of a class (FR-104): today's columns, the "Ranije"
    summary per student and the side rail."""

    today_assignment_ids: tuple[int, ...]
    earlier: dict[int, EarlierSummary]  # student id -> solved X of Y
    rail: ProgressRail


def get_class_live(
    conn: psycopg.Connection,
    class_id: int,
    today: datetime.date,
    cells: dict[tuple[int, int], ClassProgressCell],
) -> ClassLive:
    """Splits the class's not archived assignments by lesson date: today's are the
    columns, those dated earlier or without a date are "Ranije". `cells` comes from
    `get_class_progress`, so the page needs two queries whatever the class size."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, lesson_date = %s FROM assignments "
            "WHERE class_id = %s AND archived_at IS NULL "
            "AND (lesson_date IS NULL OR lesson_date <= %s) "
            "ORDER BY created_at, id",
            (today, class_id, today),
        )
        rows = cur.fetchall()
        cur.execute(
            "SELECT student_id FROM enrollments WHERE class_id = %s ORDER BY student_id",
            (class_id,),
        )
        student_ids = [r[0] for r in cur.fetchall()]
    today_ids = [r[0] for r in rows if r[1]]
    earlier_ids = [r[0] for r in rows if not r[1]]
    return ClassLive(
        today_assignment_ids=tuple(today_ids),
        earlier={sid: earlier_summary(sid, earlier_ids, cells) for sid in student_ids},
        rail=build_rail(student_ids, today_ids, cells),
    )


# --- one submission (FR-25) ------------------------------------------------------------


@dataclass(frozen=True)
class TeacherSubmission:
    id: int
    assignment_id: int
    assignment_title: str
    test_file: str
    class_id: int
    class_name: str
    student_id: int
    username: str
    student_name: str
    code: str
    status: str
    error_reason: str | None
    created_at: datetime.datetime
    # The limits the run used (FR-42); None for submissions from before they were stored.
    time_limit_ms: int | None = None
    memory_limit_mb: int | None = None
    language: str = DEFAULT_LANGUAGE


def get_submission(
    conn: psycopg.Connection, submission_id: int, teacher_id: int, is_admin: bool
) -> TeacherSubmission | None:
    with conn.cursor(row_factory=psycopg.rows.class_row(TeacherSubmission)) as cur:
        cur.execute(
            f"""
            SELECT
                s.id, s.assignment_id, a.title AS assignment_title, a.test_file,
                c.id AS class_id, c.name AS class_name,
                st.id AS student_id, st.username, st.name AS student_name,
                s.code, s.status, s.error_reason, s.created_at,
                s.time_limit_ms, s.memory_limit_mb, s.language
            FROM submissions AS s
            JOIN assignments AS a ON a.id = s.assignment_id
            JOIN classes AS c ON c.id = a.class_id
            JOIN students AS st ON st.id = s.student_id
            WHERE s.id = %(submission_id)s AND {CAN_SEE_CLASS}
            """,  # noqa: S608 - constants only; values are bound parameters
            {
                "submission_id": submission_id,
                "teacher_id": teacher_id,
                "is_admin": is_admin,
            },
        )
        return cur.fetchone()


@dataclass(frozen=True)
class CaseResult:
    name: str
    outcome: str
    output: str | None
    stderr_tail: str | None
    duration_ms: int
    hidden: bool
    peak_memory_kb: int | None = None


def list_case_results(conn: psycopg.Connection, submission_id: int) -> list[CaseResult]:
    with conn.cursor(row_factory=psycopg.rows.class_row(CaseResult)) as cur:
        cur.execute(
            """
            SELECT test_name AS name, outcome, output, stderr_tail, duration_ms, hidden,
                   peak_memory_kb
            FROM test_results
            WHERE submission_id = %s
            ORDER BY id
            """,
            (submission_id,),
        )
        return cur.fetchall()


@dataclass(frozen=True)
class HintRecord:
    """The full hint row, for teachers. Includes rejected and failed hints (D40)."""

    id: int
    text: str | None
    target_test: str | None
    leak_check_passed: bool
    leak_check_reason: str | None
    error_reason: str | None
    model: str
    prompt_version: str
    used_reference_solution: bool
    latency_ms: int | None
    input_tokens: int | None
    output_tokens: int | None
    cost: Decimal | None
    currency: str | None
    rating: str | None  # the student's thumbs up/down (FR-23), None if not rated


def get_hint_record(conn: psycopg.Connection, submission_id: int) -> HintRecord | None:
    with conn.cursor(row_factory=psycopg.rows.class_row(HintRecord)) as cur:
        cur.execute(
            """
            SELECT h.id, h.text, h.target_test, h.leak_check_passed,
                   h.leak_check_reason, h.error_reason, h.model, h.prompt_version,
                   h.used_reference_solution, h.latency_ms, h.input_tokens,
                   h.output_tokens, h.cost, h.currency, r.rating
            FROM hints AS h
            -- Only the submitting student can rate (insert_hint_rating), so at most
            -- one rating row matches.
            LEFT JOIN hint_ratings AS r ON r.hint_id = h.id
            WHERE h.submission_id = %s
            """,
            (submission_id,),
        )
        return cur.fetchone()


@dataclass(frozen=True)
class Attempt:
    id: int
    number: int
    status: str
    created_at: datetime.datetime
    passed: int
    total: int
    # "shown" | "rejected" | "failed" | None (no hint row), same order of checks as
    # the hint on the submission page: a failed call first, then the leak check.
    hint_state: str | None
    language: str = DEFAULT_LANGUAGE


def list_attempts(
    conn: psycopg.Connection, assignment_id: int, student_id: int
) -> list[Attempt]:
    """All attempts of one student at one assignment, newest first."""
    query = sql.SQL(
        """
        {cte}
        SELECT a.id, a.number, a.status, a.created_at, a.passed, a.total, a.hint_state,
               a.language
        FROM a
        ORDER BY a.created_at DESC, a.id DESC
        """
    ).format(cte=attempts_cte(only_student=True))
    with conn.cursor(row_factory=psycopg.rows.class_row(Attempt)) as cur:
        cur.execute(query, {"assignment_id": assignment_id, "student_id": student_id})
        return cur.fetchall()


# --- all submissions of one assignment (FR-45) ---------------------------------------------

SUBMISSIONS_PAGE_SIZE = 50

SUBMISSION_LIST_SPEC = ListSpec(
    sorts={
        "time": SortOption((sql.SQL("a.created_at"),), "desc"),
        # The column shows the name first, so the sort does too; username breaks ties.
        "student": SortOption(
            (sql.SQL("lower(st.name)"), sql.SQL("lower(st.username)")), "asc"
        ),
        # Unchecked attempts have no score: they go last either way, not as 0.
        "passed": SortOption(
            (sql.SQL("CASE WHEN a.status = 'done' THEN a.passed END"),),
            "desc",
            nulls_last=True,
        ),
    },
    default_sort="time",
    default_direction="desc",
    filters={
        "student": parse_positive_int,
        "result": one_of("all_passed", "not_all_passed", "check_failed"),
        "from": parse_date,
        "to": parse_date,
        "hint": one_of("shown", "rejected", "failed", "requested", "none"),
    },
)

# Fixed conditions per filter value; the values themselves are never in the text.
_RESULT_CONDITIONS = {
    "all_passed": ALL_PASSED,
    "not_all_passed": sql.SQL("a.status = 'done' AND NOT ({all_passed})").format(
        all_passed=ALL_PASSED
    ),
    "check_failed": sql.SQL("a.status = 'failed'"),
}


@dataclass(frozen=True)
class SubmissionRow:
    id: int
    number: int
    status: str
    created_at: datetime.datetime
    passed: int
    total: int
    hint_state: str | None
    student_id: int
    username: str
    student_name: str
    total_rows: int  # rows matching the filters over all pages (COUNT(*) OVER ())
    language: str = DEFAULT_LANGUAGE


@dataclass(frozen=True)
class SubmissionPage:
    rows: list[SubmissionRow]
    total_rows: int
    page: int  # the page actually shown (a page past the end becomes the last one)
    pages: int


def _submission_filters(
    params: ListParams,
) -> tuple[sql.Composable, dict[str, object]]:
    values: dict[str, object] = {}
    conditions: list[sql.Composable] = [sql.SQL("TRUE")]
    filters = params.filters
    if "student" in filters:
        conditions.append(sql.SQL("a.student_id = %(student)s"))
        values["student"] = filters["student"]
    if "result" in filters:
        conditions.append(_RESULT_CONDITIONS[filters["result"]])
    if "from" in filters:
        conditions.append(
            sql.SQL("(a.created_at AT TIME ZONE %(tz)s)::date >= %(date_from)s")
        )
        values["date_from"] = filters["from"]
    if "to" in filters:
        conditions.append(
            sql.SQL("(a.created_at AT TIME ZONE %(tz)s)::date <= %(date_to)s")
        )
        values["date_to"] = filters["to"]
    if "hint" in filters:
        if filters["hint"] == "none":
            conditions.append(sql.SQL("a.hint_state IS NULL"))
        else:
            conditions.append(sql.SQL("a.hint_state = %(hint)s"))
            values["hint"] = filters["hint"]
    return sql.SQL(" AND ").join(conditions), values


def _one_page_of_submissions(
    conn: psycopg.Connection,
    assignment_id: int,
    params: ListParams,
    timezone: str,
    teacher_id: int,
    is_admin: bool,
) -> list[SubmissionRow]:
    where, values = _submission_filters(params)
    values.update(
        assignment_id=assignment_id,
        tz=timezone,
        teacher_id=teacher_id,
        is_admin=is_admin,
        limit=SUBMISSIONS_PAGE_SIZE,
        offset=(params.page - 1) * SUBMISSIONS_PAGE_SIZE,
    )
    # The access rule is in the SQL (D40), not only in the route's earlier check.
    query = sql.SQL(
        """
        {cte}
        SELECT a.id, a.number, a.status, a.created_at, a.passed, a.total, a.hint_state,
               st.id AS student_id, st.username, st.name AS student_name,
               COUNT(*) OVER () AS total_rows, a.language
        FROM a
        JOIN students AS st ON st.id = a.student_id
        JOIN assignments AS asg ON asg.id = %(assignment_id)s
        JOIN classes AS c ON c.id = asg.class_id
        WHERE {can_see} AND {where}
        {order}
        LIMIT %(limit)s OFFSET %(offset)s
        """
    ).format(
        cte=attempts_cte(),
        can_see=sql.SQL(CAN_SEE_CLASS),
        where=where,
        order=params.order_by(sql.SQL("a.id")),
    )
    with conn.cursor(row_factory=psycopg.rows.class_row(SubmissionRow)) as cur:
        cur.execute(query, values)
        return cur.fetchall()


def list_submissions(
    conn: psycopg.Connection,
    assignment_id: int,
    params: ListParams,
    timezone: str,
    teacher_id: int,
    is_admin: bool,
) -> SubmissionPage:
    """One page of an assignment's submissions in the order `params` asks for. `timezone`
    is the school's: a date filter means a calendar day there.

    The total comes from COUNT(*) OVER () in the rows query. A page past the end has no
    rows and so no total; that rare case (stale bookmark) costs extra queries: page 1
    for the total, then the last page.
    """

    def fetch(page: int) -> list[SubmissionRow]:
        return _one_page_of_submissions(
            conn, assignment_id, params.with_page(page), timezone, teacher_id, is_admin
        )

    rows = fetch(params.page)
    if rows:
        total = rows[0].total_rows
        pages = page_count(total, SUBMISSIONS_PAGE_SIZE)
        return SubmissionPage(rows, total, params.page, pages)
    if params.page == 1:
        return SubmissionPage([], 0, 1, 1)
    first = fetch(1)
    if not first:
        return SubmissionPage([], 0, 1, 1)
    total = first[0].total_rows
    last = page_count(total, SUBMISSIONS_PAGE_SIZE)
    return SubmissionPage(fetch(last) if last > 1 else first, total, last, last)


@dataclass(frozen=True)
class Submitter:
    id: int
    username: str
    name: str


def list_submitters(
    conn: psycopg.Connection, assignment_id: int, teacher_id: int, is_admin: bool
) -> list[Submitter]:
    """Students with at least one submission, for the student filter's select."""
    with conn.cursor(row_factory=psycopg.rows.class_row(Submitter)) as cur:
        cur.execute(
            f"""
            SELECT st.id, st.username, st.name
            FROM students AS st
            JOIN assignments AS asg ON asg.id = %(assignment_id)s
            JOIN classes AS c ON c.id = asg.class_id
            WHERE {CAN_SEE_CLASS}
              AND EXISTS (
                SELECT 1 FROM submissions AS s
                WHERE s.student_id = st.id AND s.assignment_id = asg.id
              )
            ORDER BY lower(st.username)
            """,  # noqa: S608 - constants only; values are bound parameters
            {
                "assignment_id": assignment_id,
                "teacher_id": teacher_id,
                "is_admin": is_admin,
            },
        )
        return cur.fetchall()


# --- all hints of one assignment (FR-47) ---------------------------------------------------

HINTS_PAGE_SIZE = 50


TEST_NAME_FILTER_MAX = 200


def hint_test_filter(text: str) -> str | None:
    """A test name as the URL gives it; the SQL compares it, so any text is safe."""
    return text if 0 < len(text) <= TEST_NAME_FILTER_MAX else None


HINT_LIST_SPEC = ListSpec(
    sorts={"time": SortOption((sql.SQL("h.created_at"),), "desc")},
    default_sort="time",
    default_direction="desc",
    filters={
        "state": one_of("shown", "rejected", "failed"),
        "rating": one_of("up", "down", "none"),
        # FR-64: whether any teacher wrote a better version of the hint.
        "better": one_of("yes", "no"),
        # FR-107: the hints that target one test (the link from "Gde razred zapinje").
        "test": hint_test_filter,
    },
)

# The URL words for a rating, and the stored values they stand for.
_RATING_VALUES = {"up": "helpful", "down": "not_helpful"}


@dataclass(frozen=True)
class HintRow:
    id: int
    submission_id: int
    number: int  # the attempt number, as on the other teacher pages
    state: str  # "shown" | "rejected" | "failed"
    text: str | None
    target_test: str | None
    leak_check_reason: str | None
    error_reason: str | None
    rating: str | None  # "helpful" | "not_helpful" | None
    created_at: datetime.datetime
    student_id: int
    username: str
    student_name: str
    total_rows: int
    language: str = DEFAULT_LANGUAGE


@dataclass(frozen=True)
class HintPage:
    rows: list[HintRow]
    total_rows: int
    page: int
    pages: int


def _hint_filters(
    params: ListParams,
) -> tuple[sql.Composable, dict[str, object]]:
    values: dict[str, object] = {}
    conditions: list[sql.Composable] = [sql.SQL("TRUE")]
    filters = params.filters
    if "state" in filters:
        conditions.append(sql.SQL("a.hint_state = %(state)s"))
        values["state"] = filters["state"]
    if "rating" in filters:
        if filters["rating"] == "none":
            conditions.append(sql.SQL("r.rating IS NULL"))
        else:
            conditions.append(sql.SQL("r.rating = %(rating)s"))
            values["rating"] = _RATING_VALUES[filters["rating"]]
    if "test" in filters:
        conditions.append(sql.SQL("h.target_test = %(test)s"))
        values["test"] = filters["test"]
    if "better" in filters:
        has_better = sql.SQL(
            "EXISTS (SELECT 1 FROM teacher_hints AS th WHERE th.hint_id = h.id)"
        )
        conditions.append(
            has_better if filters["better"] == "yes" else sql.SQL("NOT ") + has_better
        )
    return sql.SQL(" AND ").join(conditions), values


def _one_page_of_hints(
    conn: psycopg.Connection,
    assignment_id: int,
    params: ListParams,
    teacher_id: int,
    is_admin: bool,
) -> list[HintRow]:
    where, values = _hint_filters(params)
    values.update(
        assignment_id=assignment_id,
        teacher_id=teacher_id,
        is_admin=is_admin,
        limit=HINTS_PAGE_SIZE,
        offset=(params.page - 1) * HINTS_PAGE_SIZE,
    )
    # The access rule is in the SQL (D40), not only in the route's earlier check.
    query = sql.SQL(
        """
        {cte}
        SELECT h.id, a.id AS submission_id, a.number, a.hint_state AS state,
               h.text, h.target_test, h.leak_check_reason, h.error_reason,
               r.rating, h.created_at,
               st.id AS student_id, st.username, st.name AS student_name,
               COUNT(*) OVER () AS total_rows, a.language
        FROM a
        JOIN hints AS h ON h.submission_id = a.id
        -- Only the submitting student can rate, so at most one row matches.
        LEFT JOIN hint_ratings AS r ON r.hint_id = h.id
        JOIN students AS st ON st.id = a.student_id
        JOIN assignments AS asg ON asg.id = %(assignment_id)s
        JOIN classes AS c ON c.id = asg.class_id
        WHERE {can_see} AND {where}
        {order}
        LIMIT %(limit)s OFFSET %(offset)s
        """
    ).format(
        cte=attempts_cte(),
        can_see=sql.SQL(CAN_SEE_CLASS),
        where=where,
        order=params.order_by(sql.SQL("h.id")),
    )
    with conn.cursor(row_factory=psycopg.rows.class_row(HintRow)) as cur:
        cur.execute(query, values)
        return cur.fetchall()


def list_hints(
    conn: psycopg.Connection,
    assignment_id: int,
    params: ListParams,
    teacher_id: int,
    is_admin: bool,
) -> HintPage:
    """One page of an assignment's hints, rejected and failed ones included (D40). Same
    paging rules as list_submissions."""

    def fetch(page: int) -> list[HintRow]:
        return _one_page_of_hints(
            conn, assignment_id, params.with_page(page), teacher_id, is_admin
        )

    rows = fetch(params.page)
    if rows:
        total = rows[0].total_rows
        return HintPage(rows, total, params.page, page_count(total, HINTS_PAGE_SIZE))
    if params.page == 1:
        return HintPage([], 0, 1, 1)
    first = fetch(1)
    if not first:
        return HintPage([], 0, 1, 1)
    total = first[0].total_rows
    last = page_count(total, HINTS_PAGE_SIZE)
    return HintPage(fetch(last) if last > 1 else first, total, last, last)


# --- teachers' better hints (FR-64) --------------------------------------------------------


@dataclass(frozen=True)
class TeacherHint:
    """A teacher's own version of a model hint. Never shown to students."""

    hint_id: int
    teacher_id: int
    teacher_name: str
    text: str
    created_at: datetime.datetime
    updated_at: datetime.datetime


def list_teacher_hints(
    conn: psycopg.Connection, hint_ids: list[int]
) -> dict[int, list[TeacherHint]]:
    """The better hints of these hints, oldest first, by hint id. The caller got the
    ids from a query that already applied the access rule (D40)."""
    with conn.cursor(row_factory=psycopg.rows.class_row(TeacherHint)) as cur:
        cur.execute(
            """
            SELECT th.hint_id, th.teacher_id, t.name AS teacher_name, th.text,
                   th.created_at, th.updated_at
            FROM teacher_hints AS th
            JOIN teachers AS t ON t.id = th.teacher_id
            WHERE th.hint_id = ANY(%s)
            ORDER BY th.created_at, th.id
            """,
            (hint_ids,),
        )
        found: dict[int, list[TeacherHint]] = {}
        for row in cur.fetchall():
            found.setdefault(row.hint_id, []).append(row)
        return found


@dataclass(frozen=True)
class HintToImprove:
    """A model hint with what the better-hint form shows around it."""

    id: int
    submission_id: int
    assignment_id: int
    assignment_title: str
    class_id: int
    class_name: str
    state: str  # "shown" | "rejected"
    text: str
    target_test: str
    leak_check_reason: str | None
    my_text: str | None  # this teacher's better hint, None before they write one


# The hint, if the teacher may see it (D40) and it has a text: a failed call has
# nothing to improve (FR-64).
_HINT_TO_IMPROVE = f"""
    FROM hints AS h
    JOIN submissions AS s ON s.id = h.submission_id
    JOIN assignments AS a ON a.id = s.assignment_id
    JOIN classes AS c ON c.id = a.class_id
    WHERE h.id = %(hint_id)s AND h.text IS NOT NULL AND {CAN_SEE_CLASS}
"""


def get_hint_to_improve(
    conn: psycopg.Connection, hint_id: int, teacher_id: int, is_admin: bool
) -> HintToImprove | None:
    with conn.cursor(row_factory=psycopg.rows.class_row(HintToImprove)) as cur:
        cur.execute(
            f"""
            SELECT h.id, s.id AS submission_id, a.id AS assignment_id,
                   a.title AS assignment_title, c.id AS class_id,
                   c.name AS class_name,
                   CASE WHEN h.leak_check_passed THEN 'shown' ELSE 'rejected' END
                       AS state,
                   h.text, h.target_test, h.leak_check_reason,
                   (SELECT th.text FROM teacher_hints AS th
                    WHERE th.hint_id = h.id AND th.teacher_id = %(teacher_id)s)
                       AS my_text
            {_HINT_TO_IMPROVE}
            """,  # noqa: S608 - constants only; values are bound parameters
            {"hint_id": hint_id, "teacher_id": teacher_id, "is_admin": is_admin},
        )
        return cur.fetchone()


def save_teacher_hint(
    conn: psycopg.Connection, hint_id: int, teacher_id: int, is_admin: bool, text: str
) -> bool | None:
    """Write or replace this teacher's better hint. True when it is new, False when an
    earlier one was replaced, None when the teacher may not see the hint (nothing
    written). The access rule is in the statement too, not only in the route."""
    row = conn.execute(
        f"""
        INSERT INTO teacher_hints (hint_id, teacher_id, text)
        SELECT h.id, %(teacher_id)s, %(text)s
        {_HINT_TO_IMPROVE}
        ON CONFLICT (hint_id, teacher_id)
            DO UPDATE SET text = EXCLUDED.text, updated_at = CURRENT_TIMESTAMP
        -- xmax is 0 only on a row this statement inserted, not on an updated one.
        RETURNING (xmax = 0) AS inserted
        """,
        {
            "hint_id": hint_id,
            "teacher_id": teacher_id,
            "is_admin": is_admin,
            "text": text,
        },
    ).fetchone()
    return None if row is None else bool(row[0])
