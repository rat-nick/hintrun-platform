"""Every reader of test files handles a web file (ticket 058).

Until tickets 059 and 060, the pages show web cases by name and outcome without their
requests, the row editor refuses a web file, and the stdin prompt never shows one.
"""

import psycopg
import pytest
from flask.testing import FlaskClient
from flask_apps import NOTES_EXAMPLE
from staff_helpers import (
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from test_result_test_detail import _page
from test_student_pages import (
    _seed_assignment,
    enrolled,  # noqa: F401  (fixture)
)
from web_helpers import EMAIL, post_form

from hintrun.db_submissions import get_example_case
from hintrun.prompt_builder import failing_tests_from_results
from hintrun.results import JudgeResult
from hintrun.test_case_form import rows_from_test_file
from hintrun.testcases import (
    WebTestFileError,
    cases_by_name,
    example_case,
    parse_test_file,
)

VISIBLE = "login then profile"
HIDDEN = "missing api key"
# Parts of the web file's requests and expectations: none is shown before ticket 060.
REQUEST_PARTS = ["tajna123", "/api/items", "lozinka1", "SELECT username"]
OUTCOMES = {VISIBLE: "failed", HIDDEN: "failed", "register stores the user": "passed"}


@pytest.fixture
def web_assignment(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    class_id, _ = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "WEB0000001", "s-1"
    )
    return seed_assignment(db, class_id, NOTES_EXAMPLE)


def _student_of(db: psycopg.Connection, assignment_id: int) -> int:
    row = db.execute(
        "SELECT e.student_id FROM enrollments e JOIN assignments a "
        "ON a.class_id = e.class_id WHERE a.id = %s",
        (assignment_id,),
    ).fetchone()
    assert row is not None
    return int(row[0])


# --- The teacher's pages --------------------------------------------------------------


def test_the_teachers_assignment_page_counts_web_cases_and_names_no_example(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, web_assignment: int
) -> None:
    seed_submission(db, web_assignment, _student_of(db, web_assignment), OUTCOMES)

    response = logged_in_teacher.get(f"/teacher/assignment/{web_assignment}")

    page = response.data.decode()
    assert response.status_code == 200
    assert VISIBLE in page  # its pass rate
    # FR-31's example is a stdin case; web cases are shown by ticket 060.
    assert ", primer" not in page


def test_the_row_editor_refuses_a_web_file_and_the_form_opens_the_web_fields(
    logged_in_teacher: FlaskClient, web_assignment: int
) -> None:
    # The rows have no place for requests; ticket 059's form has two fields instead.
    page = logged_in_teacher.get(f"/teacher/assignment/{web_assignment}/edit/resenje")
    assert page.status_code == 200
    assert 'name="cases_yaml"' in page.get_data(as_text=True)
    assert 'name="case-0-name"' not in page.get_data(as_text=True)

    with pytest.raises(WebTestFileError):
        rows_from_test_file(NOTES_EXAMPLE)


def test_the_teachers_submission_page_shows_every_web_cases_requests(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, web_assignment: int
) -> None:
    submission_id = seed_submission(
        db, web_assignment, _student_of(db, web_assignment), OUTCOMES
    )

    response = logged_in_teacher.get(f"/teacher/submission/{submission_id}")

    page = response.data.decode()
    assert response.status_code == 200
    assert VISIBLE in page
    # Every case, the hidden one included (ticket 060).
    assert "tajna123" in page and "/api/items" in page


def test_the_teachers_hint_list_opens_for_a_web_assignment(
    logged_in_teacher: FlaskClient, web_assignment: int
) -> None:
    response = logged_in_teacher.get(f"/teacher/assignment/{web_assignment}/hints")

    assert response.status_code == 200


# --- The student's pages --------------------------------------------------------------


def test_the_students_assignment_page_shows_the_first_visible_web_case(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    db.execute("UPDATE assignments SET test_file = %s", (NOTES_EXAMPLE,))
    db.commit()

    response = enrolled.get(f"/assignment/{assignment_id}")

    page = response.data.decode()
    assert response.status_code == 200
    assert "Ovaj zadatak nema primer" not in page  # a web assignment shows its database
    assert "Baza podataka" in page
    # The first visible case is the example (FR-31); the Testovi tab lists the other
    # visible case too (FR-91), and nothing of the hidden one.
    assert "tajna123" in page
    assert "lozinka1" in page
    assert HIDDEN not in page
    assert "/api/items" not in page
    assert get_example_case(db, assignment_id) is None


def test_the_students_result_page_shows_visible_web_cases_and_never_hidden_ones(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    results = [
        (VISIBLE, "failed", False, '{"responses": []}'),
        (HIDDEN, "failed", True, '{"responses": []}'),
        ("register stores the user", "passed", False, '{"responses": []}'),
    ]

    page = _page(enrolled, db, valid_class_code, student_id, NOTES_EXAMPLE, results)

    assert VISIBLE in page
    assert HIDDEN not in page  # D39
    assert '{"responses"' not in page  # the raw answer line is never shown
    assert "tajna123" in page  # a visible case's request
    assert "/api/items" not in page  # the hidden case's


# --- The prompt and the shared helpers ------------------------------------------------


def test_the_stdin_prompt_never_gets_a_web_cases_requests() -> None:
    cases = cases_by_name(NOTES_EXAMPLE)
    results = [JudgeResult(VISIBLE, "failed", '{"responses": []}', 5)]

    [failing] = failing_tests_from_results(results, 1000, cases)

    assert failing.name == VISIBLE
    assert failing.input is None
    assert failing.expected_output is None


def test_a_web_file_has_its_cases_by_name_and_no_example() -> None:
    assert list(cases_by_name(NOTES_EXAMPLE)) == list(OUTCOMES)
    assert example_case(parse_test_file(NOTES_EXAMPLE)) is None


def test_a_copied_web_assignment_lands_on_the_web_form(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, web_assignment: int
) -> None:
    row = db.execute(
        "SELECT class_id FROM assignments WHERE id = %s", (web_assignment,)
    ).fetchone()
    assert row is not None

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{web_assignment}/copy",
        {"class_id": str(row[0])},
    )

    copy = db.execute("SELECT max(id) FROM assignments").fetchone()
    assert copy is not None and copy[0] != web_assignment
    assert response.status_code == 303
    assert response.headers["Location"].endswith(
        f"/teacher/assignment/{copy[0]}/edit/tekst"
    )
