import datetime

import psycopg
from db_helpers import insert_class, insert_student

from hintrun.db_assignments import (
    get_assignments_for_class,
    insert_assignment,
    set_assignment_open,
)

DAY = datetime.date(2026, 12, 18)


def add_assignment(db: psycopg.Connection, class_id: int, title: str = "A1") -> int:
    row = db.execute(
        """
        INSERT INTO assignments (
            class_id, title, description, test_file, time_limit_ms, memory_limit_mb,
            first_opened_at
        )
        VALUES (%s, %s, 'Opis.', E'cases:\\n- name: a\\n  expected_output: x\\n', 1000, 64,
                NOW())
        RETURNING id
        """,
        (class_id, title),
    ).fetchone()
    assert row is not None
    return int(row[0])


def add_submission(
    db: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    status: str = "queued",
    created_at: datetime.datetime | None = None,
) -> int:
    # COALESCE keeps the column default (NOW()) when a test doesn't care about time.
    row = db.execute(
        """
        INSERT INTO submissions (
            assignment_id, student_id, code, status, created_at
        )
        VALUES (%s, %s, '', %s, COALESCE(%s, CURRENT_TIMESTAMP))
        RETURNING id
        """,
        (assignment_id, student_id, status, created_at),
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_assignment_without_submissions_still_appears(db: psycopg.Connection) -> None:
    class_id = insert_class(db)
    student_id = insert_student(db, "student1")
    add_assignment(db, class_id)

    result = get_assignments_for_class(db, class_id, student_id)
    assert len(result) == 1
    assert result[0].submission_id is None


def test_latest_submission_is_chosen_by_created_at_not_by_id(
    db: psycopg.Connection,
) -> None:
    class_id = insert_class(db)
    student_id = insert_student(db, "student1")
    assignment_id = add_assignment(db, class_id)
    now = datetime.datetime.now(datetime.UTC)

    # Lower id but newer time: this one is the latest attempt. If the query sorted
    # by id, the second row would win and the test would go red.
    newer = add_submission(
        db, assignment_id, student_id, status="queued", created_at=now
    )
    add_submission(
        db,
        assignment_id,
        student_id,
        status="failed",
        created_at=now - datetime.timedelta(hours=1),
    )

    result = get_assignments_for_class(db, class_id, student_id)

    assert len(result) == 1
    assert result[0].submission_id == newer
    assert result[0].submission_status == "queued"


def test_other_students_submissions_are_not_returned(db: psycopg.Connection) -> None:
    class_id = insert_class(db)
    student1_id = insert_student(db, "student1")
    student2_id = insert_student(db, "student2")
    assignment_id = add_assignment(db, class_id)

    sub1_id = add_submission(db, assignment_id, student1_id, status="failed")
    sub2_id = add_submission(db, assignment_id, student2_id, status="queued")

    result1 = get_assignments_for_class(db, class_id, student1_id)
    result2 = get_assignments_for_class(db, class_id, student2_id)

    assert len(result1) == 1
    assert result1[0].submission_id == sub1_id

    assert len(result2) == 1
    assert result2[0].submission_id == sub2_id


def test_insert_assignment_stores_the_row_and_returns_it(
    db: psycopg.Connection,
) -> None:
    class_id = insert_class(db)

    record = insert_assignment(
        db,
        class_id,
        "Sum of two numbers",
        "Read two integers and print their sum.",
        "print(sum(map(int, input().split())))",
        "cases: []",
        2000,
        128,
    )

    # Read back with a separate query: the returned record alone would not show
    # that the right values reached the right columns.
    row = db.execute(
        """
        SELECT class_id, title, description, reference_solution, test_file,
               time_limit_ms, memory_limit_mb, open
        FROM assignments WHERE id = %s
        """,
        (record.id,),
    ).fetchone()
    assert row == (
        class_id,
        "Sum of two numbers",
        "Read two integers and print their sum.",
        "print(sum(map(int, input().split())))",
        "cases: []",
        2000,
        128,
        False,  # new assignments start closed
    )
    assert (record.class_id, record.title, record.reference_solution) == (
        class_id,
        "Sum of two numbers",
        "print(sum(map(int, input().split())))",
    )


def test_insert_assignment_without_a_reference_solution_stores_null(
    db: psycopg.Connection,
) -> None:
    class_id = insert_class(db)

    record = insert_assignment(
        db, class_id, "A1", "Do it.", None, "cases: []", 1000, 64
    )

    assert record.reference_solution is None
    row = db.execute(
        "SELECT reference_solution FROM assignments WHERE id = %s", (record.id,)
    ).fetchone()
    assert row == (None,)


def is_open(db: psycopg.Connection, assignment_id: int) -> bool:
    row = db.execute(
        "SELECT open FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row is not None
    return bool(row[0])


def test_set_assignment_open_opens_and_closes_it(db: psycopg.Connection) -> None:
    assignment_id = add_assignment(db, insert_class(db))
    assert is_open(db, assignment_id) is False  # new assignments start closed

    assert set_assignment_open(db, assignment_id, True, DAY) is True
    assert is_open(db, assignment_id) is True

    assert set_assignment_open(db, assignment_id, False, DAY) is True
    assert is_open(db, assignment_id) is False


def test_set_assignment_open_twice_is_not_an_error(db: psycopg.Connection) -> None:
    assignment_id = add_assignment(db, insert_class(db))

    assert set_assignment_open(db, assignment_id, True, DAY) is True
    assert set_assignment_open(db, assignment_id, True, DAY) is True
    assert is_open(db, assignment_id) is True


def test_set_assignment_open_for_an_unknown_id_returns_false(
    db: psycopg.Connection,
) -> None:
    assignment_id = add_assignment(db, insert_class(db))

    assert set_assignment_open(db, assignment_id + 1000, True, DAY) is False

    assert is_open(db, assignment_id) is False


def test_set_assignment_open_changes_only_the_named_assignment(
    db: psycopg.Connection,
) -> None:
    class_id = insert_class(db)
    target = add_assignment(db, class_id, title="A1")
    other = add_assignment(db, class_id, title="A2")

    set_assignment_open(db, target, True, DAY)

    assert is_open(db, target) is True
    assert is_open(db, other) is False
