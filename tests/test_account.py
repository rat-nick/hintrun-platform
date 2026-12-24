"""FR-102 (ticket 132): the Moj nalog page."""

import psycopg
from flask.testing import FlaskClient
from web_helpers import USERNAME, log_in, post_form


def test_a_visitor_is_sent_to_login(anon_client: FlaskClient) -> None:
    response = anon_client.get("/account")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_a_teacher_sees_appearance_language_and_password(
    logged_in_teacher: FlaskClient,
) -> None:
    page = logged_in_teacher.get("/account").get_data(as_text=True)
    assert 'id="izgled-h"' in page
    assert 'id="jezik-h"' in page
    assert 'id="lozinka-h"' in page
    assert page.count('name="theme"') == 3
    assert 'action="/theme"' in page
    assert 'hx-boost="false"' in page


def test_a_student_sees_no_language_section(logged_in_student: FlaskClient) -> None:
    page = logged_in_student.get("/account").get_data(as_text=True)
    assert 'id="izgled-h"' in page
    assert 'id="jezik-h"' not in page
    assert 'href="/password"' in page


def test_the_current_theme_is_checked(logged_in_student: FlaskClient) -> None:
    page = logged_in_student.get("/account").get_data(as_text=True)
    assert 'value="system" checked' in page


def test_saving_a_theme_comes_back_with_it_applied(
    logged_in_student: FlaskClient,
) -> None:
    response = post_form(
        logged_in_student, "/theme", {"theme": "dark", "next": "/account"}
    )
    assert response.headers["Location"] == "/account"
    page = logged_in_student.get("/account").get_data(as_text=True)
    assert 'data-theme="dark"' in page
    assert 'value="dark" checked' in page


def test_the_language_form_sets_the_language_cookie(
    logged_in_teacher: FlaskClient,
) -> None:
    response = logged_in_teacher.get("/language?lang=en&next=/account")
    assert response.headers["Location"] == "/account"
    assert "lang=en" in response.headers["Set-Cookie"]
    page = logged_in_teacher.get("/account").get_data(as_text=True)
    assert 'value="en" checked' in page
    assert logged_in_teacher.get("/language?lang=xx").status_code == 404


def test_not_reachable_during_a_forced_password_change(
    logged_in_student: FlaskClient, db: psycopg.Connection
) -> None:
    db.execute("UPDATE students SET must_change_password = TRUE")
    db.commit()
    post_form(logged_in_student, "/logout")
    log_in(logged_in_student, USERNAME)
    response = logged_in_student.get("/account")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/password")
