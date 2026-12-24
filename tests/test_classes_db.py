"""get_classes_for_student: which classes the dashboard lists."""

import psycopg
from db_helpers import insert_class, insert_student

from hintrun.db_classes import (
    enroll_student,
    get_class_for_student,
    get_class_id_by_code,
    get_classes_for_student,
)


def _rename_class(db: psycopg.Connection, class_id: int, name: str) -> None:
    db.execute("UPDATE classes SET name = %s WHERE id = %s", (name, class_id))


def _add_class_like(db: psycopg.Connection, class_id: int, code: str, name: str) -> int:
    # insert_class creates a teacher per call and teacher emails are unique, so a
    # second class has to reuse the first class's teacher.
    row = db.execute(
        "INSERT INTO classes (teacher_id, name, class_code) "
        "SELECT teacher_id, %s, %s FROM classes WHERE id = %s RETURNING id",
        (name, code, class_id),
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_student_with_no_enrollments_gets_an_empty_list(db: psycopg.Connection) -> None:
    insert_class(db)
    student_id = insert_student(db)

    assert get_classes_for_student(db, student_id) == []


def test_student_sees_the_classes_they_joined(db: psycopg.Connection) -> None:
    class_id = insert_class(db, "AAAAAAAAAA")
    _rename_class(db, class_id, "3a Informatika")
    student_id = insert_student(db)
    enroll_student(db, student_id, class_id)

    result = get_classes_for_student(db, student_id)

    assert [(c.id, c.name, c.class_code) for c in result] == [
        (class_id, "3a Informatika", "AAAAAAAAAA")
    ]
    assert result[0].teacher_name  # the class's teacher, for S-3


def test_other_students_classes_are_not_listed(db: psycopg.Connection) -> None:
    class_id = insert_class(db)
    mine = insert_student(db, "student1")
    theirs = insert_student(db, "student2")
    enroll_student(db, theirs, class_id)

    assert get_classes_for_student(db, mine) == []


def test_only_joined_classes_are_listed(db: psycopg.Connection) -> None:
    joined = insert_class(db, "AAAAAAAAAA")
    _add_class_like(
        db, joined, "BBBBBBBBBB", "Other"
    )  # exists, but the student never joined it
    student_id = insert_student(db)
    enroll_student(db, student_id, joined)

    result = get_classes_for_student(db, student_id)

    assert [c.id for c in result] == [joined]


def test_inactive_class_is_not_listed(db: psycopg.Connection) -> None:
    class_id = insert_class(db)
    student_id = insert_student(db)
    enroll_student(db, student_id, class_id)
    db.execute("UPDATE classes SET active = FALSE WHERE id = %s", (class_id,))

    assert get_classes_for_student(db, student_id) == []


def test_classes_are_ordered_by_name(db: psycopg.Connection) -> None:
    # Created in the opposite order of their names, so id order would fail.
    second = insert_class(db, "AAAAAAAAAA")
    _rename_class(db, second, "Zadnji")
    first = _add_class_like(db, second, "BBBBBBBBBB", "Prvi")
    student_id = insert_student(db)
    enroll_student(db, student_id, second)
    enroll_student(db, student_id, first)

    result = get_classes_for_student(db, student_id)

    assert [c.name for c in result] == ["Prvi", "Zadnji"]


def test_class_id_is_found_by_code_and_unknown_code_gives_none(
    db: psycopg.Connection,
) -> None:
    class_id = insert_class(db, "ABCDE23456")

    assert get_class_id_by_code(db, "ABCDE23456") == class_id
    assert get_class_id_by_code(db, "ZZZZZ99999") is None


def test_single_class_lookup_needs_enrollment_and_an_active_class(
    db: psycopg.Connection,
) -> None:
    class_id = insert_class(db)
    member = insert_student(db, "student1")
    outsider = insert_student(db, "student2")
    enroll_student(db, member, class_id)

    found = get_class_for_student(db, member, class_id)
    assert found is not None and found.id == class_id
    assert get_class_for_student(db, outsider, class_id) is None

    db.execute("UPDATE classes SET active = FALSE WHERE id = %s", (class_id,))
    assert get_class_for_student(db, member, class_id) is None
