"""FR-85 (ticket 075): the messages a teacher gets from the roster import, the test case
form and the web test form follow the page language, and Serbian pages stay as they were."""

import io
import re

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import seed_class_with_student, teacher_id_of
from test_teacher_routes import assignment_form
from test_web_assignment_pages import web_form
from web_helpers import EMAIL, csrf_token_for, post_form

from hintrun.i18n import LOCALE_DIR, read_catalog

TEMPLATES = LOCALE_DIR.parent / "templates"
BAD_ROSTER = (
    "username,firstname,lastname,password\n"
    "2425-3a-01,Ana,Petrovic,start-4821\n"
    "2425-3a-02,Marko,Jovanovic,short\n"
)


@pytest.fixture
def class_id(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return seed_class_with_student(db, teacher_id_of(db, EMAIL), "ENGCLASS01", "s-1")[0]


def _check_roster(client: FlaskClient) -> str:
    response = client.post(
        "/roster/import",
        data={
            "roster": (io.BytesIO(BAD_ROSTER.encode()), "roster.csv"),
            "mode": "check",
            "csrf_token": csrf_token_for(client),
        },
        content_type="multipart/form-data",
    )
    return response.get_data(as_text=True)


def test_roster_problems_follow_the_page_language(
    logged_in_teacher: FlaskClient,
) -> None:
    serbian = _check_roster(logged_in_teacher)
    assert "Lozinka mora imati bar 8 znakova." in serbian

    logged_in_teacher.get("/language/en")
    english = _check_roster(logged_in_teacher)
    assert "The password must have at least 8 characters." in english
    assert "1 row has an error" in english
    assert "Lozinka" not in english


def test_case_form_problems_follow_the_page_language(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    url = f"/teacher/class/{class_id}/assignments/new"
    form = assignment_form(title="", **{"case-0-name": ""})

    serbian = post_form(logged_in_teacher, url, form).get_data(as_text=True)
    assert "Unesite naslov." in serbian
    assert "Unesite naziv testa." in serbian

    logged_in_teacher.get("/language/en")
    english = post_form(logged_in_teacher, url, form).get_data(as_text=True)
    assert "Enter a title." in english
    assert "Enter a test name." in english
    assert "The assignment was not saved" in english
    assert "Unesite" not in english


def test_web_test_form_problems_follow_the_page_language(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    url = f"/teacher/class/{class_id}/assignments/new"
    form = web_form(database_sql="", cases_yaml="cases: [")

    serbian = post_form(logged_in_teacher, url, form).get_data(as_text=True)
    assert "Unesite SQL baze" in serbian

    logged_in_teacher.get("/language/en")
    english = post_form(logged_in_teacher, url, form).get_data(as_text=True)
    assert "Enter the database SQL" in english
    assert "The tests are not valid YAML" in english
    assert "Unesite" not in english


def test_counted_words_agree_in_both_languages(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = teacher_id_of(db, EMAIL)
    seed_class_with_student(db, me, "ENGCLASS02", "s-2")

    serbian = logged_in_teacher.get("/teacher/").get_data(as_text=True)
    assert "1 kurs, 1 aktivan" in serbian

    logged_in_teacher.get("/language/en")
    english = logged_in_teacher.get("/teacher/").get_data(as_text=True)
    assert "1 class, 1 active" in english


def test_every_counted_word_on_a_teacher_page_has_an_english_form() -> None:
    """`sr_plural` words are translated by catalog lookup: a missing one would show Serbian."""
    catalog = read_catalog()
    pattern = re.compile(r'sr_plural\([^"]*"([^"]*)", *"([^"]*)", *"([^"]*)"')
    missing = []
    for path in sorted(TEMPLATES.glob("*.html")):
        if path.name.startswith("admin"):
            continue
        for one, few, _many in pattern.findall(path.read_text(encoding="utf-8")):
            missing += [f"{path.name}: {w}" for w in (one, few) if w not in catalog]
    assert missing == []
