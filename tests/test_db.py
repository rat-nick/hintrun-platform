import datetime

import psycopg
import psycopg.errors
import pytest
from db_helpers import insert_assignment, insert_student, insert_submission

from hintrun.db_assignments import set_assignment_open
from hintrun.db_classes import enroll_student
from hintrun.db_queue import fail_job, finish_job
from hintrun.db_submissions import (
    SubmissionStatus,
    create_submission,
    get_submission_status,
)
from hintrun.results import JudgeResult

CLAIMED_ATTEMPTS = 1
LIMITS = {"time_limit_ms": 2000, "memory_limit_mb": 64}


def _result(name: str, outcome: str = "passed") -> JudgeResult:
    return JudgeResult(
        name=name,
        outcome=outcome,  # type: ignore[arg-type]
        output=None,
        duration_ms=5,
    )


def _claimed_submission(conn: psycopg.Connection) -> int:
    """A submission in the state claim_job leaves it in: running, first attempt."""
    submission_id, _ = insert_submission(conn)
    conn.execute(
        "UPDATE submissions SET status = 'running', attempts = %s WHERE id = %s",
        (CLAIMED_ATTEMPTS, submission_id),
    )
    return submission_id


def _status(conn: psycopg.Connection, submission_id: int) -> tuple[str, bool]:
    row = conn.execute(
        "SELECT status, finished_at IS NOT NULL FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def _stored_names(conn: psycopg.Connection, submission_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT test_name FROM test_results WHERE submission_id = %s ORDER BY test_name",
        (submission_id,),
    ).fetchall()
    return [row[0] for row in rows]


def test_finish_job_stores_every_result_and_marks_done(
    conn: psycopg.Connection,
) -> None:
    submission_id = _claimed_submission(conn)

    written = finish_job(
        conn,
        submission_id,
        CLAIMED_ATTEMPTS,
        [_result("a"), _result("b", "failed")],
        **LIMITS,
    )

    assert written is True
    assert _stored_names(conn, submission_id) == ["a", "b"]
    assert _status(conn, submission_id) == ("done", True)


def test_finish_job_stores_outcome_and_duration(conn: psycopg.Connection) -> None:
    submission_id = _claimed_submission(conn)

    finish_job(conn, submission_id, CLAIMED_ATTEMPTS, [_result("a", "tle")], **LIMITS)

    row = conn.execute(
        "SELECT outcome, duration_ms FROM test_results WHERE submission_id = %s",
        (submission_id,),
    ).fetchone()
    assert row == ("tle", 5)


def test_finish_job_stores_the_limits_the_run_used_and_each_peak(
    conn: psycopg.Connection,
) -> None:
    # FR-42: the assignment's limits can change later; the submission keeps its own.
    submission_id = _claimed_submission(conn)
    measured = JudgeResult(
        name="a", outcome="correct_mle", output=None, duration_ms=5, peak_memory_kb=900
    )

    finish_job(
        conn,
        submission_id,
        CLAIMED_ATTEMPTS,
        [measured, _result("b")],
        time_limit_ms=3000,
        memory_limit_mb=16,
    )

    limits = conn.execute(
        "SELECT time_limit_ms, memory_limit_mb FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert limits == (3000, 16)
    peaks = conn.execute(
        "SELECT test_name, outcome, peak_memory_kb FROM test_results "
        "WHERE submission_id = %s ORDER BY test_name",
        (submission_id,),
    ).fetchall()
    assert peaks == [("a", "correct_mle", 900), ("b", "passed", None)]


def test_finish_job_stores_stderr_tail_and_hidden_flag(
    conn: psycopg.Connection,
) -> None:
    submission_id = _claimed_submission(conn)
    crashed = JudgeResult(
        name="a",
        outcome="error",
        output="",
        duration_ms=5,
        hidden=True,
        stderr_tail="ZeroDivisionError: division by zero",
    )

    finish_job(conn, submission_id, CLAIMED_ATTEMPTS, [crashed, _result("b")], **LIMITS)

    rows = conn.execute(
        """
        SELECT test_name, hidden, stderr_tail
        FROM test_results
        WHERE submission_id = %s
        ORDER BY test_name
        """,
        (submission_id,),
    ).fetchall()
    assert rows == [
        ("a", True, "ZeroDivisionError: division by zero"),
        ("b", False, None),
    ]


def test_finish_job_is_all_or_nothing(conn: psycopg.Connection) -> None:
    submission_id = _claimed_submission(conn)

    # Same name twice violates UNIQUE (submission_id, test_name) on the second row.
    with pytest.raises(psycopg.errors.UniqueViolation):
        finish_job(
            conn,
            submission_id,
            CLAIMED_ATTEMPTS,
            [_result("same"), _result("same")],
            **LIMITS,
        )

    assert _stored_names(conn, submission_id) == []
    assert _status(conn, submission_id) == ("running", False)


def test_finish_job_rejects_empty_results(conn: psycopg.Connection) -> None:
    submission_id = _claimed_submission(conn)

    with pytest.raises(ValueError, match="empty"):
        finish_job(conn, submission_id, CLAIMED_ATTEMPTS, [], **LIMITS)

    assert _status(conn, submission_id) == ("running", False)


def test_finish_job_discards_result_when_job_was_reclaimed(
    conn: psycopg.Connection,
) -> None:
    submission_id = _claimed_submission(conn)
    # Another worker claimed the job after our lease ran out: attempts moved on.
    conn.execute(
        "UPDATE submissions SET attempts = attempts + 1 WHERE id = %s", (submission_id,)
    )

    written = finish_job(
        conn, submission_id, CLAIMED_ATTEMPTS, [_result("a")], **LIMITS
    )

    assert written is False
    assert _stored_names(conn, submission_id) == []
    assert _status(conn, submission_id) == ("running", False)


def test_finish_job_does_not_overwrite_a_failed_job(conn: psycopg.Connection) -> None:
    submission_id = _claimed_submission(conn)
    conn.execute(
        "UPDATE submissions SET status = 'failed', finished_at = NOW() WHERE id = %s",
        (submission_id,),
    )

    written = finish_job(
        conn, submission_id, CLAIMED_ATTEMPTS, [_result("a")], **LIMITS
    )

    assert written is False
    assert _stored_names(conn, submission_id) == []
    assert _status(conn, submission_id) == ("failed", True)


def test_fail_job_marks_failed_with_fixed_reason(conn: psycopg.Connection) -> None:
    submission_id = _claimed_submission(conn)

    written = fail_job(conn, submission_id, CLAIMED_ATTEMPTS, "invalid test file")

    assert written is True
    row = conn.execute(
        "SELECT status, error_reason, finished_at IS NOT NULL FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert row == ("failed", "invalid test file", True)


def test_fail_job_ignores_a_reclaimed_job(conn: psycopg.Connection) -> None:
    submission_id = _claimed_submission(conn)
    conn.execute(
        "UPDATE submissions SET attempts = attempts + 1 WHERE id = %s", (submission_id,)
    )

    written = fail_job(conn, submission_id, CLAIMED_ATTEMPTS, "invalid test file")

    assert written is False
    assert _status(conn, submission_id) == ("running", False)


def _enroll_in_class_of(
    conn: psycopg.Connection, student_id: int, assignment_id: int
) -> None:
    row = conn.execute(
        "SELECT class_id FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row is not None
    enroll_student(conn, student_id, row[0])


def _submission_count(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT count(*) FROM submissions").fetchone()
    assert row is not None
    return int(row[0])


def test_create_submission_returns_none_for_closed_assignment(
    conn: psycopg.Connection,
) -> None:
    assignment_id = insert_assignment(conn, is_open=False)
    student_id = insert_student(conn)
    _enroll_in_class_of(conn, student_id, assignment_id)

    submission_id = create_submission(conn, assignment_id, student_id, "print('Hello')")

    assert submission_id is None
    assert _submission_count(conn) == 0


def test_closing_and_opening_an_assignment_changes_whether_students_can_submit(
    conn: psycopg.Connection,
) -> None:
    # Ties the flag the teacher commands toggle to the flag the submit query reads.
    assignment_id = insert_assignment(conn, is_open=True)
    student_id = insert_student(conn)
    _enroll_in_class_of(conn, student_id, assignment_id)
    assert create_submission(conn, assignment_id, student_id, "x = 1") is not None

    day = datetime.date(2026, 12, 18)
    set_assignment_open(conn, assignment_id, False, day)
    assert create_submission(conn, assignment_id, student_id, "x = 2") is None

    set_assignment_open(conn, assignment_id, True, day)
    assert create_submission(conn, assignment_id, student_id, "x = 3") is not None


def test_create_submission_returns_none_for_nonexistent_assignment(
    conn: psycopg.Connection,
) -> None:
    student_id = insert_student(conn)

    submission_id = create_submission(conn, 999999, student_id, "print('Hello')")

    assert submission_id is None
    assert _submission_count(conn) == 0


def test_create_submission_returns_none_when_student_is_not_enrolled(
    conn: psycopg.Connection,
) -> None:
    assignment_id = insert_assignment(conn, is_open=True)
    student_id = insert_student(conn)  # exists, open assignment, but never enrolled

    submission_id = create_submission(conn, assignment_id, student_id, "print('Hello')")

    assert submission_id is None
    assert _submission_count(conn) == 0


def test_another_students_enrollment_does_not_let_this_student_submit(
    conn: psycopg.Connection,
) -> None:
    # The class has an enrollment, just not this student's: only the student filter
    # in the query stops the insert. An empty enrollments table would hide its absence.
    assignment_id = insert_assignment(conn, is_open=True)
    enrolled = insert_student(conn, "2024-1a-01")
    outsider = insert_student(conn, "2024-1a-02")
    _enroll_in_class_of(conn, enrolled, assignment_id)

    submission_id = create_submission(conn, assignment_id, outsider, "print('Hello')")

    assert submission_id is None
    assert _submission_count(conn) == 0


def test_create_submission_queues_submission_for_open_assignment(
    conn: psycopg.Connection,
) -> None:
    assignment_id = insert_assignment(conn, is_open=True)
    student_id = insert_student(conn)
    _enroll_in_class_of(conn, student_id, assignment_id)

    queued = create_submission(conn, assignment_id, student_id, "print('Hello')")

    assert queued is not None
    # Read every column back: both ids are integers, so swapped arguments would not
    # raise an error, they would store the wrong values.
    row = conn.execute(
        "SELECT assignment_id, student_id, code, status FROM submissions WHERE id = %s",
        (queued.id,),
    ).fetchone()
    assert row == (assignment_id, student_id, "print('Hello')", "queued")


def _stored_settings(
    conn: psycopg.Connection, submission_id: int
) -> tuple[object, ...]:
    row = conn.execute(
        "SELECT editor_completion, hints_enabled FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def _set_settings(conn: psycopg.Connection, assignment_id: int, on: bool) -> None:
    conn.execute(
        "UPDATE assignments SET editor_completion = %s, hints_enabled = %s "
        "WHERE id = %s",
        (on, on, assignment_id),
    )


def test_a_submission_records_the_settings_it_was_sent_under(
    conn: psycopg.Connection,
) -> None:
    """FR-93, FR-96: the insert copies the assignment's completion and hints
    settings; a later flip changes only the submissions sent after it."""
    assignment_id = insert_assignment(conn, is_open=True)
    student_id = insert_student(conn)
    _enroll_in_class_of(conn, student_id, assignment_id)

    _set_settings(conn, assignment_id, False)
    off = create_submission(conn, assignment_id, student_id, "x = 1")
    _set_settings(conn, assignment_id, True)
    on = create_submission(conn, assignment_id, student_id, "x = 2")
    _set_settings(conn, assignment_id, False)

    assert off is not None and on is not None
    assert (off.editor_completion, off.hints_enabled) == (False, False)
    assert (on.editor_completion, on.hints_enabled) == (True, True)
    assert _stored_settings(conn, off.id) == (False, False)
    assert _stored_settings(conn, on.id) == (True, True)


def test_get_submission_status_returns_none_for_nonexistent_submission(
    conn: psycopg.Connection,
) -> None:
    assert get_submission_status(conn, 999999) is None


def test_get_submission_status_for_queued_submission(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)

    assert get_submission_status(conn, submission_id) == SubmissionStatus(
        status="queued", error_reason=None, test_results=None
    )


def test_get_submission_status_for_failed_submission_has_error_reason(
    conn: psycopg.Connection,
) -> None:
    submission_id = _claimed_submission(conn)
    fail_job(conn, submission_id, CLAIMED_ATTEMPTS, "invalid test file")

    assert get_submission_status(conn, submission_id) == SubmissionStatus(
        status="failed", error_reason="invalid test file", test_results=None
    )


def test_get_submission_status_for_done_submission_includes_results(
    conn: psycopg.Connection,
) -> None:
    submission_id = _claimed_submission(conn)
    finish_job(
        conn,
        submission_id,
        CLAIMED_ATTEMPTS,
        [_result("a"), _result("b", "failed")],
        **LIMITS,
    )

    status = get_submission_status(conn, submission_id)

    assert status is not None
    assert (status.status, status.error_reason) == ("done", None)
    # sorted(): the query has no ORDER BY, so the row order is not guaranteed.
    assert status.test_results is not None
    assert sorted(status.test_results, key=lambda r: r.name) == [
        _result("a"),
        _result("b", "failed"),
    ]
