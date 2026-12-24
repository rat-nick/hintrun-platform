"""Web cases on the result pages and the assignment page (FR-77, FR-31).

Student and teacher pages draw a web case from one view (web_result.py) whose marks come
from judging.case_verdict, the worker's own comparison.
"""

import json
import re

import psycopg
import pytest
from flask.testing import FlaskClient
from web_helpers import EMAIL, PASSWORD, post_form

from hintrun.judging import case_verdict
from hintrun.testcases import HttpCase, parse_test_file
from hintrun.web_result import _as_json, _rows_json

STDERR = "SECRET_CASE_STDERR"

WEB_TESTS = """\
kind: http
database: |
  CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL);
cases:
  - name: registracija pa profil
    steps:
      - method: POST
        path: /register
        form: {username: maja}
        expect: {status: 201, text: registrovan}
      - method: GET
        path: /me
        query: {verbose: "1"}
        headers: {X-Key: kljuc}
        expect: {status: 200, json: {username: maja}, headers: {X-Seen: da}}
  - name: priprema bez provere
    steps:
      - method: POST
        path: /login
        json: {user: maja}
      - method: GET
        path: /me
        expect: {status: 200}
    db_check:
      query: SELECT username FROM users
      rows: [[maja]]
  - name: skriveni
    hidden: true
    steps:
      - method: GET
        path: /SECRET_PATH
        expect: {status: 418, text: SECRET_EXPECTED}
"""


def _answer(*responses: dict[str, object], rows: object = None) -> str:
    return json.dumps(
        {
            "responses": list(responses),
            "db_rows": rows,
            "db_error": None,
            "truncated": False,
        }
    )


def _response(status: int, text: str, **headers: list[str]) -> dict[str, object]:
    return {"status": status, "headers": headers, "text": text}


@pytest.fixture
def enrolled(logged_in_student: FlaskClient, valid_class_code: str) -> FlaskClient:
    response = post_form(
        logged_in_student, "/join-class", {"class_code": valid_class_code}
    )
    assert response.status_code == 302
    return logged_in_student


@pytest.fixture
def web(
    db: psycopg.Connection, valid_class_code: str, student_id: int
) -> tuple[int, int]:
    """A web assignment and a finished submission of the student: (assignment, submission)."""
    assignment = db.execute(
        """
        INSERT INTO assignments (
            class_id, title, description, test_file, reference_solution,
            time_limit_ms, memory_limit_mb, open
        )
        SELECT id, 'Web', 'Opis', %s, 'x', 1000, 64, TRUE FROM classes
        WHERE class_code = %s RETURNING id
        """,
        (WEB_TESTS, valid_class_code),
    ).fetchone()
    assert assignment is not None
    submission = db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status) "
        "VALUES (%s, %s, 'x', 'done') RETURNING id",
        (assignment[0], student_id),
    ).fetchone()
    assert submission is not None
    db.commit()
    return int(assignment[0]), int(submission[0])


def _result(
    db: psycopg.Connection,
    submission_id: int,
    name: str,
    outcome: str,
    output: str,
    hidden: bool = False,
) -> None:
    db.execute(
        "INSERT INTO test_results "
        "(submission_id, test_name, outcome, output, duration_ms, stderr_tail, hidden) "
        "VALUES (%s, %s, %s, %s, 5, %s, %s)",
        (submission_id, name, outcome, output, STDERR, hidden),
    )
    db.commit()


def _step_mark(page: str, number: int) -> str | None:
    # The task region before the results shows the example's steps unmarked.
    page = page.split('class="hr-split__side')[-1]
    found = re.search(rf'data-web-step="{number}"( data-mark="(\w+)")?', page)
    assert found is not None, f"no step {number} on the page"
    return found.group(2)


def test_a_failed_web_case_marks_each_step_and_the_differing_part(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    """His example: the POST answers as expected, the GET wrongly."""
    answer = _answer(
        _response(201, "registrovan"),
        _response(200, '{"username": "ana"}', **{"X-Seen": ["ne"]}),
    )
    _result(db, web[1], "registracija pa profil", "failed", answer)

    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)

    assert _step_mark(page, 1) == "passed"
    assert _step_mark(page, 2) == "failed"
    assert "POST /register" in page and "GET /me" in page
    for shown in [
        "{\n  &#34;verbose&#34;: &#34;1&#34;\n}",
        "{\n  &#34;X-Key&#34;: &#34;kljuc&#34;\n}",
        "registrovan",
    ]:
        assert shown in page
    assert "<mark>{\n  &#34;username&#34;: &#34;ana&#34;\n}</mark>" in page
    assert "<mark>ne</mark>" in page
    # The status of step 2 matched, so only the body and the header are marked.
    assert page.count("<mark>") == 2


def test_a_step_after_a_failed_one_still_gets_its_own_mark(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    answer = _answer(
        _response(500, "greska"),
        _response(200, '{"username": "maja"}', **{"X-Seen": ["da"]}),
    )
    _result(db, web[1], "registracija pa profil", "failed", answer)

    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)

    assert _step_mark(page, 1) == "failed"
    assert _step_mark(page, 2) == "passed"


def test_a_step_without_expect_has_no_mark_and_the_db_check_has_its_own(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    answer = _answer(_response(200, ""), _response(200, ""), rows=[["ana"]])
    _result(db, web[1], "priprema bez provere", "failed", answer)

    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)

    assert _step_mark(page, 1) is None
    assert _step_mark(page, 2) == "passed"
    assert 'data-web-db data-mark="failed"' in page
    assert "SELECT username FROM users" in page
    assert "[\n  [&#34;maja&#34;]\n]" in page
    assert "<mark>[\n  [&#34;ana&#34;]\n]</mark>" in page


def test_the_page_marks_what_the_judge_decides(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    """One implementation: the page's marks are judging.case_verdict's."""
    case = parse_test_file(WEB_TESTS).cases[0]
    assert isinstance(case, HttpCase)
    for output in [
        _answer(_response(201, "registrovan"), _response(200, '{"username":"maja"}')),
        _answer(_response(201, "registrovan"), _response(200, '{"username":"x"}')),
    ]:
        verdict = case_verdict(case, output)
        db.execute("DELETE FROM test_results")
        outcome = "passed" if verdict.verdict == "right" else "failed"
        _result(db, web[1], case.name, outcome, output)
        page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)
        assert [_step_mark(page, n) for n in (1, 2)] == [s.mark for s in verdict.steps]


def test_a_nul_in_a_returned_body_shows_as_the_nul_symbol(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    """Ticket 067: the stored line keeps the NUL escaped; the page shows where it was."""
    answer = _answer(_response(201, "registrovan\x00"), _response(200, "{}"))
    _result(db, web[1], "registracija pa profil", "failed", answer)

    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)

    assert _step_mark(page, 1) == "failed"
    assert "<mark>registrovan␀</mark>" in page
    assert "\x00" not in page


def test_a_crashed_web_case_shows_its_steps_as_sent_and_the_traceback(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    _result(db, web[1], "registracija pa profil", "error", "")

    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)

    assert "POST /register" in page and "GET /me" in page
    assert _step_mark(page, 1) is None and _step_mark(page, 2) is None
    assert STDERR in page


def test_a_hidden_web_case_shows_only_that_it_failed(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    answer = _answer(_response(200, "SECRET_RETURNED"))
    _result(db, web[1], "skriveni", "failed", answer, hidden=True)

    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)

    assert "Skriveni testovi: 1" in page
    for secret in ["SECRET_PATH", "SECRET_EXPECTED", "SECRET_RETURNED"]:
        assert secret not in page
    assert not _shows_418(page)


def _shows_418(page: str) -> bool:
    """418 as a whole number in the visible text. Not in a tag: row ids grow over a test
    session, so `/results/418` in a link or an id attribute appears by chance."""
    text = re.sub(r"<[^>]*>", " ", page)
    return re.search(r"(?<![\w-])418(?![\w-])", text) is not None


def test_the_418_check_ignores_ids_in_links_and_shows_the_status_in_text() -> None:
    """The flake: the old `\\b418\\b` on the raw page matched a link to row 418."""
    assert not _shows_418('<a href="/results/418" id="s-418">x</a>')
    assert _shows_418("<p>status 418</p>")


def test_a_case_hidden_since_it_ran_shows_no_detail(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    """Stored as visible, hidden in the tests now (D39)."""
    answer = _answer(_response(200, "SECRET_RETURNED"))
    _result(db, web[1], "skriveni", "failed", answer, hidden=False)

    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)

    for secret in ["SECRET_PATH", "SECRET_EXPECTED", "SECRET_RETURNED"]:
        assert secret not in page


def test_the_assignment_page_shows_the_first_visible_web_case_as_the_example(
    enrolled: FlaskClient, web: tuple[int, int]
) -> None:
    page = enrolled.get(f"/assignment/{web[0]}").get_data(as_text=True)

    assert "registracija pa profil" in page
    assert "POST /register" in page and "registrovan" in page
    assert "SECRET_PATH" not in page and "SECRET_EXPECTED" not in page
    assert "Vraćeno" not in page


def test_the_teacher_sees_every_web_case_hidden_ones_included(
    anon_client: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    # valid_class_code (through web) already made the class's teacher.
    login = post_form(anon_client, "/login", {"username": EMAIL, "password": PASSWORD})
    assert login.status_code == 302
    answer = _answer(_response(200, "SECRET_RETURNED"))
    _result(db, web[1], "skriveni", "failed", answer, hidden=True)

    page = anon_client.get(f"/teacher/submission/{web[1]}").get_data(as_text=True)

    assert "GET /SECRET_PATH" in page
    assert "SECRET_EXPECTED" in page and "SECRET_RETURNED" in page
    assert _step_mark(page, 1) == "failed"


def test_a_right_answer_over_the_memory_limit_still_gets_its_marks(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    answer = _answer(
        _response(201, "registrovan"),
        _response(200, '{"username": "maja"}', **{"X-Seen": ["da"]}),
    )
    _result(db, web[1], "registracija pa profil", "correct_mle", answer)

    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)

    assert _step_mark(page, 1) == "passed"
    assert _step_mark(page, 2) == "passed"


def test_json_values_are_indented_and_db_rows_take_one_line_each() -> None:
    assert _as_json({"b": {"ime": "Đorđe"}, "a": [1]}) == (
        '{\n  "b": {\n    "ime": "Đorđe"\n  },\n  "a": [\n    1\n  ]\n}'
    )
    assert _as_json(5) == "5" and _as_json([]) == "[]" and _as_json({}) == "{}"
    rows = _rows_json([[1, "Ana"], [2, "Marko"]])
    assert rows == '[\n  [1, "Ana"],\n  [2, "Marko"]\n]'
    assert _rows_json([]) == "[]"


def test_the_example_shows_the_expected_json_indented(
    enrolled: FlaskClient, web: tuple[int, int]
) -> None:
    page = enrolled.get(f"/assignment/{web[0]}").get_data(as_text=True)

    assert "{\n  &#34;username&#34;: &#34;maja&#34;\n}" in page


def test_a_returned_json_body_is_indented_only_when_json_is_expected_and_parses(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    pretty = "{\n  &#34;username&#34;: &#34;maja&#34;\n}"
    answer = _answer(
        _response(201, "registrovan"),
        _response(200, '{"username":"maja"}', **{"X-Seen": ["da"]}),
    )
    _result(db, web[1], "registracija pa profil", "passed", answer)
    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)
    assert page.count(pretty) >= 2  # expected and returned

    broken = _answer(_response(201, "registrovan"), _response(200, '{"a":{ne json'))
    db.execute("DELETE FROM test_results WHERE submission_id = %s", (web[1],))
    _result(db, web[1], "registracija pa profil", "failed", broken)
    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)
    assert "{&#34;a&#34;:{ne json" in page

    # Step 1 expects text: a JSON-looking body stays as returned.
    text_step = _answer(_response(201, '{"x":1}'), _response(200, "{}"))
    db.execute("DELETE FROM test_results WHERE submission_id = %s", (web[1],))
    _result(db, web[1], "registracija pa profil", "failed", text_step)
    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)
    assert "{&#34;x&#34;:1}" in page


def test_db_check_rows_show_one_per_line(
    enrolled: FlaskClient, db: psycopg.Connection, web: tuple[int, int]
) -> None:
    answer = _answer(_response(200, ""), _response(200, ""), rows=[["maja"], ["ana"]])
    _result(db, web[1], "priprema bez provere", "failed", answer)

    page = enrolled.get(f"/results/{web[1]}").get_data(as_text=True)

    assert "[\n  [&#34;maja&#34;],\n  [&#34;ana&#34;]\n]" in page
