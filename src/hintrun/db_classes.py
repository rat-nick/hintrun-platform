import datetime
from dataclasses import dataclass
from typing import LiteralString

import psycopg
import psycopg.rows


def find_active_class_id_by_code(
    conn: psycopg.Connection, class_code: str
) -> int | None:
    """Find the ID of an active class by its code.

    Returns the class ID, or None if no active class with that code exists.
    """
    row = conn.execute(
        """
        SELECT id
        FROM classes
        WHERE class_code = %s AND active = TRUE
        """,
        (class_code,),
    ).fetchone()
    return int(row[0]) if row else None


def enroll_student(conn: psycopg.Connection, student_id: int, class_id: int) -> None:
    """Enroll a student in a class."""
    conn.execute(
        """
        INSERT INTO enrollments (student_id, class_id)
        VALUES (%s, %s)
        ON CONFLICT DO NOTHING
        """,
        (student_id, class_id),
    )


@dataclass(frozen=True)
class ClassSummary:
    """A class the student is enrolled in, as S-3 lists it and S-4 titles it."""

    id: int
    name: str
    teacher_name: str
    class_code: str


_CLASS_SUMMARY_SELECT = """
    SELECT c.id, c.name, t.name, c.class_code
    FROM enrollments AS e
    JOIN classes AS c ON c.id = e.class_id
    JOIN teachers AS t ON t.id = c.teacher_id
"""


def get_classes_for_student(
    conn: psycopg.Connection, student_id: int
) -> list[ClassSummary]:
    """Active classes the student is enrolled in, ordered by name."""
    rows = conn.execute(
        _CLASS_SUMMARY_SELECT
        + """
        WHERE e.student_id = %s AND c.active = TRUE
        ORDER BY c.name, c.id
        """,
        (student_id,),
    ).fetchall()
    return [ClassSummary(*row) for row in rows]


def get_class_for_student(
    conn: psycopg.Connection, student_id: int, class_id: int
) -> ClassSummary | None:
    """The class, if it is active and the student is enrolled in it; otherwise None."""
    row = conn.execute(
        _CLASS_SUMMARY_SELECT
        + """
        WHERE e.student_id = %s AND c.id = %s AND c.active = TRUE
        """,
        (student_id, class_id),
    ).fetchone()
    return ClassSummary(*row) if row else None


# FR-85: the class a student page is about, from the id in its URL, and that class's
# language. Only the student's own class counts (enrolled, or their own submission), so
# the language of a refused page tells nothing about a class that is not theirs.
_PAGE_CLASS_LANGUAGE: dict[str, LiteralString] = {
    "class_id": """
        SELECT c.ui_language
        FROM classes AS c
        JOIN enrollments AS e ON e.class_id = c.id AND e.student_id = %(student_id)s
        WHERE c.id = %(id)s
    """,
    "assignment_id": """
        SELECT c.ui_language
        FROM assignments AS a
        JOIN classes AS c ON c.id = a.class_id
        JOIN enrollments AS e ON e.class_id = c.id AND e.student_id = %(student_id)s
        WHERE a.id = %(id)s
    """,
    "submission_id": """
        SELECT c.ui_language
        FROM submissions AS s
        JOIN assignments AS a ON a.id = s.assignment_id
        JOIN classes AS c ON c.id = a.class_id
        WHERE s.id = %(id)s AND s.student_id = %(student_id)s
    """,
}


PAGE_CLASS_ID_NAMES = tuple(_PAGE_CLASS_LANGUAGE)


def get_page_class_language(
    conn: psycopg.Connection, student_id: int, id_name: str, id_value: int
) -> str | None:
    """The language of the class that a student page's id belongs to (FR-85).

    id_name is one of PAGE_CLASS_ID_NAMES. None when the id is not the student's.
    """
    row = conn.execute(
        _PAGE_CLASS_LANGUAGE[id_name], {"student_id": student_id, "id": id_value}
    ).fetchone()
    return str(row[0]) if row else None


def get_student_class_languages(conn: psycopg.Connection, student_id: int) -> set[str]:
    """The languages of the active classes the student is in, the ones they see (FR-85)."""
    rows = conn.execute(
        """
        SELECT DISTINCT c.ui_language
        FROM enrollments AS e
        JOIN classes AS c ON c.id = e.class_id
        WHERE e.student_id = %s AND c.active = TRUE
        """,
        (student_id,),
    ).fetchall()
    return {str(row[0]) for row in rows}


def set_class_ui_language(
    conn: psycopg.Connection, class_id: int, ui_language: str
) -> bool:
    """Store the language a class's students see (FR-85).

    Returns False if no class has this ID. The caller has checked the value and who may
    do this, and owns the transaction.
    """
    cursor = conn.execute(
        "UPDATE classes SET ui_language = %s WHERE id = %s", (ui_language, class_id)
    )
    return cursor.rowcount == 1


def is_student_enrolled(
    conn: psycopg.Connection, student_id: int, class_id: int
) -> bool:
    """Check if a student is enrolled in a class."""
    row = conn.execute(
        """
        SELECT 1
        FROM enrollments
        WHERE student_id = %s AND class_id = %s
        """,
        (student_id, class_id),
    ).fetchone()
    return row is not None


@dataclass(frozen=True)
class Class:
    """A class row from the database."""

    id: int
    teacher_id: int
    name: str
    class_code: str
    active: bool
    created_at: datetime.datetime


def insert_class(
    conn: psycopg.Connection, teacher_id: int, name: str, class_code: str
) -> Class:
    """Create a new class with this name for the teacher with this ID.

    Returns the newly created class. Raises RuntimeError if the insert fails. The caller owns the transaction and decides whether to commit.
    """
    row = conn.execute(
        """
        INSERT INTO classes (teacher_id, name, class_code)
        VALUES (%s, %s, %s)
        RETURNING id, teacher_id, name, class_code, active, created_at
        """,
        (teacher_id, name, class_code),
    ).fetchone()

    if row is None:
        raise RuntimeError("Failed to insert class into the database")

    return Class(
        id=row[0],
        teacher_id=row[1],
        name=row[2],
        class_code=row[3],
        active=row[4],
        created_at=row[5],
    )


def get_class_id_by_code(conn: psycopg.Connection, class_code: str) -> int | None:
    """Get the ID of the class with this code, or None if there is no such class."""
    row = conn.execute(
        "SELECT id FROM classes WHERE class_code = %s", (class_code,)
    ).fetchone()
    return int(row[0]) if row else None


def set_class_active(conn: psycopg.Connection, class_id: int, active: bool) -> bool:
    """Deactivate or reactivate a class (FR-4).

    Returns False if no class has this ID. Setting the state it already has is not an
    error. The caller checks who may do this and owns the transaction.
    """
    cursor = conn.execute(
        "UPDATE classes SET active = %s WHERE id = %s", (active, class_id)
    )
    return cursor.rowcount == 1


def set_class_languages(
    conn: psycopg.Connection, class_id: int, languages: list[str]
) -> bool:
    """Store the languages a class allows (FR-52); empty allows all.

    Returns False if no class has this ID. The caller has checked the names against the
    configuration and who may do this, and owns the transaction.
    """
    cursor = conn.execute(
        "UPDATE classes SET languages = %s WHERE id = %s", (languages, class_id)
    )
    return cursor.rowcount == 1
