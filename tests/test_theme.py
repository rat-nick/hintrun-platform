"""FR-99 (ticket 129): the theme is stored per account, or in a cookie for a visitor,
and every page carries it as data-theme on <html>."""

import re
from pathlib import Path

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from web_helpers import (
    EMAIL,
    PASSWORD,
    USERNAME,
    log_in,
    post_form,
    read_session,
    seed_student,
)

import hintrun

STYLE_CSS = Path(hintrun.__file__).parent / "static" / "style.css"


def stored_theme(db: psycopg.Connection, table: str, key: str) -> str:
    query = {
        "teachers": "SELECT theme FROM teachers WHERE email = %s",
        "students": "SELECT theme FROM students WHERE username = %s",
    }[table]
    db.rollback()  # see the rows the app committed since this connection's last read
    row = db.execute(query, (key,)).fetchone()
    assert row is not None
    return str(row[0])


def html_tag(client: FlaskClient, url: str) -> str:
    page = client.get(url, follow_redirects=True).get_data(as_text=True)
    match = re.search(r"<html[^>]*>", page)
    assert match, "no <html> tag"
    return match.group(0)


def test_a_teacher_choice_follows_them_to_another_browser(
    app: Flask, logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assert "data-theme" not in html_tag(logged_in_teacher, "/teacher/")

    response = post_form(
        logged_in_teacher, "/theme", {"theme": "dark", "next": "/teacher/"}
    )
    assert response.status_code == 302
    assert response.headers["Location"] == "/teacher/"
    assert 'data-theme="dark"' in html_tag(logged_in_teacher, "/teacher/")
    assert stored_theme(db, "teachers", EMAIL) == "dark"

    other_browser = app.test_client()
    log_in(other_browser, EMAIL)
    assert 'data-theme="dark"' in html_tag(other_browser, "/teacher/")


def test_a_student_choice_follows_them_after_logout_and_login(
    app: Flask, logged_in_student: FlaskClient, db: psycopg.Connection
) -> None:
    post_form(logged_in_student, "/theme", {"theme": "light"})
    assert 'data-theme="light"' in html_tag(logged_in_student, "/")
    assert stored_theme(db, "students", USERNAME) == "light"

    post_form(logged_in_student, "/logout")
    other_browser = app.test_client()
    log_in(other_browser, USERNAME)
    assert 'data-theme="light"' in html_tag(other_browser, "/")


def test_system_renders_no_data_theme(logged_in_student: FlaskClient) -> None:
    post_form(logged_in_student, "/theme", {"theme": "dark"})
    post_form(logged_in_student, "/theme", {"theme": "system"})
    tag = html_tag(logged_in_student, "/")
    assert "data-theme" not in tag
    page = logged_in_student.get("/", follow_redirects=True).get_data(as_text=True)
    assert '<meta name="color-scheme" content="light dark">' in page


def test_a_chosen_theme_fixes_the_color_scheme_meta(
    logged_in_student: FlaskClient,
) -> None:
    post_form(logged_in_student, "/theme", {"theme": "light"})
    page = logged_in_student.get("/", follow_redirects=True).get_data(as_text=True)
    assert '<meta name="color-scheme" content="light">' in page


def test_a_visitor_keeps_the_choice_in_a_cookie(anon_client: FlaskClient) -> None:
    response = post_form(anon_client, "/theme", {"theme": "dark", "next": "/login"})
    assert response.status_code == 302
    assert response.headers["Location"] == "/login"
    cookie = response.headers["Set-Cookie"]
    assert cookie.startswith("theme=dark;")
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie
    assert "Max-Age=31536000" in cookie
    assert 'data-theme="dark"' in html_tag(anon_client, "/login")


def test_logging_in_keeps_the_account_choice_not_the_cookie(
    anon_client: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    post_form(anon_client, "/theme", {"theme": "dark"})
    log_in(anon_client, USERNAME)
    assert "data-theme" not in html_tag(anon_client, "/")
    assert stored_theme(db, "students", USERNAME) == "system"


def test_logging_in_applies_a_stored_light_over_a_dark_cookie(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)
    db.execute("UPDATE students SET theme = 'light' WHERE username = %s", (USERNAME,))
    db.commit()
    anon_client.set_cookie("theme", "dark")
    log_in(anon_client, USERNAME, PASSWORD)
    assert 'data-theme="light"' in html_tag(anon_client, "/")


def test_a_change_on_another_browser_shows_on_the_next_page(
    app: Flask, logged_in_student: FlaskClient
) -> None:
    other_browser = app.test_client()
    log_in(other_browser, USERNAME)
    post_form(other_browser, "/theme", {"theme": "dark"})
    assert 'data-theme="dark"' in html_tag(logged_in_student, "/")
    # Not in the session cookie: a response that was in flight would put it back.
    assert "theme" not in read_session(logged_in_student)
    assert "theme" not in read_session(other_browser)


@pytest.mark.parametrize(
    "target", ["https://evil.example/", "//evil.example/", "/\t/evil.example"]
)
def test_the_route_does_not_redirect_off_site(
    anon_client: FlaskClient, target: str
) -> None:
    response = post_form(anon_client, "/theme", {"theme": "light", "next": target})
    assert response.headers["Location"] == "/"


@pytest.mark.parametrize(
    "headers",
    [{"HX-Request": "true"}, {"Accept": "application/json"}],
    ids=["htmx", "json"],
)
def test_a_script_gets_204(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    headers: dict[str, str],
) -> None:
    response = post_form(
        logged_in_teacher, "/theme", {"theme": "light"}, headers=headers
    )
    assert response.status_code == 204
    assert "theme=light" in response.headers["Set-Cookie"]
    assert stored_theme(db, "teachers", EMAIL) == "light"


def test_a_browser_accept_header_gets_the_redirect(
    logged_in_teacher: FlaskClient,
) -> None:
    browser_accept = "text/html,application/xhtml+xml,*/*;q=0.8"
    response = post_form(
        logged_in_teacher,
        "/theme",
        {"theme": "light"},
        headers={"Accept": browser_accept},
    )
    assert response.status_code == 302


@pytest.mark.parametrize("value", ["blue", "", "DARK"])
def test_another_value_is_refused_and_nothing_is_stored(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, value: str
) -> None:
    response = post_form(logged_in_teacher, "/theme", {"theme": value})
    assert response.status_code == 400
    assert "theme=" not in response.headers.get("Set-Cookie", "")
    assert stored_theme(db, "teachers", EMAIL) == "system"


def test_without_the_csrf_token_nothing_is_stored(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    response = logged_in_teacher.post("/theme", data={"theme": "dark"})
    assert response.status_code == 400
    assert stored_theme(db, "teachers", EMAIL) == "system"


def test_the_database_refuses_an_unknown_theme(conn: psycopg.Connection) -> None:
    row = conn.execute(
        "INSERT INTO students (username, name, password_hash) "
        "VALUES ('2024-1a-99', 'S', 'h') RETURNING theme"
    ).fetchone()
    assert row == ("system",)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO teachers (email, name, password_hash, theme) "
            "VALUES ('t@example.com', 'T', 'h', 'blue')"
        )


def dark_declarations(css: str, selector: str) -> list[str]:
    start = css.index(selector + " {")
    body = css[start : css.index("}", start)]
    return [line.strip() for line in body.splitlines()[1:] if line.strip()]


def test_both_dark_blocks_hold_the_same_tokens() -> None:
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert "@media (prefers-color-scheme: dark) {\n  :root:not([data-theme]) {" in css
    chosen = dark_declarations(css, '[data-theme="dark"]')
    device = dark_declarations(css, ":root:not([data-theme])")
    assert chosen and chosen == device
