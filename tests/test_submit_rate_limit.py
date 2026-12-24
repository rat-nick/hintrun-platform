"""FR-12: at most one submission per `cooldown_s` seconds per student."""

import logging
import threading

import psycopg
import pytest
from conftest import REPO_CONFIG
from db_helpers import insert_assignment, insert_student
from flask.testing import FlaskClient
from web_helpers import post_form
from werkzeug.test import TestResponse

from hintrun.config import load_settings
from hintrun.db_submissions import create_submission, seconds_until_next_submission

COOLDOWN_S = load_settings(REPO_CONFIG).submissions.cooldown_s


def _enroll(conn: psycopg.Connection, student_id: int, assignment_id: int) -> None:
    conn.execute(
        "INSERT INTO enrollments (class_id, student_id) "
        "SELECT class_id, %s FROM assignments WHERE id = %s",
        (student_id, assignment_id),
    )


def _age_submissions(conn: psycopg.Connection, seconds: int) -> None:
    """Moves every submission `seconds` into the past (NOW() is frozen in a test
    transaction, so waiting is not an option)."""
    conn.execute(
        "UPDATE submissions SET created_at = created_at - make_interval(secs => %s)",
        (seconds,),
    )


def _count(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM submissions").fetchone()
    assert row is not None
    return int(row[0])


# --- database level ---


def test_no_earlier_submission_means_no_wait(conn: psycopg.Connection) -> None:
    student_id = insert_student(conn)

    assert seconds_until_next_submission(conn, student_id, 10) == 0


def test_wait_counts_down_and_ends_after_the_window(conn: psycopg.Connection) -> None:
    assignment_id = insert_assignment(conn, is_open=True)
    student_id = insert_student(conn)
    _enroll(conn, student_id, assignment_id)
    create_submission(conn, assignment_id, student_id, "x = 1")

    assert seconds_until_next_submission(conn, student_id, 10) == 10
    _age_submissions(conn, 4)
    assert seconds_until_next_submission(conn, student_id, 10) == 6
    _age_submissions(conn, 6)
    assert seconds_until_next_submission(conn, student_id, 10) == 0


def test_another_student_is_not_affected(conn: psycopg.Connection) -> None:
    assignment_id = insert_assignment(conn, is_open=True)
    student_id = insert_student(conn)
    other_id = insert_student(conn, username="2024-1a-02")
    _enroll(conn, student_id, assignment_id)
    create_submission(conn, assignment_id, student_id, "x = 1")

    assert seconds_until_next_submission(conn, other_id, 10) == 0


def test_zero_turns_the_limit_off(conn: psycopg.Connection) -> None:
    assignment_id = insert_assignment(conn, is_open=True)
    student_id = insert_student(conn)
    _enroll(conn, student_id, assignment_id)
    create_submission(conn, assignment_id, student_id, "x = 1")

    assert seconds_until_next_submission(conn, student_id, 0) == 0


def test_the_window_spans_assignments(conn: psycopg.Connection) -> None:
    first = insert_assignment(conn, is_open=True)
    student_id = insert_student(conn)
    _enroll(conn, student_id, first)
    create_submission(conn, first, student_id, "x = 1")

    # The check takes only the student, so any other assignment is covered too.
    assert seconds_until_next_submission(conn, student_id, 10) > 0


def test_the_check_waits_for_a_concurrent_submit_to_commit(db_url: str) -> None:
    """Race safety: the student row is locked, so a second submit at the same moment
    waits for the first and then sees it, instead of both passing."""
    first = psycopg.connect(db_url)
    second = psycopg.connect(db_url)
    try:
        assignment_id = insert_assignment(first, is_open=True)
        student_id = insert_student(first)
        _enroll(first, student_id, assignment_id)
        first.commit()

        assert seconds_until_next_submission(first, student_id, 10) == 0
        results: list[int] = []

        def second_submit() -> None:
            results.append(seconds_until_next_submission(second, student_id, 10))

        thread = threading.Thread(target=second_submit)
        thread.start()
        thread.join(timeout=0.5)
        assert thread.is_alive(), "the second check should be blocked on the lock"

        create_submission(first, assignment_id, student_id, "x = 1")
        first.commit()
        thread.join(timeout=5)

        assert results and results[0] > 0
    finally:
        first.rollback()
        second.rollback()
        first.execute("TRUNCATE teachers, students CASCADE")
        first.commit()
        first.close()
        second.close()


# --- routes ---


def _seed_open(db: psycopg.Connection, student_id: int) -> int:
    assignment_id = insert_assignment(db, is_open=True)
    _enroll(db, student_id, assignment_id)
    db.commit()
    return assignment_id


def _submit(client: FlaskClient, assignment_id: int) -> TestResponse:
    return post_form(client, f"/assignment/{assignment_id}/submit", {"code": "x = 1"})


def test_the_form_refuses_with_429_keeps_the_code_and_says_how_long(
    logged_in_student: FlaskClient,
    db: psycopg.Connection,
    student_id: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assignment_id = _seed_open(db, student_id)
    assert _submit(logged_in_student, assignment_id).status_code == 303

    with caplog.at_level(logging.INFO):
        response = post_form(
            logged_in_student,
            f"/assignment/{assignment_id}/submit",
            {"code": "MOJ_KOD = 2"},
        )

    page = response.data.decode()
    assert response.status_code == 429
    assert "Greška: " in page
    assert "Predaješ prebrzo" in page
    assert "Sačekaj još" in page
    assert "MOJ_KOD = 2" in page
    assert _count(db) == 1
    refusals = [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("submission_refused")
    ]
    assert len(refusals) == 1
    assert f"student_id={student_id}" in refusals[0]
    assert "MOJ_KOD" not in refusals[0]


def test_the_form_accepts_after_the_window(
    logged_in_student: FlaskClient, db: psycopg.Connection, student_id: int
) -> None:
    assignment_id = _seed_open(db, student_id)
    assert _submit(logged_in_student, assignment_id).status_code == 303
    _age_submissions(db, COOLDOWN_S)
    db.commit()

    response = post_form(
        logged_in_student, f"/assignment/{assignment_id}/submit", {"code": "x = 2"}
    )

    assert response.status_code == 303
    assert _count(db) == 2


def test_another_students_submission_does_not_count(
    logged_in_student: FlaskClient, db: psycopg.Connection, student_id: int
) -> None:
    assignment_id = _seed_open(db, student_id)
    other_id = insert_student(db, username="2024-1a-02")
    _enroll(db, other_id, assignment_id)
    db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code) "
        "VALUES (%s, %s, 'x = 0')",
        (assignment_id, other_id),
    )
    db.commit()

    assert _submit(logged_in_student, assignment_id).status_code == 303
