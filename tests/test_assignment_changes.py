"""FR-118 (ticket 177): accepted AI changes are kept and "Poništi" puts the step back."""

import logging
from typing import Any

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import seed_assignment, seed_class_with_student, teacher_id_of
from web_helpers import EMAIL, post_form

from hintrun.assignment_ai.changes import (
    SOLUTION_STEP,
    TESTS_ADDED,
    TEXT_STEP,
    record_ai_change,
    step_fields,
)
from hintrun.test_case_form import CaseRow, to_test_file
from hintrun.testcases import parse_stdin_test_file

SOLUTION = "print(input())\n"
ONE_TEST = to_test_file([CaseRow("Primer", False, "1", "1")])
TWO_TESTS = to_test_file(
    [CaseRow("Primer", False, "1", "1"), CaseRow("drugi", True, "2", "2")]
)


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def make_assignment(
    db: psycopg.Connection, teacher_id: int, ident: str = "CHG0000001"
) -> int:
    class_id, _ = seed_class_with_student(db, teacher_id, ident, f"chg-{ident[-1]}")
    assignment_id = seed_assignment(db, class_id, ONE_TEST)
    db.execute(
        "UPDATE assignments SET reference_solution = %s, open = FALSE WHERE id = %s",
        (SOLUTION, assignment_id),
    )
    db.commit()
    return assignment_id


def accept_tests(db: psycopg.Connection, assignment_id: int, teacher_id: int) -> int:
    """What 176's "Dodaj izabrane" does: the step changes, then the change is kept."""
    before = step_fields(db, assignment_id, SOLUTION_STEP)
    db.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s",
        (TWO_TESTS, assignment_id),
    )
    change_id = record_ai_change(
        db,
        assignment_id=assignment_id,
        run_id=None,
        step=SOLUTION_STEP,
        action=TESTS_ADDED,
        before=before,
        after=step_fields(db, assignment_id, SOLUTION_STEP),
        teacher_id=teacher_id,
    )
    db.commit()
    return change_id


def undo_url(assignment_id: int, change_id: int) -> str:
    return f"/teacher/assignment/{assignment_id}/ai-changes/{change_id}/undo"


def stored_test_names(db: psycopg.Connection, assignment_id: int) -> list[str]:
    row = db.execute(
        "SELECT test_file FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row is not None
    return [c.name for c in parse_stdin_test_file(row[0]).cases]


def undone(db: psycopg.Connection, change_id: int) -> bool:
    row = db.execute(
        "SELECT undone_at IS NOT NULL FROM assignment_changes WHERE id = %s",
        (change_id,),
    ).fetchone()
    assert row is not None
    return bool(row[0])


def test_a_recorded_change_keeps_the_steps_fields_before_and_after(
    db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    change_id = accept_tests(db, assignment_id, me)

    row: Any = db.execute(
        "SELECT step, action, before, after FROM assignment_changes WHERE id = %s",
        (change_id,),
    ).fetchone()
    assert row[0] == "resenje" and row[1] == "tests_added"
    assert set(row[2]) == {"reference_solution", "reference_language", "test_file"}
    assert row[2]["test_file"] == ONE_TEST and row[3]["test_file"] == TWO_TESTS
    assert row[2]["reference_solution"] == SOLUTION


def test_the_step_lists_its_changes_and_shows_an_undone_one_as_undone(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    change_id = accept_tests(db, assignment_id, me)
    url = f"/teacher/assignment/{assignment_id}/edit/resenje"

    page = logged_in_teacher.get(url).get_data(as_text=True)
    assert "Izmene AI" in page and "Dodati testovi" in page
    assert undo_url(assignment_id, change_id) in page

    post_form(logged_in_teacher, undo_url(assignment_id, change_id), {})
    page = logged_in_teacher.get(url).get_data(as_text=True)
    assert "poništeno" in page
    assert undo_url(assignment_id, change_id) not in page


def test_the_notice_after_adding_has_a_poništi_button_for_that_change(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    change_id = accept_tests(db, assignment_id, me)
    page = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/edit/resenje?ai=added-1-{change_id}"
    ).get_data(as_text=True)
    assert "data-toast" in page
    assert page.count(undo_url(assignment_id, change_id)) == 2


def test_undoing_a_plain_change_restores_the_fields_and_queues_the_check(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    me: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assignment_id = make_assignment(db, me)
    change_id = accept_tests(db, assignment_id, me)
    db.execute("DELETE FROM reference_checks")
    db.commit()

    with caplog.at_level(logging.INFO):
        response = post_form(logged_in_teacher, undo_url(assignment_id, change_id), {})

    assert response.status_code == 303
    assert stored_test_names(db, assignment_id) == ["Primer"]
    assert undone(db, change_id)
    queued = db.execute(
        "SELECT status FROM reference_checks WHERE assignment_id = %s", (assignment_id,)
    ).fetchone()
    assert queued == ("queued",)
    logged = [r.getMessage() for r in caplog.records]
    assert any("assignment_ai_change_undone" in line for line in logged)
    assert not any("Primer" in line for line in logged)


def test_a_step_edited_since_asks_first_and_changes_nothing_until_confirmed(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    change_id = accept_tests(db, assignment_id, me)
    db.execute(
        "UPDATE assignments SET reference_solution = 'print(2)' WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    asked = post_form(logged_in_teacher, undo_url(assignment_id, change_id), {})

    assert asked.status_code == 200
    assert "sami promenili" in asked.get_data(as_text=True)
    assert stored_test_names(db, assignment_id) == ["Primer", "drugi"]
    assert not undone(db, change_id)

    done = post_form(
        logged_in_teacher, undo_url(assignment_id, change_id), {"confirm": "1"}
    )
    assert done.status_code == 303
    assert stored_test_names(db, assignment_id) == ["Primer"]
    assert (
        step_fields(db, assignment_id, SOLUTION_STEP)["reference_solution"] == SOLUTION
    )
    assert undone(db, change_id)


def test_undoing_an_older_change_asks_and_marks_the_later_ones_undone(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    first = accept_tests(db, assignment_id, me)
    before = step_fields(db, assignment_id, SOLUTION_STEP)
    db.execute(
        "UPDATE assignments SET reference_solution = 'print(3)' WHERE id = %s",
        (assignment_id,),
    )
    second = record_ai_change(
        db,
        assignment_id=assignment_id,
        run_id=None,
        step=SOLUTION_STEP,
        action=TESTS_ADDED,
        before=before,
        after=step_fields(db, assignment_id, SOLUTION_STEP),
        teacher_id=me,
    )
    db.commit()

    asked = post_form(logged_in_teacher, url=undo_url(assignment_id, first), data={})
    assert asked.status_code == 200
    assert "kasnija izmena" in asked.get_data(as_text=True)
    assert not undone(db, first) and not undone(db, second)

    post_form(logged_in_teacher, undo_url(assignment_id, first), {"confirm": "1"})
    assert undone(db, first) and undone(db, second)
    assert stored_test_names(db, assignment_id) == ["Primer"]


def test_a_text_step_change_restores_title_and_description_without_a_check(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    before = step_fields(db, assignment_id, TEXT_STEP)
    db.execute(
        "UPDATE assignments SET description = 'nov opis' WHERE id = %s",
        (assignment_id,),
    )
    change_id = record_ai_change(
        db,
        assignment_id=assignment_id,
        run_id=None,
        step=TEXT_STEP,
        action="clarity",
        before=before,
        after=step_fields(db, assignment_id, TEXT_STEP),
        teacher_id=me,
    )
    db.execute("DELETE FROM reference_checks")
    db.commit()

    post_form(logged_in_teacher, undo_url(assignment_id, change_id), {})

    assert step_fields(db, assignment_id, TEXT_STEP) == before
    assert db.execute("SELECT COUNT(*) FROM reference_checks").fetchone() == (0,)


def test_another_teacher_gets_the_not_found_page_and_nothing_changes(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    other = db.execute(
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES ('y@example.com', 'Y', 'y') RETURNING id"
    ).fetchone()
    assert other is not None
    theirs = make_assignment(db, other[0], "CHG0000009")
    change_id = accept_tests(db, theirs, other[0])

    response = post_form(logged_in_teacher, undo_url(theirs, change_id), {})

    assert response.status_code == 404
    assert not undone(db, change_id)
    assert stored_test_names(db, theirs) == ["Primer", "drugi"]
