"""Seed helpers for the teacher and admin page tests. They commit, like web_helpers,
because the routes read through their own connection. The `db` fixture truncates."""

import psycopg
from web_helpers import seed_class, seed_student, seed_teacher

from hintrun.test_case_form import CaseRow, to_test_file

OTHER_EMAIL = "other@example.com"
TEST_FILE = to_test_file(
    [
        CaseRow("visible one", False, "1", "1"),
        CaseRow("SECRET_HIDDEN_CASE", True, "2", "2"),
    ]
)


def make_admin(db: psycopg.Connection, teacher_id: int) -> None:
    db.execute("UPDATE teachers SET is_admin = TRUE WHERE id = %s", (teacher_id,))
    db.commit()


def teacher_id_of(db: psycopg.Connection, email: str) -> int:
    row = db.execute("SELECT id FROM teachers WHERE email = %s", (email,)).fetchone()
    assert row is not None
    return int(row[0])


def seed_assignment(
    db: psycopg.Connection, class_id: int, test_file: str = TEST_FILE
) -> int:
    row = db.execute(
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb, open) "
        "VALUES (%s, 'Zbir', 'Saberi brojeve.', %s, 1000, 128, TRUE) RETURNING id",
        (class_id, test_file),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def enroll(db: psycopg.Connection, student_id: int, class_id: int) -> None:
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
        (student_id, class_id),
    )
    db.commit()


def seed_submission(
    db: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    outcomes: dict[str, str] | None = None,
    code: str = "print(input())",
) -> int:
    """A checked submission with one result row per case in `outcomes` (name -> outcome).

    No outcomes means the submission is still queued.
    """
    status = "done" if outcomes else "queued"
    row = db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status) "
        "VALUES (%s, %s, %s, %s) RETURNING id",
        (assignment_id, student_id, code, status),
    ).fetchone()
    assert row is not None
    submission_id = int(row[0])
    for name, outcome in (outcomes or {}).items():
        db.execute(
            "INSERT INTO test_results (submission_id, test_name, outcome, output, "
            "duration_ms, hidden) VALUES (%s, %s, %s, 'out', 5, %s)",
            (submission_id, name, outcome, name.startswith("SECRET")),
        )
    db.commit()
    return submission_id


def seed_class_with_student(
    db: psycopg.Connection, teacher_id: int, code: str, username: str
) -> tuple[int, int]:
    """A class of this teacher with one enrolled student. Returns (class_id, student_id)."""
    class_id = seed_class(db, teacher_id=teacher_id, code=code)
    student_id = seed_student(db, username=username)
    enroll(db, student_id, class_id)
    return class_id, student_id


def seed_other_teacher(db: psycopg.Connection) -> int:
    return seed_teacher(db, email=OTHER_EMAIL)


def add_hint(
    db: psycopg.Connection,
    submission_id: int,
    state: str,
    target: str = "visible one",
    text: str = "Pogledaj petlju.",
) -> int:
    """A hints row in `state` (shown, rejected by the code-block rule, or failed)."""
    if state == "failed":
        row = db.execute(
            "INSERT INTO hints (submission_id, error_reason, prompt_version, model, "
            "leak_check_passed, attempts) VALUES (%s, 'timeout', 'v2', 'm', FALSE, 1) "
            "RETURNING id",
            (submission_id,),
        ).fetchone()
    else:
        row = db.execute(
            "INSERT INTO hints (submission_id, text, target_test, prompt_version, "
            "model, leak_check_passed, leak_check_reason, attempts) "
            "VALUES (%s, %s, %s, 'v2', 'm', %s, %s, 1) RETURNING id",
            (
                submission_id,
                text,
                target,
                state == "shown",
                None if state == "shown" else "code_block",
            ),
        ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def rate(db: psycopg.Connection, hint_id: int, student_id: int, rating: str) -> None:
    db.execute(
        "INSERT INTO hint_ratings (student_id, hint_id, rating) VALUES (%s, %s, %s)",
        (student_id, hint_id, rating),
    )
    db.commit()
