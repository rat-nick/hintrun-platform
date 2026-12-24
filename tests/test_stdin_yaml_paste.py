"""FR-80: paste stdin test cases as YAML into the row editor (ticket 063)."""

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    TEST_FILE,
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from step_helpers import start_assignment, step_url
from test_teacher_routes import assignment_form
from web_helpers import EMAIL, post_form

from hintrun.test_case_form import CaseRow, to_test_file

YAML = """cases:
  - name: prvi
    hidden: true
    input: |
      4
      5
    expected_output: |
      9
  - name: drugi
    input: "1\\n2\\n"
    expected_output: "3\\n"
"""
PASTED_ROWS = [
    CaseRow("prvi", True, "4\n5", "9"),
    CaseRow("drugi", False, "1\n2", "3"),
]
HTTP_YAML = "kind: http\ndatabase: ''\ncases: []\n"


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def _load(client: FlaskClient, url: str, text: str, **over: str) -> tuple[int, str]:
    form = assignment_form(action="load_yaml", yaml_paste=text, **over)
    response = post_form(client, url, form)
    return response.status_code, response.data.decode()


def _count(db: psycopg.Connection) -> int:
    row = db.execute("SELECT COUNT(*) FROM assignments").fetchone()
    assert row is not None
    return int(row[0])


def test_load_on_new_form_replaces_rows_keeps_fields_saves_nothing(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    url = f"/teacher/class/{class_id}/assignments/new"

    status, body = _load(logged_in_teacher, url, YAML, reference_solution="print(42)")

    assert status == 200
    assert 'name="case_count" value="2"' in body
    assert 'value="prvi"' in body and 'value="drugi"' in body
    assert "mali brojevi" not in body
    assert "print(42)" in body
    assert "Učitani testovi: 2" in body
    assert _count(db) == 0


def test_save_after_load_stores_the_pasted_cases_and_example_points_at_first_visible(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    url = f"/teacher/class/{class_id}/assignments/new"
    _, body = _load(logged_in_teacher, url, YAML)
    assert "<strong>test 2</strong>" in body  # test 1 is hidden

    # The browser then posts the redrawn rows.
    form = assignment_form(
        **{
            "case-0-name": "prvi",
            "case-0-input": "4\r\n5",
            "case-0-expected": "9",
            "case-1-name": "drugi",
            "case-1-input": "1\r\n2",
            "case-1-expected": "3",
        },
    )
    form["case-0-hidden"] = "on"
    del form["case-1-hidden"]
    assert post_form(logged_in_teacher, url, form).status_code == 303
    row = db.execute("SELECT test_file FROM assignments").fetchone()
    assert row == (to_test_file(PASTED_ROWS),)


def test_load_on_edit_form_does_not_touch_the_database(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    status, body = _load(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/edit", YAML
    )

    assert status == 200 and 'value="prvi"' in body
    assert db.execute("SELECT test_file FROM assignments").fetchone() == (TEST_FILE,)


def test_fenced_block_is_accepted(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    url = f"/teacher/class/{class_id}/assignments/new"

    status, body = _load(logged_in_teacher, url, f"```yaml\n{YAML}```\n")

    assert status == 200 and 'value="prvi"' in body


LONG = "x" * 101
ONE_CASE = "cases:\n  - {{name: a, input: {i}, expected_output: {o}}}\n"
BAD_PASTES = {
    "empty": "  \n",
    "not yaml": "cases: [unclosed",
    "bare list": "- name: a\n  input: ''\n  expected_output: ''\n",
    "web file": HTTP_YAML,
    "duplicate names": "cases:\n"
    + "  - {name: a, input: '', expected_output: ''}\n" * 2,
    "long name": f"cases:\n  - {{name: {LONG}, input: '', expected_output: ''}}\n",
    "too many cases": "cases:\n"
    + "".join(
        f"  - {{name: c{i}, input: '', expected_output: ''}}\n" for i in range(101)
    ),
    "long input": ONE_CASE.format(i="y" * 1001, o="''"),
    "deeply nested": "[" * 100000,
    "too large": "# " + "x" * 300000,
    "long output": ONE_CASE.format(i="''", o="y" * 1001),
}


@pytest.mark.parametrize("pasted", BAD_PASTES.values(), ids=BAD_PASTES.keys())
def test_refused_paste_keeps_rows_and_text(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection, pasted: str
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    url = f"/teacher/class/{class_id}/assignments/new"

    status, body = _load(logged_in_teacher, url, pasted)

    assert status == 400
    assert 'id="yaml-paste-err"' in body
    assert "{{" not in body
    assert 'value="mali brojevi"' in body and 'name="case_count" value="2"' in body
    assert pasted.strip()[:12] in body or not pasted.strip()
    assert _count(db) == 0


def test_locked_form_has_no_box_and_forged_load_changes_nothing(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student_id)
    url = f"/teacher/assignment/{assignment_id}/edit"

    assert "yaml-paste" not in logged_in_teacher.get(url).data.decode()
    status, _ = _load(logged_in_teacher, url, YAML)

    assert status == 303
    row = db.execute("SELECT test_file FROM assignments").fetchone()
    assert row == (TEST_FILE,)


def test_web_form_has_no_box(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    stdin_id = start_assignment(logged_in_teacher, class_id)
    web_id = start_assignment(logged_in_teacher, class_id, kind="http")
    stdin_page = logged_in_teacher.get(step_url(stdin_id, "resenje")).data.decode()
    web_page = logged_in_teacher.get(step_url(web_id, "resenje")).data.decode()
    assert "yaml-paste" in stdin_page
    assert "yaml-paste" not in web_page
