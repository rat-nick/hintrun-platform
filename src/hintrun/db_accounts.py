import datetime
from dataclasses import dataclass, field
from typing import Literal, LiteralString

import psycopg
import psycopg.rows


@dataclass(frozen=True)
class NewStudent:
    """A student account ready to insert. The password is already hashed."""

    username: str
    name: str
    password_hash: str


# Both sides are lowered in SQL, because the unique index is on lower(username). Python's
# lower() and Postgres's can disagree for non-ASCII letters, and one definition of
# "same username" is safer than two. Returns the strings that were passed in.
EXISTING_USERNAMES_QUERY = """
    SELECT u.username
    FROM unnest(%s::text[]) AS u(username)
    WHERE EXISTS (
        SELECT 1 FROM students s WHERE lower(s.username) = lower(u.username)
    )
"""


# One statement for all students: a single statement is atomic by itself, so either
# every row is inserted or none is, whatever transaction state the connection is in.
INSERT_STUDENTS_QUERY = """
    INSERT INTO students (username, name, password_hash)
    SELECT * FROM unnest(%s::text[], %s::text[], %s::text[])
"""


def find_existing_usernames(conn: psycopg.Connection, usernames: list[str]) -> set[str]:
    """Which of these usernames already belong to a student, ignoring letter case.

    Returns the usernames exactly as they were passed in, so callers compare them
    without lowering anything themselves.
    """
    rows = conn.execute(EXISTING_USERNAMES_QUERY, (usernames,)).fetchall()
    return {row[0] for row in rows}


def insert_students(conn: psycopg.Connection, students: list[NewStudent]) -> int:
    """Insert new students and return how many. All or nothing (D31).

    It is one SQL statement, so if any student cannot be inserted, none is. A username
    that already exists raises UniqueViolation. Callers filter those out first with
    find_existing_usernames; the error only happens when two imports race.

    This function neither starts a transaction nor commits. Outside autocommit the
    caller commits when everything went well, and after an error must roll back,
    because PostgreSQL leaves the open transaction in a failed state.
    """
    if not students:
        return 0
    conn.execute(
        INSERT_STUDENTS_QUERY,
        (
            [s.username for s in students],
            [s.name for s in students],
            [s.password_hash for s in students],
        ),
    )
    return len(students)


# Enrollment by username for a roster import (FR-29). One statement for all students and
# all classes, never one per pair. Usernames are matched with lower() on both sides, as
# in EXISTING_USERNAMES_QUERY, because that is what the unique index uses.
ENROLLED_PAIRS_QUERY = """
    SELECT u.username, e.class_id
    FROM unnest(%s::text[]) AS u(username)
    JOIN students AS s ON lower(s.username) = lower(u.username)
    JOIN enrollments AS e ON e.student_id = s.id
    WHERE e.class_id = ANY(%s::bigint[])
"""


ENROLL_BY_USERNAME_QUERY = """
    INSERT INTO enrollments (student_id, class_id)
    SELECT s.id, c.class_id
    FROM unnest(%s::text[]) AS u(username)
    JOIN students AS s ON lower(s.username) = lower(u.username)
    CROSS JOIN unnest(%s::bigint[]) AS c(class_id)
    ON CONFLICT DO NOTHING
"""


def find_enrolled_pairs(
    conn: psycopg.Connection, usernames: list[str], class_ids: list[int]
) -> set[tuple[str, int]]:
    """Which of these students are already enrolled in which of these classes.

    Returns (username as passed in, class id) pairs, so callers compare without
    lowering anything themselves.
    """
    if not usernames or not class_ids:
        return set()
    rows = conn.execute(ENROLLED_PAIRS_QUERY, (usernames, class_ids)).fetchall()
    return {(row[0], int(row[1])) for row in rows}


# Existing students who are not enrolled in any class of this teacher, active or not
# (ticket 096). A student with no enrollment at all is listed too: an orphan account
# may belong to a teacher whose class was deleted, so it is not anyone's to claim.
STUDENTS_NOT_TAUGHT_BY_QUERY = """
    SELECT u.username
    FROM unnest(%(usernames)s::text[]) AS u(username)
    JOIN students AS s ON lower(s.username) = lower(u.username)
    WHERE NOT EXISTS (
        SELECT 1
        FROM enrollments AS e
        JOIN classes AS c ON c.id = e.class_id
        WHERE e.student_id = s.id AND c.teacher_id = %(teacher_id)s
    )
"""


def find_students_not_taught_by(
    conn: psycopg.Connection, usernames: list[str], teacher_id: int
) -> set[str]:
    """Which of these usernames belong to an existing student this teacher does not
    teach, i.e. one not enrolled in any class the teacher owns (active or not).

    Returns the usernames exactly as they were passed in. A username with no student
    is not returned: creating that student claims no one.
    """
    if not usernames:
        return set()
    rows = conn.execute(
        STUDENTS_NOT_TAUGHT_BY_QUERY,
        {"usernames": usernames, "teacher_id": teacher_id},
    ).fetchall()
    return {row[0] for row in rows}


def enroll_students_by_username(
    conn: psycopg.Connection, usernames: list[str], class_ids: list[int]
) -> int:
    """Enroll every named student in every class and return how many rows were added.

    A student who is already enrolled is skipped, not an error. The students must
    exist already (insert them first in the same transaction). This function neither
    commits nor rolls back; the caller owns the transaction.
    """
    if not usernames or not class_ids:
        return 0
    cursor = conn.execute(ENROLL_BY_USERNAME_QUERY, (usernames, class_ids))
    return cursor.rowcount


@dataclass(frozen=True)
class Student:
    """A student row from the database."""

    id: int
    username: str = field(repr=False)
    name: str = field(repr=False)
    password_hash: str = field(repr=False)
    created_at: datetime.datetime
    last_login: datetime.datetime | None
    # Set for a new account and after every reset by a teacher or admin (D46).
    must_change_password: bool = False


def get_student_by_username(conn: psycopg.Connection, username: str) -> Student | None:
    """Get a student by username.

    Returns a Student object, or None if the student does not exist.
    """
    row = conn.execute(
        """
        SELECT id, username, name, password_hash, created_at, last_login,
               must_change_password
        FROM students
        WHERE lower(username) = lower(%s)
        """,
        (username,),
    ).fetchone()
    if row is None:
        return None

    return Student(
        id=row[0],
        username=row[1],
        name=row[2],
        password_hash=row[3],
        created_at=row[4],
        last_login=row[5],
        must_change_password=row[6],
    )


@dataclass(frozen=True)
class Teacher:
    """A teacher row from the database."""

    id: int
    email: str = field(repr=False)
    name: str = field(repr=False)
    password_hash: str = field(repr=False)
    is_admin: bool
    created_at: datetime.datetime


def get_teacher_by_email(conn: psycopg.Connection, email: str) -> Teacher | None:
    """Get a teacher by email.

    Returns a Teacher object, or None if the teacher does not exist.
    """
    row = conn.execute(
        """
        SELECT id, email, name, password_hash, is_admin, created_at
        FROM teachers
        WHERE lower(email) = lower(%s)
        """,
        (email,),
    ).fetchone()
    if row is None:
        return None

    return Teacher(
        id=row[0],
        email=row[1],
        name=row[2],
        password_hash=row[3],
        is_admin=row[4],
        created_at=row[5],
    )


def rehash_student_password(
    conn: psycopg.Connection, student_id: int, new_password_hash: str
) -> None:
    """Rehash a student's password."""
    conn.execute(
        """
        UPDATE students
        SET password_hash = %s
        WHERE id = %s
        """,
        (new_password_hash, student_id),
    )


def set_teacher_password(
    conn: psycopg.Connection, teacher_id: int, new_password_hash: str
) -> None:
    """Set a teacher's password."""
    conn.execute(
        """
        UPDATE teachers
        SET password_hash = %s
        WHERE id = %s
        """,
        (new_password_hash, teacher_id),
    )


def set_student_password(
    conn: psycopg.Connection, student_id: int, new_password_hash: str
) -> None:
    """Set a password chosen by a teacher or admin. The caller owns the transaction.

    The student must replace it at the next login (D46): whoever set it knows it.
    """
    conn.execute(
        """
        UPDATE students
        SET password_hash = %s, must_change_password = TRUE
        WHERE id = %s
        """,
        (new_password_hash, student_id),
    )


def get_student_password_hash(conn: psycopg.Connection, student_id: int) -> str | None:
    """The student's password hash, to check the current password before a change."""
    row = conn.execute(
        "SELECT password_hash FROM students WHERE id = %s", (student_id,)
    ).fetchone()
    return str(row[0]) if row else None


def change_own_student_password(
    conn: psycopg.Connection, student_id: int, new_password_hash: str
) -> None:
    """Store a password the student chose. Clears the forced change (D46)."""
    conn.execute(
        """
        UPDATE students
        SET password_hash = %s, must_change_password = FALSE
        WHERE id = %s
        """,
        (new_password_hash, student_id),
    )


AccountRole = Literal["teacher", "student"]


def _theme_queries(role: AccountRole) -> tuple[LiteralString, LiteralString]:
    """The select and update for the account table of this role; nothing else."""
    if role == "student":
        return (
            "SELECT theme FROM students WHERE id = %s",
            "UPDATE students SET theme = %s WHERE id = %s",
        )
    if role == "teacher":
        return (
            "SELECT theme FROM teachers WHERE id = %s",
            "UPDATE teachers SET theme = %s WHERE id = %s",
        )
    raise ValueError(f"no account table for role {role!r}")


def get_account_name(
    conn: psycopg.Connection, role: AccountRole, user_id: int
) -> str | None:
    """The display name of a teacher or student account, for its own header."""
    query: LiteralString = (
        "SELECT name FROM students WHERE id = %s"
        if role == "student"
        else "SELECT name FROM teachers WHERE id = %s"
    )
    row = conn.execute(query, (user_id,)).fetchone()
    return None if row is None else str(row[0])


def get_account_identity(
    conn: psycopg.Connection, role: AccountRole, user_id: int
) -> tuple[str, str] | None:
    """Name and login (email or username) for the account page; None if it is gone."""
    query = {
        "teacher": "SELECT name, email FROM teachers WHERE id = %s",
        "student": "SELECT name, username FROM students WHERE id = %s",
    }[role]
    row = conn.execute(query, (user_id,)).fetchone()
    return None if row is None else (str(row[0]), str(row[1]))


def get_account_theme(
    conn: psycopg.Connection, role: AccountRole, user_id: int
) -> str | None:
    """The theme stored on a teacher or student account (FR-99); None if it is gone."""
    select, _ = _theme_queries(role)
    row = conn.execute(select, (user_id,)).fetchone()
    return None if row is None else str(row[0])


def set_account_theme(
    conn: psycopg.Connection, role: AccountRole, user_id: int, theme: str
) -> None:
    """Store a theme on a teacher or student account; the caller commits."""
    _, update = _theme_queries(role)
    conn.execute(update, (theme, user_id))


def update_student_last_login(conn: psycopg.Connection, student_id: int) -> None:
    """Update a student's last login timestamp."""
    conn.execute(
        """
        UPDATE students
        SET last_login = NOW()
        WHERE id = %s
        """,
        (student_id,),
    )


def insert_teacher(
    conn: psycopg.Connection, email: str, name: str, password_hash: str
) -> bool:
    """Create a new teacher with this email, name, and password hash.

    Returns False, and inserts nothing, if a teacher already has this email (compared
    without regard to case). The caller owns the transaction and decides whether to
    commit.
    """
    # ON CONFLICT instead of catching UniqueViolation: a caught error would leave the
    # caller's transaction aborted.
    cursor = conn.execute(
        """
        INSERT INTO teachers (email, name, password_hash)
        VALUES (%s, %s, %s)
        ON CONFLICT DO NOTHING
        """,
        (email, name, password_hash),
    )
    return cursor.rowcount == 1
