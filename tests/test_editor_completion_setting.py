"""FR-93 (ticket 106): the teacher turns word completion on per assignment, and every
new submission records the setting it was sent under."""

import logging

import psycopg
import pytest
from flask.testing import FlaskClient
from flask_apps import SHOP_TEST_FILE
from staff_helpers import (
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from step_helpers import start_assignment, step_url
from test_teacher_routes import assignment_form
from web_helpers import EMAIL, PASSWORD, USERNAME, post_form, seed_class, seed_teacher

from hintrun.db_assignments import insert_assignment
from hintrun.teacher_db import copy_assignment

UNTICKED = 'name="editor_completion" value="1">'
TICKED = 'name="editor_completion" value="1" checked>'
LABEL = "Dopuna koda u editoru"


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def stored(db: psycopg.Connection, assignment_id: int | None = None) -> bool:
    if assignment_id is None:
        row = db.execute("SELECT editor_completion FROM assignments").fetchone()
    else:
        row = db.execute(
            "SELECT editor_completion FROM assignments WHERE id = %s",
            (assignment_id,),
        ).fetchone()
    assert row is not None
    return bool(row[0])


def set_completion(db: psycopg.Connection, assignment_id: int, on: bool) -> None:
    db.execute(
        "UPDATE assignments SET editor_completion = %s WHERE id = %s",
        (on, assignment_id),
    )
    db.commit()


def page(client: FlaskClient, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


# --- the form ---------------------------------------------------------------------------


def test_a_new_assignment_has_the_box_ticked_and_saving_stores_it(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = start_assignment(logged_in_teacher, class_id)
    url = step_url(assignment_id, "podesavanja")

    body = page(logged_in_teacher, url)
    response = post_form(
        logged_in_teacher,
        url,
        {
            "step": "podesavanja",
            "time_limit_ms": "1000",
            "memory_limit_mb": "128",
            "editor_completion": "1",
        },
    )

    assert LABEL in body and TICKED in body  # FR-93, on since 2026-12-12
    assert "ključne reči jezika i imena iz svog koda" in body
    assert response.status_code == 303
    assert stored(db) is True


def test_a_new_assignment_saved_without_the_box_is_off(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(),
    )

    assert response.status_code == 303
    assert stored(db) is False


def test_a_ticked_box_survives_a_refused_save(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    url = step_url(start_assignment(logged_in_teacher, class_id), "podesavanja")

    redrawn = post_form(
        logged_in_teacher,
        url,
        {
            "step": "podesavanja",
            "time_limit_ms": "abc",
            "memory_limit_mb": "128",
            "editor_completion": "1",
        },
    ).get_data(as_text=True)

    assert TICKED in redrawn


def test_a_web_assignment_has_the_box_and_saving_stores_it(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "WEBCLASS01", "s-1")
    assignment_id = start_assignment(logged_in_teacher, class_id, kind="http")
    url = step_url(assignment_id, "podesavanja")

    body = page(logged_in_teacher, url)
    response = post_form(
        logged_in_teacher,
        url,
        {
            "step": "podesavanja",
            "time_limit_ms": "2000",
            "memory_limit_mb": "64",
            "editor_completion": "1",
        },
    )

    assert TICKED in body
    assert response.status_code == 303
    assert stored(db) is True


def test_the_edit_form_shows_the_stored_value_of_a_web_assignment(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "WEBCLASS01", "s-1")
    assignment_id = seed_assignment(db, class_id, SHOP_TEST_FILE)
    set_completion(db, assignment_id, True)

    body = page(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/edit/podesavanja"
    )

    assert TICKED in body


def test_the_setting_can_be_changed_after_submissions(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    # FR-5b locks the tests, not this setting.
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    set_completion(db, assignment_id, False)
    seed_submission(db, assignment_id, student_id)
    url = step_url(assignment_id, "podesavanja")

    before = page(logged_in_teacher, url)
    turned_on = post_form(
        logged_in_teacher,
        url,
        assignment_form(editor_completion="1", step="podesavanja"),
    )
    on = stored(db, assignment_id)
    after = page(logged_in_teacher, url)
    turned_off = post_form(logged_in_teacher, url, assignment_form(step="podesavanja"))

    assert UNTICKED in before and TICKED in after
    locked = page(logged_in_teacher, step_url(assignment_id, "resenje"))
    assert 'name="case-0-name"' not in locked  # the tests are locked
    assert (turned_on.status_code, on) == (303, True)
    assert (turned_off.status_code, stored(db, assignment_id)) == (303, False)


# --- other ways an assignment is made ---------------------------------------------------


def test_a_copy_keeps_the_sources_setting(db: psycopg.Connection) -> None:
    teacher_id = seed_teacher(db)
    class_id = seed_class(db, teacher_id)
    on_id = seed_assignment(db, class_id)
    off_id = seed_assignment(db, class_id)
    set_completion(db, on_id, True)
    set_completion(db, off_id, False)

    on_copy = copy_assignment(db, on_id, class_id)
    off_copy = copy_assignment(db, off_id, class_id)

    assert on_copy is not None and off_copy is not None
    assert stored(db, on_copy) is True
    assert stored(db, off_copy) is False


def test_the_db_insert_used_by_the_cli_and_seed_is_on(db: psycopg.Connection) -> None:
    teacher_id = seed_teacher(db)
    class_id = seed_class(db, teacher_id)

    record = insert_assignment(
        db,
        class_id=class_id,
        title="Zbir",
        description="Saberi.",
        reference_solution=None,
        test_file="cases: []",
        time_limit_ms=1000,
        memory_limit_mb=128,
    )

    assert record.editor_completion is True
    assert stored(db, record.id) is True


# --- the submission records it ----------------------------------------------------------


def submit(client: FlaskClient, assignment_id: int, code: str) -> int:
    response = post_form(client, f"/assignment/{assignment_id}/submit", {"code": code})
    assert response.status_code == 303
    return int(response.headers["Location"].rstrip("/").split("/")[-1])


def stored_on_submission(db: psycopg.Connection, submission_id: int) -> object:
    row = db.execute(
        "SELECT editor_completion FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row is not None
    return row[0]


def test_a_submission_logs_and_stores_the_setting_it_was_sent_under(
    logged_in_student: FlaskClient,
    student_id: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    teacher_id = seed_teacher(db)
    class_id = seed_class(db, teacher_id)
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
        (student_id, class_id),
    )
    assignment_id = seed_assignment(db, class_id)
    set_completion(db, assignment_id, True)

    with caplog.at_level(logging.INFO):
        first = submit(logged_in_student, assignment_id, "print('SECRET_STUDENT_CODE')")
    set_completion(db, assignment_id, False)
    # FR-12's cooldown: age the first submission so the second is not refused.
    db.execute("UPDATE submissions SET created_at = created_at - interval '1 hour'")
    db.commit()
    with caplog.at_level(logging.INFO):
        second = submit(logged_in_student, assignment_id, "print(2)")

    queued = [
        r for r in caplog.records if getattr(r, "event", "") == "submission_queued"
    ]
    fields = [r.fields for r in queued]  # type: ignore[attr-defined]
    assert [f["editor_completion"] for f in fields] == [True, False]
    assert not [r for r in queued if r.dropped]  # type: ignore[attr-defined]
    for secret in ("SECRET_STUDENT_CODE", USERNAME, "Student One", PASSWORD):
        assert secret not in caplog.text, secret
    # The teacher's later flip leaves the first submission as it was sent.
    assert stored_on_submission(db, first) is True
    assert stored_on_submission(db, second) is False
