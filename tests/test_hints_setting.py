"""FR-96 (ticket 111): the teacher turns hints off per assignment. The form, the copy and
the CLI insert carry the setting, every new submission records it, and while it is off
the server refuses a student's hint request and the results page says why."""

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
from test_student_pages import (
    CHOSEN_NAME,
    _ask,
    _failing_with_hidden,
    _join,
    _seed_hint,
)
from test_teacher_routes import assignment_form
from web_helpers import EMAIL, PASSWORD, USERNAME, post_form, seed_class, seed_teacher

from hintrun.db_assignments import insert_assignment
from hintrun.db_hints import count_hint_requests_today
from hintrun.teacher_db import copy_assignment

UNTICKED = 'name="hints_enabled" value="1">'
TICKED = 'name="hints_enabled" value="1" checked>'
LABEL = "Saveti kad test ne prođe"
OFF_SENTENCE = "Za ovaj zadatak nastavnik je isključio savete"
OFF_SENTENCE_EN = "Your teacher turned hints off for this assignment"
TZ = "Europe/Belgrade"


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def stored(db: psycopg.Connection, assignment_id: int | None = None) -> bool:
    if assignment_id is None:
        row = db.execute("SELECT hints_enabled FROM assignments").fetchone()
    else:
        row = db.execute(
            "SELECT hints_enabled FROM assignments WHERE id = %s", (assignment_id,)
        ).fetchone()
    assert row is not None
    return bool(row[0])


def set_hints(db: psycopg.Connection, assignment_id: int, on: bool) -> None:
    db.execute(
        "UPDATE assignments SET hints_enabled = %s WHERE id = %s", (on, assignment_id)
    )
    db.commit()


def page(client: FlaskClient, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def logged_fields(
    caplog: pytest.LogCaptureFixture, event: str
) -> list[dict[str, object]]:
    return [
        r.fields  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == event
    ]


# --- the form ---------------------------------------------------------------------------


def test_a_new_assignment_has_both_boxes_ticked_and_saving_stores_hints(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    with caplog.at_level(logging.INFO):
        assignment_id = start_assignment(logged_in_teacher, class_id)
    url = step_url(assignment_id, "podesavanja")

    body = page(logged_in_teacher, url)
    response = post_form(
        logged_in_teacher,
        url,
        assignment_form(hints_enabled="1", step="podesavanja"),
    )

    assert LABEL in body and TICKED in body
    assert 'name="editor_completion" value="1"' in body
    assert "koji ne otkriva rešenje" in body
    assert response.status_code == 303
    assert stored(db) is True
    assert [
        f["hints_enabled"] for f in logged_fields(caplog, "assignment_created")
    ] == [True]


def test_a_new_assignment_saved_without_the_box_has_hints_off(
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


def test_an_unticked_box_stays_unticked_on_a_refused_save(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    # The new-assignment default must not tick a box the teacher just unticked.
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    url = step_url(start_assignment(logged_in_teacher, class_id), "podesavanja")

    redrawn = post_form(
        logged_in_teacher,
        url,
        {"step": "podesavanja", "time_limit_ms": "abc", "memory_limit_mb": "128"},
    ).get_data(as_text=True)

    assert UNTICKED in redrawn


def test_a_web_assignment_has_the_box_and_saving_stores_it(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "WEBCLASS01", "s-1")
    url = step_url(
        start_assignment(logged_in_teacher, class_id, kind="http"), "podesavanja"
    )

    body = page(logged_in_teacher, url)
    response = post_form(
        logged_in_teacher,
        url,
        {
            "step": "podesavanja",
            "time_limit_ms": "2000",
            "memory_limit_mb": "64",
            "hints_enabled": "1",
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
    set_hints(db, assignment_id, False)

    body = page(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/edit/podesavanja"
    )

    assert UNTICKED in body


def test_hints_can_be_turned_off_and_on_after_submissions(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # FR-5b locks the tests, not this setting.
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student_id)
    url = step_url(assignment_id, "podesavanja")

    before = page(logged_in_teacher, url)
    with caplog.at_level(logging.INFO):
        turned_off = post_form(
            logged_in_teacher, url, assignment_form(step="podesavanja")
        )
        off = stored(db, assignment_id)
        after = page(logged_in_teacher, url)
        turned_on = post_form(
            logged_in_teacher,
            url,
            assignment_form(hints_enabled="1", step="podesavanja"),
        )

    assert TICKED in before and UNTICKED in after
    locked = page(logged_in_teacher, step_url(assignment_id, "resenje"))
    assert 'name="case-0-name"' not in locked  # the tests are locked
    assert (turned_off.status_code, off) == (303, False)
    assert (turned_on.status_code, stored(db, assignment_id)) == (303, True)
    assert [f["hints_enabled"] for f in logged_fields(caplog, "assignment_edited")] == [
        False,
        True,
    ]


# --- other ways an assignment is made ---------------------------------------------------


def test_a_copy_keeps_the_sources_setting(db: psycopg.Connection) -> None:
    teacher_id = seed_teacher(db)
    class_id = seed_class(db, teacher_id)
    on_id = seed_assignment(db, class_id)
    off_id = seed_assignment(db, class_id)
    set_hints(db, off_id, False)

    on_copy = copy_assignment(db, on_id, class_id)
    off_copy = copy_assignment(db, off_id, class_id)

    assert on_copy is not None and off_copy is not None
    assert stored(db, on_copy) is True
    assert stored(db, off_copy) is False


def test_the_db_insert_used_by_the_cli_and_seed_has_hints_on(
    db: psycopg.Connection,
) -> None:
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

    assert (record.hints_enabled, record.editor_completion) == (True, True)
    assert stored(db, record.id) is True


# --- the submission records it ----------------------------------------------------------


def submit(client: FlaskClient, assignment_id: int, code: str) -> int:
    response = post_form(client, f"/assignment/{assignment_id}/submit", {"code": code})
    assert response.status_code == 303
    return int(response.headers["Location"].rstrip("/").split("/")[-1])


def stored_on_submission(db: psycopg.Connection, submission_id: int) -> object:
    row = db.execute(
        "SELECT hints_enabled FROM submissions WHERE id = %s", (submission_id,)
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
    set_hints(db, assignment_id, False)

    with caplog.at_level(logging.INFO):
        first = submit(logged_in_student, assignment_id, "print('SECRET_STUDENT_CODE')")
    set_hints(db, assignment_id, True)
    # FR-12's cooldown: age the first submission so the second is not refused.
    db.execute("UPDATE submissions SET created_at = created_at - interval '1 hour'")
    db.commit()
    with caplog.at_level(logging.INFO):
        second = submit(logged_in_student, assignment_id, "print(2)")

    queued = [
        r for r in caplog.records if getattr(r, "event", "") == "submission_queued"
    ]
    assert [r.fields["hints_enabled"] for r in queued] == [False, True]  # type: ignore[attr-defined]
    assert not [r for r in queued if r.dropped]  # type: ignore[attr-defined]
    for secret in ("SECRET_STUDENT_CODE", USERNAME, "Student One", PASSWORD):
        assert secret not in caplog.text, secret
    # The teacher's later flip leaves the first submission as it was sent.
    assert stored_on_submission(db, first) is False
    assert stored_on_submission(db, second) is True


# --- the student's results page and the hint request ------------------------------------


def assignment_of(db: psycopg.Connection, submission_id: int) -> int:
    row = db.execute(
        "SELECT assignment_id FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def requested(db: psycopg.Connection, submission_id: int) -> bool:
    row = db.execute(
        "SELECT hint_requested_at IS NOT NULL FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert row is not None
    return bool(row[0])


@pytest.fixture
def enrolled(logged_in_student: FlaskClient, valid_class_code: str) -> FlaskClient:
    _join(logged_in_student, valid_class_code)
    return logged_in_student


@pytest.fixture
def failing(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> int:
    """A failing attempt (a visible and a hidden test failed) whose assignment has
    hints off."""
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)
    set_hints(db, assignment_of(db, submission_id), False)
    return submission_id


def test_with_hints_off_the_page_has_no_hint_button_and_says_why(
    enrolled: FlaskClient, failing: int
) -> None:
    body = page(enrolled, f"/results/{failing}")

    assert OFF_SENTENCE in body and "Saveti su isključeni" in body
    assert "Zatraži savet" not in body
    assert "Savet za ovaj test" not in body  # FR-87's per-test buttons
    assert 'form="hint-form"' not in body
    # The test results look as before.
    assert CHOSEN_NAME in body and "tri broja" in body


def test_the_sentence_is_in_english_for_an_english_class(
    enrolled: FlaskClient, failing: int, db: psycopg.Connection
) -> None:
    db.execute("UPDATE classes SET ui_language = 'en'")
    db.commit()

    body = page(enrolled, f"/results/{failing}")

    assert OFF_SENTENCE_EN in body and "Hints are off" in body
    assert OFF_SENTENCE not in body


def test_a_request_is_refused_while_off_counts_nothing_and_works_once_on(
    enrolled: FlaskClient,
    failing: int,
    student_id: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        refused = post_form(enrolled, f"/results/{failing}/hint")
    refused_fields = logged_fields(caplog, "hint_request_refused")
    count_after_refusal = count_hint_requests_today(db, student_id, TZ)
    set_hints(db, assignment_of(db, failing), True)
    offered = page(enrolled, f"/results/{failing}")
    allowed = post_form(enrolled, f"/results/{failing}/hint")

    assert refused.status_code == 303
    assert [f["reason"] for f in refused_fields] == ["hints_off"]
    assert count_after_refusal == 0
    assert "2024-1a" not in caplog.text
    # The refusal used nothing: once on, the full daily limit is offered.
    assert "Zatraži savet" in offered and "<strong>20 od 20</strong>" in offered
    assert allowed.status_code == 303
    assert requested(db, failing) is True


def test_a_request_made_before_hints_were_turned_off_still_waits_for_its_hint(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)
    _ask(db, submission_id)
    set_hints(db, assignment_of(db, submission_id), False)

    body = page(enrolled, f"/results/{submission_id}")

    assert "Savet se piše" in body
    assert OFF_SENTENCE not in body


def test_a_hint_already_shown_stays_shown_after_hints_are_turned_off(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)
    _ask(db, submission_id, ago="1 minute")
    _seed_hint(db, submission_id)
    set_hints(db, assignment_of(db, submission_id), False)

    body = page(enrolled, f"/results/{submission_id}")

    assert "Da li ti je savet pomogao?" in body
    assert OFF_SENTENCE not in body
