"""FR-101 (ticket 131): one styled 404 page for every role.

Before this ticket no route answered 403 for "not yours": every such case already
aborted with 404 (wrong role in role_guard and staff_guard, another teacher's class,
assignment or submission, a student's foreign result), but all of them showed
Werkzeug's plain page. They now show this page; the CSRF refusal and the forced
password change (D46) are not 404s and are not touched.
"""

import psycopg
from flask.testing import FlaskClient
from web_helpers import seed_class, seed_teacher
from werkzeug.test import TestResponse

MISSING = "/no/such/page"


def main_of(response: TestResponse) -> str:
    page = response.get_data(as_text=True)
    return page[page.index("<main") :]


def test_a_visitor_gets_the_page_with_a_login_button(anon_client: FlaskClient) -> None:
    response = anon_client.get(MISSING)
    page = response.get_data(as_text=True)
    assert response.status_code == 404
    assert "Greška 404" in page
    assert "Ova stranica ne postoji" in page
    assert 'class="hr-btn hr-btn--primary" href="/login"' in page
    assert "Na prijavu" in page
    assert "hr-header" in page


def test_a_student_gets_the_page_with_a_button_to_their_classes(
    logged_in_student: FlaskClient,
) -> None:
    response = logged_in_student.get(MISSING)
    page = response.get_data(as_text=True)
    assert response.status_code == 404
    assert "Ova stranica ne postoji" in page
    assert "Na moje predmete" in page
    assert "javi nastavniku" in page
    assert 'class="hr-btn hr-btn--primary" href="/dashboard"' in page


def test_a_teacher_gets_the_page_with_a_button_to_classes(
    logged_in_teacher: FlaskClient,
) -> None:
    response = logged_in_teacher.get(MISSING)
    page = response.get_data(as_text=True)
    assert response.status_code == 404
    assert "Na kurseve" in page
    assert "javite administratoru" in page


def test_another_teachers_class_looks_like_a_missing_page(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    other = seed_teacher(db, email="other@example.com")
    class_id = seed_class(db, other, code="OTHERCODE1")
    foreign = logged_in_teacher.get(f"/teacher/class/{class_id}")
    missing = logged_in_teacher.get("/teacher/class/999999")
    assert foreign.status_code == missing.status_code == 404
    # The header holds the requested path (language switch): compare the page body.
    assert main_of(foreign) == main_of(missing)


def test_a_student_on_a_teacher_page_gets_the_same_page(
    logged_in_student: FlaskClient,
) -> None:
    response = logged_in_student.get("/teacher/")
    assert response.status_code == 404
    assert "Na moje predmete" in response.get_data(as_text=True)


def test_a_teacher_on_a_student_page_gets_the_same_page(
    logged_in_teacher: FlaskClient,
) -> None:
    response = logged_in_teacher.get("/dashboard")
    assert response.status_code == 404
    assert "Na kurseve" in response.get_data(as_text=True)


def test_the_english_page_is_in_english(anon_client: FlaskClient) -> None:
    anon_client.get("/language/en")
    page = anon_client.get(MISSING).get_data(as_text=True)
    assert "This page does not exist" in page
    assert "Error 404" in page
    assert "To the login" in page
    assert "Ova stranica" not in page
