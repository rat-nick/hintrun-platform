"""Row builders shared by the schema and queue tests.

Each helper inserts the minimum parent rows a test needs and returns the new id.
None of them commit: the caller decides whether the rows stay or roll back.
"""

import psycopg

SAMPLE_CLASS_CODE = "0X0X0X0X0X"


def insert_teacher(conn: psycopg.Connection) -> int:
    row = conn.execute(
        """
        INSERT INTO teachers (email, name, password_hash)
        VALUES ('teacher@example.com', 'Teacher One', 'hashed_password')
        RETURNING id
        """
    ).fetchone()
    assert row is not None
    return int(row[0])


def insert_class(conn: psycopg.Connection, class_code: str = SAMPLE_CLASS_CODE) -> int:
    row = conn.execute(
        """
        INSERT INTO classes (teacher_id, name, class_code)
        VALUES (%s, 'Math 101', %s)
        RETURNING id
        """,
        (insert_teacher(conn), class_code),
    ).fetchone()
    assert row is not None
    return int(row[0])


def insert_student(conn: psycopg.Connection, username: str = "2024-1a-01") -> int:
    row = conn.execute(
        """
        INSERT INTO students (username, name, password_hash)
        VALUES (%s, 'Student One', 'hashed_password')
        RETURNING id
        """,
        (username,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def insert_assignment(
    conn: psycopg.Connection, test_file: str = "cases: []", is_open: bool = False
) -> int:
    row = conn.execute(
        """
        INSERT INTO assignments (
            class_id, title, description, test_file, time_limit_ms, memory_limit_mb, open
        )
        VALUES (%s, 'Sum two numbers', 'Read two numbers and print their sum.',
                %s, 1000, 128, %s)
        RETURNING id
        """,
        (insert_class(conn), test_file, is_open),
    ).fetchone()
    assert row is not None
    return int(row[0])


def insert_submission(
    conn: psycopg.Connection,
    test_file: str = "cases: []",
    code: str = "print(1)",
    language: str = "python",
) -> tuple[int, int]:
    """Returns (submission_id, student_id)."""
    student_id = insert_student(conn)
    row = conn.execute(
        """
        INSERT INTO submissions (assignment_id, student_id, code, language)
        VALUES (%s, %s, %s, %s)
        RETURNING id
        """,
        (insert_assignment(conn, test_file), student_id, code, language),
    ).fetchone()
    assert row is not None
    return int(row[0]), student_id


def insert_hint(
    conn: psycopg.Connection,
    submission_id: int,
    *,
    text: str | None = "Check your loop condition.",
    target_test: str | None = "case_1",
    error_reason: str | None = None,
    cost: str | None = None,
    currency: str | None = None,
    leak_check_passed: bool = False,
    leak_check_reason: str | None = None,
    attempts: int = 1,
) -> int:
    row = conn.execute(
        """
        INSERT INTO hints (
            submission_id, text, target_test, prompt_version, model,
            error_reason, cost, currency, leak_check_passed, leak_check_reason, attempts
        )
        VALUES (%s, %s, %s, 'v1', 'test-model', %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            submission_id,
            text,
            target_test,
            error_reason,
            cost,
            currency,
            leak_check_passed,
            leak_check_reason,
            attempts,
        ),
    ).fetchone()
    assert row is not None
    return int(row[0])
