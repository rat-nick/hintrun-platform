"""FR-81: the prompt a teacher copies into an LLM to get test cases (ticket 064)."""

import re

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from flask_apps import SHOP_TEST_FILE
from staff_helpers import (
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from test_teacher_routes import assignment_form
from test_web_assignment_pages import web_form
from web_helpers import EMAIL, post_form

from hintrun.llm_prompt import STDIN_EXAMPLE, WEB_EXAMPLE, build_llm_prompt
from hintrun.test_case_form import rows_from_pasted_yaml, to_test_file
from hintrun.testcases import (
    INPUT_MAX_LENGTH,
    MAX_CASES_PER_TEST_FILE,
    NAME_MAX_LENGTH,
    parse_stdin_test_file,
    parse_test_file,
)
from hintrun.web_test_form import (
    EXAMPLE_CASES,
    WebFields,
    build_test_file,
    fields_from_test_file,
)

SHOP = fields_from_test_file(SHOP_TEST_FILE)

# What an LLM answers when it follows the prompt, for a sample assignment: one yaml
# block and, when a solution was asked for, a second block.
STDIN_ANSWER = """Evo testova.

```yaml
cases:
  - name: primer iz opisa
    input: |
      2
      3
    expected_output: |
      5
  - name: negativni brojevi
    hidden: true
    input: |
      -4
      1
    expected_output: |
      -3
  - name: velike vrednosti
    hidden: true
    input: |
      100000
      200000
    expected_output: |
      300000
```

```python
a = int(input())
b = int(input())
print(a + b)
```
"""
WEB_ANSWER = """```yaml
cases:
  - name: lista stavki sa limitom
    steps:
      - method: GET
        path: /api/items
        query: {limit: "2"}
        headers: {X-Api-Key: tajni-kljuc}
        expect:
          status: 200
          json: [{name: olovka, price: 50.0}, {name: sveska, price: 120.5}]
  - name: profil bez prijave
    steps:
      - method: GET
        path: /me
        expect: {status: 401}
```
"""


def _first_yaml_block(answer: str) -> str:
    found = re.search(r"```yaml\n(.*?)```", answer, re.DOTALL)
    assert found is not None
    return found.group(1)


def _build(app: Flask, kind: str = "stdin", **over: object) -> str:
    args: dict[str, object] = {
        "kind": kind,
        "description": "Učitaj dva broja i ispiši zbir.",
        "solution": "",
        "language": "Python",
        "database": "",
        "want_solution": False,
    }
    args.update(over)
    with app.test_request_context():
        return build_llm_prompt(**args)  # type: ignore[arg-type]


@pytest.mark.parametrize("kind", ["stdin", "http"])
def test_prompt_states_format_limits_and_rules(app: Flask, kind: str) -> None:
    text = _build(app, kind)

    assert "Učitaj dva broja i ispiši zbir." in text
    assert f"Najviše {MAX_CASES_PER_TEST_FILE} testova" in text
    assert f"najviše {NAME_MAX_LENGTH} znakova" in text
    assert "jedinstven" in text
    if kind == "stdin":
        assert "hidden: true" in text
        assert "Prvi test koji nije skriven učenici vide" in text
    else:
        # His rule, 2026-11-30: web (Flask) assignments have no hidden tests.
        assert "hidden" not in text.replace("ne piši ključ hidden", "")
        assert "Svi testovi su vidljivi" in text
    assert "granične slučajeve" in text
    assert "jednim blokom koda ```yaml" in text
    assert "pokrećeš kod" not in text  # there is no solution to run
    assert "REŠENJE" not in text  # not asked for
    if kind == "stdin":
        assert f"najviše {INPUT_MAX_LENGTH} znakova" in text


def test_solution_request_adds_a_separate_block_in_the_selected_language(
    app: Flask,
) -> None:
    plain = _build(app)
    asked = _build(app, want_solution=True, language="NASM")

    assert "referentno rešenje u jeziku: NASM" in asked
    assert "pokrećeš kod" in asked
    assert "poseban blok koda" in asked
    assert "referentno rešenje" not in plain
    assert asked != plain
    assert "app.db" not in asked  # a stdin program has no database


def test_web_solution_request_uses_app_db_and_never_defines_the_schema(
    app: Flask,
) -> None:
    # His rule, 2026-11-30: the harness builds app.db from the teacher's SQL, so a
    # reference solution that creates its own schema hides a mismatch with that SQL.
    asked = _build(app, "http", want_solution=True)

    assert "nikad ne pravi šemu baze" in asked
    assert "CREATE TABLE" in asked
    assert 'sqlite3.connect("app.db")' in asked
    assert "app.db" not in _build(app, "http")  # only with the solution request


def test_typed_solution_and_database_are_included_only_when_typed(app: Flask) -> None:
    web = _build(app, "http", database="CREATE TABLE t (id INTEGER);", solution="x=1")
    assert "CREATE TABLE t (id INTEGER);" in web
    assert "x=1" in web and "(Python)" in web
    assert "pokrećeš kod" in web and "moje rešenje" in web

    bare = _build(app, "http")
    assert "SQL BAZE" not in bare
    assert "=== REŠENJE ===" not in bare

    stdin = _build(app, database="CREATE TABLE t (id INTEGER);")
    assert "CREATE TABLE" not in stdin  # a stdin assignment has no database


def test_examples_are_valid_and_the_web_one_is_fr79s(app: Flask) -> None:
    parse_stdin_test_file(STDIN_EXAMPLE)
    assert WEB_EXAMPLE is EXAMPLE_CASES
    assert build_test_file(WebFields(SHOP.database, WEB_EXAMPLE)).problems == []
    assert WEB_EXAMPLE in _build(app, "http")
    assert STDIN_EXAMPLE in _build(app)


def test_stdin_answer_loads_through_fr80(app: Flask) -> None:
    rows = rows_from_pasted_yaml(_first_yaml_block(STDIN_ANSWER))

    assert [r.name for r in rows] == [
        "primer iz opisa",
        "negativni brojevi",
        "velike vrednosti",
    ]
    assert [r.hidden for r in rows] == [False, True, True]
    parse_stdin_test_file(to_test_file(rows))


def test_web_answer_saves_through_the_yaml_field(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "LLMCLASS01", "s-1"
    )
    answer = _first_yaml_block(WEB_ANSWER)

    post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        web_form(cases_yaml=answer),
    )

    row = db.execute("SELECT test_file FROM assignments").fetchone()
    assert row is not None
    saved = parse_test_file(str(row[0]))
    assert [c.name for c in saved.cases] == [
        "lista stavki sa limitom",
        "profil bez prijave",
    ]
    assert not any(c.hidden for c in saved.cases)


@pytest.fixture
def class_id(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    found, _ = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "LLMCLASS02", "s-2"
    )
    return found


def test_stdin_form_has_the_button_and_a_foldout_with_the_prompt_as_drawn(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    page = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(description="Zbir iz forme", action="add_case"),
    ).get_data(as_text=True)

    assert "Kopiraj upit za LLM" in page
    assert "Traži i rešenje" in page
    assert "<summary>Upit za LLM</summary>" in page
    assert "Zbir iz forme" in page.split("<summary>Upit za LLM</summary>")[1]
    assert "referentno rešenje u jeziku: Python" in page
    assert "⟦OPIS⟧" in page  # the live text for the button


def test_web_form_has_the_button_with_the_database_in_the_foldout(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    page = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        web_form(action="nothing", database_sql="CREATE TABLE zz (id INTEGER);"),
    ).get_data(as_text=True)

    assert "Kopiraj upit za LLM" in page
    assert (
        "CREATE TABLE zz (id INTEGER);"
        in page.split("<summary>Upit za LLM</summary>")[1]
    )


def test_button_is_absent_when_tests_are_locked(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    teacher = teacher_id_of(db, EMAIL)
    cls, student = seed_class_with_student(db, teacher, "LLMCLASS03", "s-3")
    assignment = seed_assignment(db, cls)
    seed_submission(db, assignment, student)

    page = logged_in_teacher.get(
        f"/teacher/assignment/{assignment}/edit/resenje"
    ).get_data(as_text=True)

    assert "Kopiraj upit za LLM" not in page
