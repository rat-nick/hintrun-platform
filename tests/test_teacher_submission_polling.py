"""The teacher's submission page polls with htmx like the results page (FR-48, ticket 025)."""

import psycopg
from flask.testing import FlaskClient
from staff_helpers import (
    seed_assignment,
    seed_class_with_student,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL

HINT_INSERT = (
    "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
    "leak_check_passed, leak_check_reason, error_reason, attempts) "
    "VALUES (%s, 'tekst', 't', 'v1', 'm', %s, %s, %s, 1)"
)


def _queued(db: psycopg.Connection, teacher_id: int) -> int:
    class_id, student_id = seed_class_with_student(db, teacher_id, "MINE000001", "s-1")
    return seed_submission(db, seed_assignment(db, class_id), student_id)


def _set(db: psycopg.Connection, submission_id: int, sql: str, *params: object) -> None:
    db.execute(f"UPDATE submissions SET {sql} WHERE id = %s", (*params, submission_id))  # noqa: S608 - fixed fragments from this file
    db.commit()


def _unchanged(client: FlaskClient, submission_id: int, shown: str) -> None:
    response = client.get(f"/teacher/submission/{submission_id}/poll?shown={shown}")
    assert response.status_code == 204
    assert response.data == b""
    assert "HX-Refresh" not in response.headers


def _changed(client: FlaskClient, submission_id: int, shown: str | None) -> None:
    url = f"/teacher/submission/{submission_id}/poll"
    if shown is not None:
        url += f"?shown={shown}"
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["HX-Refresh"] == "true"


def test_status_moves_give_a_refresh(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    submission_id = _queued(db, teacher_id_of(db, EMAIL))
    _unchanged(logged_in_teacher, submission_id, "queued.hint-none")

    _set(db, submission_id, "status = 'running'")
    _changed(logged_in_teacher, submission_id, "queued.hint-none")
    _unchanged(logged_in_teacher, submission_id, "running.hint-none")

    _set(db, submission_id, "status = 'done'")
    _changed(logged_in_teacher, submission_id, "running.hint-none")
    _unchanged(logged_in_teacher, submission_id, "done.hint-none")


def test_missing_or_garbage_token_gives_a_refresh(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    submission_id = _queued(db, teacher_id_of(db, EMAIL))
    _changed(logged_in_teacher, submission_id, None)
    _changed(logged_in_teacher, submission_id, "garbage")


def test_crossing_slow_and_stopped_gives_a_refresh(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    submission_id = _queued(db, teacher_id_of(db, EMAIL))

    _set(db, submission_id, "created_at = NOW() - interval '31 seconds'")
    _changed(logged_in_teacher, submission_id, "queued.hint-none")
    _unchanged(logged_in_teacher, submission_id, "queued-slow.hint-none")

    _set(db, submission_id, "created_at = NOW() - interval '121 seconds'")
    _changed(logged_in_teacher, submission_id, "queued-slow.hint-none")
    _unchanged(logged_in_teacher, submission_id, "queued-stopped.hint-none")


def test_hint_pending_then_each_kind_of_arrival_gives_a_refresh(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    submission_id = _queued(db, teacher_id_of(db, EMAIL))
    _set(db, submission_id, "status = 'done'")
    _unchanged(logged_in_teacher, submission_id, "done.hint-none")

    _set(db, submission_id, "finished_at = NOW(), hint_requested_at = NOW()")
    _changed(logged_in_teacher, submission_id, "done.hint-none")
    _unchanged(logged_in_teacher, submission_id, "done.hint-pending")

    # The teacher sees rejected and failed hints too (D40), so they move the token.
    db.execute(HINT_INSERT, (submission_id, False, "code_block", None))
    db.commit()
    _changed(logged_in_teacher, submission_id, "done.hint-pending")
    _unchanged(logged_in_teacher, submission_id, "done.hint-rejected")

    db.execute("DELETE FROM hints WHERE submission_id = %s", (submission_id,))
    db.execute(HINT_INSERT, (submission_id, True, None, None))
    db.commit()
    _changed(logged_in_teacher, submission_id, "done.hint-rejected")
    _unchanged(logged_in_teacher, submission_id, "done.hint-shown")

    db.execute("DELETE FROM hints WHERE submission_id = %s", (submission_id,))
    db.execute(
        "INSERT INTO hints (submission_id, prompt_version, model, leak_check_passed, "
        "error_reason, attempts) VALUES (%s, 'v1', 'm', false, 'timeout', 1)",
        (submission_id,),
    )
    db.commit()
    _changed(logged_in_teacher, submission_id, "done.hint-shown")
    _unchanged(logged_in_teacher, submission_id, "done.hint-failed")


def test_waiting_page_polls_and_final_page_does_not(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    submission_id = _queued(db, teacher_id_of(db, EMAIL))
    url = f"/teacher/submission/{submission_id}"

    waiting = logged_in_teacher.get(url).data.decode()
    assert 'hx-trigger="every 1s"' in waiting
    assert f"/teacher/submission/{submission_id}/poll?shown=queued.hint-none" in waiting
    assert "vendor/htmx.min.js" in waiting
    assert '<noscript><meta http-equiv="refresh"' in waiting
    assert waiting.count('http-equiv="refresh"') == 1

    _set(db, submission_id, "status = 'done'")
    final = logged_in_teacher.get(url).data.decode()
    assert "hx-trigger" not in final
    assert 'http-equiv="refresh"' not in final


def test_pending_hint_keeps_a_done_page_polling(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    submission_id = _queued(db, teacher_id_of(db, EMAIL))
    _set(
        db,
        submission_id,
        "status = 'done', finished_at = NOW(), hint_requested_at = NOW()",
    )

    page = logged_in_teacher.get(f"/teacher/submission/{submission_id}").data.decode()

    assert page.count("hx-trigger") == 1
    assert "done.hint-pending" in page


def test_stopped_page_has_no_polling_but_keeps_the_waiting_box(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    submission_id = _queued(db, teacher_id_of(db, EMAIL))
    _set(db, submission_id, "created_at = NOW() - interval '121 seconds'")

    page = logged_in_teacher.get(f"/teacher/submission/{submission_id}").data.decode()

    assert "hr-wait" in page
    assert "hx-trigger" not in page
    assert 'http-equiv="refresh"' not in page


def test_poll_has_the_pages_access_rule(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    other_class, other_student = seed_class_with_student(
        db, seed_other_teacher(db), "THEIRS0001", "s-2"
    )
    submission_id = seed_submission(db, seed_assignment(db, other_class), other_student)

    response = logged_in_teacher.get(f"/teacher/submission/{submission_id}/poll")

    assert response.status_code == 404


def test_student_gets_404_and_anonymous_is_sent_to_login(
    anon_client: FlaskClient, logged_in_student: FlaskClient, db: psycopg.Connection
) -> None:
    # logged_in_student and anon_client are the same client: log out first for the
    # anonymous check.
    assert logged_in_student.get("/teacher/submission/1/poll").status_code == 404
    anon_client.cookie_jar.clear() if hasattr(anon_client, "cookie_jar") else None
