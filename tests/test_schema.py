import psycopg
import pytest
from db_helpers import (
    SAMPLE_CLASS_CODE,
    insert_assignment,
    insert_class,
    insert_hint,
    insert_student,
    insert_submission,
)
from fresh_db import DOWN_MARKER, MIGRATIONS_DIR
from psycopg import sql

from hintrun.leak_check import LeakReason


def test_insert_duplicate_teacher_emails(conn: psycopg.Connection) -> None:
    conn.execute(
        """
        INSERT INTO teachers (email, name, password_hash)
        VALUES
            ('teacher@example.com', 'Teacher One', 'hashed_password');
        """
    )
    with pytest.raises(psycopg.errors.UniqueViolation) as exc:
        conn.execute(
            """
            INSERT INTO teachers (email, name, password_hash)
            VALUES
                ('TEACHER@example.com', 'Teacher One', 'hashed_password');
            """
        )
    assert exc.value.diag.constraint_name == "idx_teachers_email_lower"


def test_insert_class_with_nonexistent_teacher(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation) as exc:
        conn.execute(
            """
            INSERT INTO classes (name, teacher_id, class_code)
            VALUES
                ('Math 101', 0, %s);
            """,
            (SAMPLE_CLASS_CODE,),
        )
    assert exc.value.diag.constraint_name == "classes_teacher_id_fkey"


# Everything below follows the pattern of the two tests above: one valid setup,
# then one statement that must be rejected, then an assertion on the exact constraint.
# The insert_* helpers in db_helpers.py create the minimum parent rows a test needs.


# --- classes, students, assignments ---


@pytest.mark.parametrize("class_code", ["SHORT1234", "lowercase1", "BAD-CODE!!"])
def test_class_code_must_be_ten_uppercase_alphanumerics(
    conn: psycopg.Connection, class_code: str
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_class(conn, class_code)
    assert exc.value.diag.constraint_name == "classes_class_code_format"


def test_duplicate_class_code(conn: psycopg.Connection) -> None:
    insert_class(conn)
    with pytest.raises(psycopg.errors.UniqueViolation) as exc:
        conn.execute(
            "INSERT INTO classes (teacher_id, name, class_code) "
            "SELECT teacher_id, 'Math 102', class_code FROM classes"
        )
    assert exc.value.diag.constraint_name == "classes_class_code_key"


def test_duplicate_student_username_ignores_case(conn: psycopg.Connection) -> None:
    insert_student(conn, "Alice")
    with pytest.raises(psycopg.errors.UniqueViolation) as exc:
        insert_student(conn, "ALICE")
    assert exc.value.diag.constraint_name == "idx_students_username_lower"


@pytest.mark.parametrize("column", ["time_limit_ms", "memory_limit_mb"])
def test_assignment_limits_must_be_positive(
    conn: psycopg.Connection, column: str
) -> None:
    assignment_id = insert_assignment(conn)
    # sql.Identifier quotes the column safely; plain f-string SQL is banned here.
    update = sql.SQL("UPDATE assignments SET {} = 0 WHERE id = %s").format(
        sql.Identifier(column)
    )
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(update, (assignment_id,))
    assert exc.value.diag.constraint_name == f"assignments_{column}_check"


def test_assignment_requires_a_description(conn: psycopg.Connection) -> None:
    class_id = insert_class(conn)
    with pytest.raises(psycopg.errors.NotNullViolation) as exc:
        conn.execute(
            "INSERT INTO assignments "
            "(class_id, title, description, test_file, time_limit_ms, memory_limit_mb) "
            "VALUES (%s, 'Sum two numbers', NULL, 'cases: []', 1000, 128)",
            (class_id,),
        )
    assert exc.value.diag.table_name == "assignments"
    assert exc.value.diag.column_name == "description"


# --- submissions and test results ---


def test_submission_defaults_to_queued_with_no_attempts(
    conn: psycopg.Connection,
) -> None:
    submission_id, _ = insert_submission(conn)
    row = conn.execute(
        "SELECT status, attempts FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row == ("queued", 0)


def test_submission_status_must_be_known(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(
            "UPDATE submissions SET status = 'paused' WHERE id = %s", (submission_id,)
        )
    assert exc.value.diag.constraint_name == "submissions_status_check"


def test_submission_code_is_limited_to_20000_characters(
    conn: psycopg.Connection,
) -> None:
    submission_id, _ = insert_submission(conn)
    conn.execute(
        "UPDATE submissions SET code = %s WHERE id = %s", ("x" * 20000, submission_id)
    )
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(
            "UPDATE submissions SET code = %s WHERE id = %s",
            ("x" * 20001, submission_id),
        )
    assert exc.value.diag.constraint_name == "submissions_code_check"


def test_submission_requires_a_student(conn: psycopg.Connection) -> None:
    assignment_id = insert_assignment(conn)
    with pytest.raises(psycopg.errors.NotNullViolation) as exc:
        conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code) "
            "VALUES (%s, NULL, 'print(1)')",
            (assignment_id,),
        )
    assert exc.value.diag.table_name == "submissions"
    assert exc.value.diag.column_name == "student_id"


def test_test_result_outcome_must_be_known(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(
            "INSERT INTO test_results (submission_id, test_name, outcome, duration_ms) "
            "VALUES (%s, 'case_1', 'exploded', 5)",
            (submission_id,),
        )
    assert exc.value.diag.constraint_name == "test_results_outcome_check"


def test_test_result_duration_cannot_be_negative(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(
            "INSERT INTO test_results (submission_id, test_name, outcome, duration_ms) "
            "VALUES (%s, 'case_1', 'passed', -1)",
            (submission_id,),
        )
    assert exc.value.diag.constraint_name == "test_results_duration_ms_check"


def test_test_result_accepts_correct_mle_with_a_peak(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)

    conn.execute(
        "INSERT INTO test_results "
        "(submission_id, test_name, outcome, duration_ms, peak_memory_kb) "
        "VALUES (%s, 'case_1', 'correct_mle', 5, 40000)",
        (submission_id,),
    )


def test_test_result_accepts_compile_error(conn: psycopg.Connection) -> None:
    # FR-55: a program that did not build gets this outcome on every test.
    submission_id, _ = insert_submission(conn)

    conn.execute(
        "INSERT INTO test_results (submission_id, test_name, outcome, duration_ms) "
        "VALUES (%s, 'case_1', 'compile_error', 0)",
        (submission_id,),
    )


def test_undoing_the_compile_error_migration_keeps_the_rows_as_errors(
    conn: psycopg.Connection,
) -> None:
    # Inside the test's transaction, which is rolled back: DDL is transactional.
    submission_id, _ = insert_submission(conn)
    conn.execute(
        "INSERT INTO test_results (submission_id, test_name, outcome, duration_ms) "
        "VALUES (%s, 'case_1', 'compile_error', 0)",
        (submission_id,),
    )
    migration = MIGRATIONS_DIR / "20261124120000_add_compile_error_outcome.sql"
    down_sql = migration.read_text().split(DOWN_MARKER, 1)[1]

    conn.execute(down_sql)

    row = conn.execute(
        "SELECT outcome FROM test_results WHERE submission_id = %s", (submission_id,)
    ).fetchone()
    assert row == ("error",)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO test_results (submission_id, test_name, outcome, duration_ms) "
            "VALUES (%s, 'case_2', 'compile_error', 0)",
            (submission_id,),
        )


def test_test_result_peak_memory_cannot_be_negative(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(
            "INSERT INTO test_results "
            "(submission_id, test_name, outcome, duration_ms, peak_memory_kb) "
            "VALUES (%s, 'case_1', 'passed', 5, -1)",
            (submission_id,),
        )
    assert exc.value.diag.constraint_name == "test_results_peak_memory_kb_check"


@pytest.mark.parametrize(
    ("column", "constraint"),
    [
        ("time_limit_ms", "submissions_time_limit_ms_check"),
        ("memory_limit_mb", "submissions_memory_limit_mb_check"),
    ],
)
def test_submission_limits_must_be_positive(
    conn: psycopg.Connection, column: str, constraint: str
) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(
            sql.SQL("UPDATE submissions SET {} = 0 WHERE id = %s").format(
                sql.Identifier(column)
            ),
            (submission_id,),
        )
    assert exc.value.diag.constraint_name == constraint


def test_test_result_name_is_unique_per_submission(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    insert_result = (
        "INSERT INTO test_results (submission_id, test_name, outcome, duration_ms) "
        "VALUES (%s, 'case_1', 'passed', 5)"
    )
    conn.execute(insert_result, (submission_id,))
    with pytest.raises(psycopg.errors.UniqueViolation) as exc:
        conn.execute(insert_result, (submission_id,))
    assert exc.value.diag.constraint_name == "test_results_submission_id_test_name_key"


# --- hints and ratings ---


def test_hint_with_text_and_no_error_is_accepted(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    insert_hint(conn, submission_id)


def test_failed_hint_with_error_reason_and_no_text_is_accepted(
    conn: psycopg.Connection,
) -> None:
    submission_id, _ = insert_submission(conn)
    insert_hint(
        conn, submission_id, text=None, target_test=None, error_reason="timeout"
    )


def test_hint_cannot_have_both_text_and_error_reason(
    conn: psycopg.Connection,
) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_hint(conn, submission_id, error_reason="timeout")
    assert exc.value.diag.constraint_name == "hints_error_xor_content"


def test_hint_must_have_either_text_or_error_reason(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_hint(conn, submission_id, text=None, target_test=None)
    assert exc.value.diag.constraint_name == "hints_error_xor_content"


def test_hint_error_reason_must_be_known(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_hint(
            conn, submission_id, text=None, target_test=None, error_reason="bored"
        )
    assert exc.value.diag.constraint_name == "hints_error_reason_check"


def test_hint_cost_requires_a_currency(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_hint(conn, submission_id, cost="0.0012000")
    assert exc.value.diag.constraint_name == "cost_requires_currency"


def test_failed_hint_cannot_pass_the_leak_check(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_hint(
            conn,
            submission_id,
            text=None,
            target_test=None,
            error_reason="provider_error",
            leak_check_passed=True,
        )
    assert exc.value.diag.constraint_name == "leak_check_requires_non_error_row"


# The enum and the CHECK are written separately, so these tests are what keeps them equal.
@pytest.mark.parametrize("reason", list(LeakReason))
def test_rejected_hint_accepts_every_leak_reason(
    conn: psycopg.Connection, reason: LeakReason
) -> None:
    submission_id, _ = insert_submission(conn)
    insert_hint(conn, submission_id, leak_check_reason=reason)


def test_leak_check_reason_must_be_known(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_hint(conn, submission_id, leak_check_reason="too_clever")
    assert exc.value.diag.constraint_name == "hints_leak_check_reason_values"


def test_passed_hint_cannot_have_a_leak_check_reason(
    conn: psycopg.Connection,
) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_hint(
            conn,
            submission_id,
            leak_check_passed=True,
            leak_check_reason=LeakReason.CODE_BLOCK,
        )
    assert exc.value.diag.constraint_name == "hints_leak_reason_only_when_rejected"


def test_failed_hint_cannot_have_a_leak_check_reason(
    conn: psycopg.Connection,
) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_hint(
            conn,
            submission_id,
            text=None,
            target_test=None,
            error_reason="timeout",
            leak_check_reason=LeakReason.CODE_BLOCK,
        )
    assert exc.value.diag.constraint_name == "hints_leak_reason_only_when_rejected"


def test_hint_needs_at_least_one_attempt(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_hint(conn, submission_id, attempts=0)
    assert exc.value.diag.constraint_name == "hints_attempts_check"


def test_submission_has_at_most_one_hint(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    insert_hint(conn, submission_id)
    with pytest.raises(psycopg.errors.UniqueViolation) as exc:
        insert_hint(conn, submission_id)
    assert exc.value.diag.constraint_name == "hints_submission_id_key"


def test_hint_rating_must_be_known(conn: psycopg.Connection) -> None:
    submission_id, student_id = insert_submission(conn)
    hint_id = insert_hint(conn, submission_id)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(
            "INSERT INTO hint_ratings (student_id, hint_id, rating) "
            "VALUES (%s, %s, 'meh')",
            (student_id, hint_id),
        )
    assert exc.value.diag.constraint_name == "hint_ratings_rating_check"


def test_student_rates_a_hint_only_once(conn: psycopg.Connection) -> None:
    submission_id, student_id = insert_submission(conn)
    hint_id = insert_hint(conn, submission_id)
    insert_rating = (
        "INSERT INTO hint_ratings (student_id, hint_id, rating) "
        "VALUES (%s, %s, 'helpful')"
    )
    conn.execute(insert_rating, (student_id, hint_id))
    with pytest.raises(psycopg.errors.UniqueViolation) as exc:
        conn.execute(insert_rating, (student_id, hint_id))
    assert exc.value.diag.constraint_name == "hint_ratings_hint_id_student_id_key"


def test_max_code_chars_in_settings_must_not_exceed_schema_value(
    conn: psycopg.Connection,
) -> None:
    # config.toml must stay the only place defaults live.
    from hintrun.config import load_settings

    settings = load_settings()
    max_code_chars = settings.submissions.max_code_chars
    insert_submission(conn, code="x" * max_code_chars)  # should succeed
    conn.rollback()  # undo the successful insert so the next one can fail
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        insert_submission(conn, code="x" * (max_code_chars + 1))  # should fail
    assert exc.value.diag.constraint_name == "submissions_code_check"
