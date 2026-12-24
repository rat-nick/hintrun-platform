"""FR-114 (ticket 173): the assignment form saves as the teacher types, and step 2 says
what running the solution on the example gave."""

import re

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import seed_class_with_student, seed_submission, teacher_id_of
from web_helpers import EMAIL, post_form

from hintrun.reference_checks import (
    claim_reference_check,
    fail_reference_check,
    finish_reference_check,
)
from hintrun.results import JudgeResult
from hintrun.testcases import stored_cases

TEXT = "Učitaj dva broja i ispiši zbir."


@pytest.fixture
def class_id(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return seed_class_with_student(db, teacher_id_of(db, EMAIL), "AUTO000001", "a-1")[0]


def made(client: FlaskClient, class_id: int) -> int:
    response = post_form(
        client,
        f"/teacher/class/{class_id}/assignments/new",
        {"step": "tekst", "title": "Zbir", "description": TEXT, "kind": "stdin"},
    )
    match = re.search(r"/assignment/(\d+)/edit/", response.location)
    assert match, response.location
    return int(match.group(1))


def autosave(
    client: FlaskClient, assignment_id: int, step: str = "tekst", **fields: str
) -> str:
    response = post_form(
        client, f"/teacher/assignment/{assignment_id}/edit/{step}/autosave", fields
    )
    assert response.status_code == 200, response.status_code
    return response.get_data(as_text=True)


def row(db: psycopg.Connection, assignment_id: int) -> dict[str, object]:
    found = db.execute(
        "SELECT title, description, test_file, reference_solution, time_limit_ms, "
        "hints_enabled, editor_completion FROM assignments WHERE id = %s",
        (assignment_id,),
    ).fetchone()
    assert found is not None
    keys = ("title", "text", "test_file", "solution", "time", "hints", "completion")
    return dict(zip(keys, found, strict=True))


def check_id(db: psycopg.Connection, assignment_id: int) -> int | None:
    found = db.execute(
        "SELECT id FROM reference_checks WHERE assignment_id = %s", (assignment_id,)
    ).fetchone()
    return int(found[0]) if found else None


def with_example(client: FlaskClient, assignment_id: int) -> None:
    """A solution and the example as the first test, as the page's fields send them."""
    autosave(client, assignment_id, "resenje", reference_solution="print(6)")
    autosave(
        client,
        assignment_id,
        "resenje",
        example_input="1\n2\n3",
        example_output="6",
    )


def finish(
    db: psycopg.Connection, outcome: str, output: str | None, stderr: str | None = None
) -> None:
    claimed = claim_reference_check(db, 60, 3)
    assert claimed is not None
    name = stored_name(claimed.test_file)
    finish_reference_check(
        db,
        claimed.id,
        claimed.attempts,
        [JudgeResult(name, outcome, output, 5, False, stderr)],  # type: ignore[arg-type]
        output_max_chars=2000,
        stderr_max_chars=2000,
    )
    db.commit()


def stored_name(test_file: str) -> str:
    return stored_cases(test_file)[0].name


def line(client: FlaskClient, assignment_id: int) -> str:
    return client.get(
        f"/teacher/assignment/{assignment_id}/reference-example"
    ).get_data(as_text=True)


# --- the endpoint -----------------------------------------------------------------------


def test_a_changed_title_is_saved_and_nothing_else_is(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)

    answer = autosave(logged_in_teacher, assignment_id, title="Zbir dva broja")

    assert 'data-saved="1"' in answer
    stored = row(db, assignment_id)
    assert stored["title"] == "Zbir dva broja"
    assert stored["text"] == TEXT
    assert stored["hints"] is True and stored["completion"] is True


def test_a_field_that_does_not_validate_is_named_and_the_others_are_saved(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)

    answer = autosave(
        logged_in_teacher, assignment_id, title="", description="Novi tekst"
    )

    assert 'data-field="naslov"' in answer
    assert "Unesite naslov." in answer
    stored = row(db, assignment_id)
    assert stored["title"] == "Zbir"
    assert stored["text"] == "Novi tekst"


def test_a_limit_below_the_minimum_is_refused_and_named(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)

    answer = autosave(
        logged_in_teacher, assignment_id, "podesavanja", time_limit_ms="5"
    )

    assert 'data-field="vreme"' in answer
    assert row(db, assignment_id)["time"] != 5


def test_a_box_that_was_not_sent_keeps_its_stored_state(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)

    autosave(logged_in_teacher, assignment_id, "podesavanja", hints_enabled="0")

    stored = row(db, assignment_id)
    assert stored["hints"] is False
    assert stored["completion"] is True


def test_the_tests_are_saved_as_rows_and_a_wrong_row_is_named(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)
    rows = {
        "case_count": "1",
        "case-0-name": "prvi",
        "case-0-input": "1",
        "case-0-expected": "1",
    }

    autosave(logged_in_teacher, assignment_id, "resenje", **rows)
    assert [c.name for c in stored_cases(str(row(db, assignment_id)["test_file"]))] == [
        "prvi"
    ]

    answer = autosave(
        logged_in_teacher,
        assignment_id,
        "resenje",
        case_count="1",
        **{"case-0-name": "", "case-0-input": "2", "case-0-expected": "2"},
    )
    assert 'data-field="case-0-name"' in answer
    assert [c.name for c in stored_cases(str(row(db, assignment_id)["test_file"]))] == [
        "prvi"
    ]


def test_another_teachers_assignment_is_not_found(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        logged_in_teacher,
        "/teacher/assignment/999999/edit/tekst/autosave",
        {"title": "x"},
    )
    assert response.status_code == 404


def test_tests_with_submissions_are_not_changed_but_the_title_is(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)
    with_example(logged_in_teacher, assignment_id)
    student_id = db.execute("SELECT id FROM students LIMIT 1").fetchone()
    assert student_id is not None
    seed_submission(db, assignment_id, student_id[0])
    before = row(db, assignment_id)["test_file"]

    answer = autosave(
        logged_in_teacher,
        assignment_id,
        "resenje",
        case_count="1",
        **{"case-0-name": "drugi", "case-0-input": "1", "case-0-expected": "9"},
    )
    autosave(logged_in_teacher, assignment_id, title="Novi naslov")

    assert 'data-saved="1"' in answer
    assert row(db, assignment_id)["test_file"] == before
    assert row(db, assignment_id)["title"] == "Novi naslov"


# --- the example ------------------------------------------------------------------------


def test_the_example_becomes_the_first_visible_test(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)
    page = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/edit/resenje"
    ).get_data(as_text=True)
    assert 'name="example_input"' in page and 'name="example_output"' in page

    # An input alone is not a test yet.
    autosave(logged_in_teacher, assignment_id, "resenje", example_input="1 2")
    assert stored_cases(str(row(db, assignment_id)["test_file"])) == []

    answer = autosave(
        logged_in_teacher,
        assignment_id,
        "resenje",
        example_input="1 2",
        example_output="3",
    )

    cases = stored_cases(str(row(db, assignment_id)["test_file"]))
    assert [(c.name, c.hidden) for c in cases] == [("Primer", False)]
    assert 'data-example-made="1"' in answer
    page = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/edit/resenje"
    ).get_data(as_text=True)
    assert 'name="example_input"' not in page


def test_the_example_is_saved_by_the_dalje_button_too(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit/resenje",
        {
            "step": "resenje",
            "case_count": "1",
            "example_input": "4",
            "example_output": "16",
            "go": "podesavanja",
        },
    )

    assert len(stored_cases(str(row(db, assignment_id)["test_file"]))) == 1


# --- the check of an autosave -----------------------------------------------------------


def test_saving_the_solution_queues_the_check_and_a_title_does_not_restart_it(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)
    answer = autosave(
        logged_in_teacher, assignment_id, "resenje", reference_solution="print(6)"
    )
    assert check_id(db, assignment_id) is None  # no test yet: nothing to run on
    assert 'data-check-moved="1"' in answer
    autosave(
        logged_in_teacher,
        assignment_id,
        "resenje",
        example_input="1",
        example_output="6",
    )
    first = check_id(db, assignment_id)
    assert first is not None

    answer = autosave(logged_in_teacher, assignment_id, title="Drugi naslov")

    assert check_id(db, assignment_id) == first
    assert 'data-check-moved="0"' in answer

    autosave(logged_in_teacher, assignment_id, "resenje", reference_solution="print(7)")
    assert check_id(db, assignment_id) != first


@pytest.mark.parametrize(
    ("outcome", "output", "stderr", "expected"),
    [
        ("passed", "6\n", None, "Prevedeno i pokrenuto na primeru iz teksta: izlaz"),
        ("failed", "7\n", None, "drugačiji izlaz od očekivanog"),
        ("compile_error", None, "main.cpp:3: error: expected ;", "ne prevodi"),
        ("error", None, "Traceback\nZeroDivisionError", "puklo na primeru"),
    ],
)
def test_the_line_shows_the_example_verdict_of_the_check(
    logged_in_teacher: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    outcome: str,
    output: str | None,
    stderr: str | None,
    expected: str,
) -> None:
    assignment_id = made(logged_in_teacher, class_id)
    with_example(logged_in_teacher, assignment_id)
    assert "Pokreće se…" in line(logged_in_teacher, assignment_id)

    finish(db, outcome, output, stderr)

    shown = line(logged_in_teacher, assignment_id)
    assert expected in shown
    assert "hx-get" not in shown  # the polling stops at the result
    if outcome == "failed":
        assert "7" in shown and "6" in shown


def test_the_line_says_when_the_check_itself_failed(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)
    with_example(logged_in_teacher, assignment_id)
    claimed = claim_reference_check(db, 60, 3)
    assert claimed is not None
    fail_reference_check(db, claimed.id, claimed.attempts, "run_failed")
    db.commit()

    assert "Provera nije uspela" in line(logged_in_teacher, assignment_id)


def test_an_outdated_check_never_shows_under_the_newer_save(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = made(logged_in_teacher, class_id)
    with_example(logged_in_teacher, assignment_id)
    first = claim_reference_check(db, 60, 3)
    assert first is not None
    db.commit()

    # A second save while the first check runs replaces it.
    autosave(logged_in_teacher, assignment_id, "resenje", reference_solution="print(7)")
    # The first run ends late: its id is gone, so it stores nothing.
    stored = finish_reference_check(
        db,
        first.id,
        first.attempts,
        [JudgeResult("Primer", "passed", "6\n", 5)],
        output_max_chars=2000,
        stderr_max_chars=2000,
    )
    db.commit()

    assert stored is False
    assert "Pokreće se…" in line(logged_in_teacher, assignment_id)
    finish(db, "failed", "7\n")
    assert "drugačiji izlaz" in line(logged_in_teacher, assignment_id)


def test_step_two_draws_the_line_and_the_page_script_only_for_a_saved_assignment(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    assignment_id = made(logged_in_teacher, class_id)

    page = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/edit/resenje"
    ).get_data(as_text=True)
    new_page = logged_in_teacher.get(
        f"/teacher/class/{class_id}/assignments/new"
    ).get_data(as_text=True)

    assert f"/assignment/{assignment_id}/edit/resenje/autosave" in page
    assert 'id="primer-linija"' in page
    assert "data-autosave-url" not in new_page
