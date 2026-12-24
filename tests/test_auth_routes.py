import re
from datetime import datetime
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
    seed_teacher,
)
from werkzeug.test import TestResponse

from hintrun.app import create_app
from hintrun.config import load_settings
from hintrun.request_context import login_required

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"


def read_last_login(db_url: str, student_id: int) -> datetime | None:
    # A second connection: sees only what the route actually committed.
    with psycopg.connect(db_url) as other:
        row = other.execute(
            "SELECT last_login FROM students WHERE id = %s", (student_id,)
        ).fetchone()
    assert row is not None
    value = row[0]
    assert value is None or isinstance(value, datetime)
    return value


# --- GET ---


def test_login_page_renders_the_form(anon_client: FlaskClient) -> None:
    response = anon_client.get("/login")

    assert response.status_code == 200
    assert b'name="username"' in response.data
    assert b'name="password"' in response.data
    assert b"hr-alert--error" not in response.data


# --- failed logins ---


def test_wrong_password_gives_401_and_an_empty_session(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)

    response = log_in(anon_client, USERNAME, "wrong password")

    assert response.status_code == 401
    assert "user_id" not in read_session(anon_client)


def test_unknown_user_and_wrong_password_look_identical(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    # The page must not reveal which usernames exist (D29).
    seed_student(db)

    wrong_password = post_form(
        anon_client, "/login", {"username": USERNAME, "password": "wrong password"}
    )
    unknown_user = post_form(
        anon_client, "/login", {"username": "2024-1a-99", "password": "wrong password"}
    )

    assert wrong_password.status_code == unknown_user.status_code == 401
    assert b"hr-alert--error" in wrong_password.data
    # Same page apart from the CSRF token and the username the visitor typed.
    assert without_variable_parts(
        wrong_password.data, USERNAME
    ) == without_variable_parts(unknown_user.data, "2024-1a-99")


def without_variable_parts(body: bytes, username: str) -> str:
    text = body.decode()
    text = re.sub(r'name="csrf_token" value="[^"]*"', "", text)
    return text.replace(username, "")


def test_failed_login_page_says_what_to_check_and_marks_both_fields(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)

    body = log_in(anon_client, USERNAME, "wrong password").data.decode()

    assert "Korisničko ime ili lozinka nisu tačni." in body
    assert "Proverite da li je uključen Caps Lock i da li kucate latinicom." in body
    assert body.count('aria-invalid="true"') == 2
    assert 'id="login-err"' in body
    assert body.count("login-err") >= 3
    assert f'value="{USERNAME}"' in body
    assert "wrong password" not in body


def test_missing_password_keeps_its_own_message_and_the_typed_username(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)

    response = post_form(anon_client, "/login", {"username": USERNAME, "password": ""})
    body = response.data.decode()

    assert response.status_code == 400
    assert "Unesite korisničko ime i lozinku." in body
    assert "Proverite da li je uključen Caps Lock" not in body
    assert f'value="{USERNAME}"' in body


def test_login_page_has_the_new_copy_and_no_script_output(
    anon_client: FlaskClient,
) -> None:
    body = anon_client.get("/login").data.decode()

    assert "hintrun: vežbanje programiranja uz savete." in body
    assert "u Pythonu" not in body
    assert "<details" in body and "Zaboravljena lozinka?" in body
    assert "nastavnicima administrator škole." in body
    assert "Zapamti me" in body
    assert 'href="/#lista-cekanja"' in body
    # The warning is filled in by login-caps.js only: the server renders it empty.
    assert re.search(r'id="caps-note"[^>]*aria-live="polite"[^>]*></p>', body)
    assert "style=" not in body
    assert "aria-invalid" not in body


@pytest.mark.parametrize(
    "form",
    [
        {},
        {"username": USERNAME},
        {"password": PASSWORD},
        {"username": "", "password": PASSWORD},
        {"username": USERNAME, "password": ""},
    ],
)
def test_missing_fields_give_400_and_an_empty_session(
    anon_client: FlaskClient, db: psycopg.Connection, form: dict[str, str]
) -> None:
    seed_student(db)

    response = post_form(anon_client, "/login", form)

    assert response.status_code == 400
    assert "user_id" not in read_session(anon_client)


def test_failed_login_does_not_echo_the_password(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)

    response = log_in(anon_client, USERNAME, "wrong password")

    assert b"wrong password" not in response.data


def test_failed_login_leaves_last_login_unset(
    anon_client: FlaskClient, db: psycopg.Connection, db_url: str
) -> None:
    student_id = seed_student(db)

    log_in(anon_client, USERNAME, "wrong password")

    assert read_last_login(db_url, student_id) is None


# --- successful logins ---


def test_student_login_redirects_and_stores_id_and_role_only(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    student_id = seed_student(db)

    response = log_in(anon_client, USERNAME)

    assert response.status_code == 302
    # Nothing else: no name, username or email in the cookie (D17, D29).
    assert read_session(anon_client) == {
        "user_id": student_id,
        "user_role": "student",
        "_permanent": True,
    }


def test_teacher_login_stores_the_teacher_role(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    teacher_id = seed_teacher(db)

    response = log_in(anon_client, EMAIL)

    assert response.status_code == 302
    session = read_session(anon_client)
    assert session["user_id"] == teacher_id
    assert session["user_role"] == "teacher"


def test_successful_login_persists_last_login(
    anon_client: FlaskClient, db: psycopg.Connection, db_url: str
) -> None:
    # The route must commit: get_conn() does not, and the connection is rolled back
    # when the request ends.
    student_id = seed_student(db)
    assert read_last_login(db_url, student_id) is None

    log_in(anon_client, USERNAME)

    assert read_last_login(db_url, student_id) is not None


def test_login_discards_whatever_was_in_the_session_before(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    # Session fixation: nothing set before login may survive it.
    seed_student(db)
    with anon_client.session_transaction() as session:
        session["planted"] = "by an attacker"

    log_in(anon_client, USERNAME)

    assert "planted" not in read_session(anon_client)


def test_a_new_login_replaces_the_previous_user(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)
    teacher_id = seed_teacher(db)
    log_in(anon_client, USERNAME)

    log_in(anon_client, EMAIL)

    session = read_session(anon_client)
    assert session["user_id"] == teacher_id
    assert session["user_role"] == "teacher"


# --- cookie flags (D29) ---


def session_cookie(response: TestResponse) -> str:
    headers = response.headers.getlist("Set-Cookie")
    cookies = [h for h in headers if h.startswith("session=")]
    assert len(cookies) == 1
    return str(cookies[0])


def test_session_cookie_is_httponly_samesite_lax_with_a_lifetime(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)

    cookie = session_cookie(log_in(anon_client, USERNAME))

    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie
    # Permanent session: without Max-Age/Expires it would last until the browser closes.
    assert "Expires=" in cookie or "Max-Age=" in cookie


def test_session_cookie_is_secure_by_default(
    db: psycopg.Connection, db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_student(db)
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.delenv("SESSION_COOKIE_SECURE")
    secure_client = create_app(load_settings(REPO_CONFIG)).test_client()

    # The cookie is Secure, so the whole exchange has to happen over https. The token
    # is read from the page because session_transaction() talks plain http.
    page = secure_client.get("/login", base_url="https://localhost")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True))
    assert match is not None
    cookie = session_cookie(
        secure_client.post(
            "/login",
            data={
                "username": USERNAME,
                "password": PASSWORD,
                "csrf_token": match.group(1),
            },
            base_url="https://localhost",
        )
    )

    assert "Secure" in cookie


# --- logged-in state ---


LANDING = "(landing page)"


def home_of(client: FlaskClient) -> str:
    """Where "/" sends this client. It follows the role in the session; a visitor who is
    not logged in gets the landing page, not a redirect (FR-94)."""
    response = client.get("/")
    if response.status_code == 200 and b"lista-cekanja" in response.data:
        return LANDING
    assert response.status_code == 302
    return str(response.headers["Location"])


def test_home_sends_a_student_to_their_classes(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)

    assert home_of(anon_client) == LANDING
    log_in(anon_client, USERNAME)
    assert home_of(anon_client).endswith("/dashboard")


def test_home_sends_a_teacher_to_their_classes(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_teacher(db)
    log_in(anon_client, EMAIL)

    assert home_of(anon_client).endswith("/teacher/")


def test_login_lands_on_a_page_not_on_json(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    # Found in the first local test: login redirected to "/", which returned JSON.
    seed_student(db)

    response = log_in(anon_client, USERNAME)
    page = anon_client.get(response.headers["Location"], follow_redirects=True)

    assert page.status_code == 200
    assert page.content_type.startswith("text/html")


@pytest.mark.parametrize(
    "session_data",
    [
        {"user_id": 1},
        {"user_role": "student"},
        {"user_id": 1, "user_role": "admin"},
        {"user_id": 1, "user_role": ""},
        {"user_id": 1, "user_role": None},
    ],
)
def test_a_malformed_session_counts_as_logged_out(
    anon_client: FlaskClient, session_data: dict[str, object]
) -> None:
    with anon_client.session_transaction() as session:
        session.update(session_data)

    assert home_of(anon_client) == LANDING


# --- login_required ---


@pytest.fixture
def guarded_client(app: Flask) -> FlaskClient:
    @app.get("/teacher-only")
    @login_required("teacher")
    def teacher_only() -> str:
        return "secret"

    return app.test_client()


def test_anonymous_request_is_redirected_to_login(guarded_client: FlaskClient) -> None:
    response = guarded_client.get("/teacher-only")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")


def test_wrong_role_gets_404_not_a_redirect(
    guarded_client: FlaskClient, db: psycopg.Connection
) -> None:
    # 404, not 403: a student must not learn that the page exists (D29, D32).
    seed_student(db)
    log_in(guarded_client, USERNAME)

    response = guarded_client.get("/teacher-only")

    assert response.status_code == 404
    assert b"secret" not in response.data


def test_right_role_passes_through(
    guarded_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_teacher(db)
    log_in(guarded_client, EMAIL)

    response = guarded_client.get("/teacher-only")

    assert response.status_code == 200
    assert response.data == b"secret"


# --- logout ---


def test_logout_post_with_token_ends_the_session(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)
    log_in(anon_client, USERNAME)

    response = post_form(anon_client, "/logout")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")
    assert "user_id" not in read_session(anon_client)
    assert home_of(anon_client) == LANDING


def test_logout_post_without_token_gives_400_and_keeps_the_user_logged_in(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    # A hidden form on another site must not be able to log someone out.
    student_id = seed_student(db)
    log_in(anon_client, USERNAME)

    response = anon_client.post("/logout")

    assert response.status_code == 400
    assert read_session(anon_client)["user_id"] == student_id


def test_logout_get_is_not_allowed_and_keeps_the_user_logged_in(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    # A GET logout could be triggered by an <img src="/logout"> on any page.
    student_id = seed_student(db)
    log_in(anon_client, USERNAME)

    response = anon_client.get("/logout")

    assert response.status_code == 405
    assert read_session(anon_client)["user_id"] == student_id


def test_logout_when_not_logged_in_is_a_harmless_redirect(
    anon_client: FlaskClient,
) -> None:
    response = post_form(anon_client, "/logout")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")
    assert "user_id" not in read_session(anon_client)


def test_logout_button_is_shown_only_to_a_logged_in_user(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)
    logout_form = b'action="/logout"'

    assert logout_form not in anon_client.get("/login").data

    log_in(anon_client, USERNAME)
    page = anon_client.get("/login")

    assert logout_form in page.data
    token = read_session(anon_client)["csrf_token"]
    assert f'name="csrf_token" value="{token}"'.encode() in page.data


def test_logout_button_is_gone_after_logging_out(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)
    log_in(anon_client, USERNAME)

    post_form(anon_client, "/logout")

    assert b'action="/logout"' not in anon_client.get("/login").data
