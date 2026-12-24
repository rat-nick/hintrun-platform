from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient

from hintrun.app import MIN_KEY_LENGTH, create_app
from hintrun.config import load_settings
from hintrun.request_context import get_conn

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"


def test_upload_size_limit_comes_from_the_settings() -> None:
    settings = load_settings(REPO_CONFIG)

    app = create_app(settings)

    assert app.config["MAX_CONTENT_LENGTH"] == settings.roster.max_file_size_kb * 1024


def test_body_over_the_size_limit_is_rejected_before_the_view_runs() -> None:
    settings = load_settings(REPO_CONFIG)
    app = create_app(settings)
    too_big = b"x" * (settings.roster.max_file_size_kb * 1024 + 1)

    client = app.test_client()
    with client.session_transaction() as session:
        session["user_id"] = 1
        session["user_role"] = "student"

    response = client.post(
        "/teacher/classes", data=too_big, content_type="application/octet-stream"
    )

    assert response.status_code == 413


def test_connection_is_shared_within_one_request(app: Flask) -> None:
    with app.test_request_context():
        assert get_conn() is get_conn()


def test_connection_is_closed_when_the_request_ends(app: Flask) -> None:
    with app.test_request_context():
        conn = get_conn()
        assert not conn.closed

    assert conn.closed


def test_each_request_gets_its_own_connection(app: Flask) -> None:
    with app.test_request_context():
        first = get_conn()
    with app.test_request_context():
        second = get_conn()

    assert first is not second


def test_uncommitted_write_is_rolled_back_when_the_request_ends(
    app: Flask, db_url: str
) -> None:
    # A route that forgets conn.commit() loses its write. This pins that behavior.
    with app.test_request_context():
        get_conn().execute(
            "INSERT INTO teachers (email, name, password_hash) "
            "VALUES ('lost@example.com', 'Lost', 'x')"
        )

    with psycopg.connect(db_url) as other:
        row = other.execute(
            "SELECT count(*) FROM teachers WHERE email = 'lost@example.com'"
        ).fetchone()
    assert row == (0,)


# --- Routes -----------------------------------------------------------------------
#
# The routes commit, so the rows outlive the test and the shared `conn` fixture cannot
# roll them back. `db` seeds data through its own connection and truncates afterwards.

# --- Session configuration ----------------------------------------------------------


def test_create_app_refuses_to_start_without_a_secret_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("FLASK_SECRET_KEY")

    with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY must be set"):
        create_app(load_settings(REPO_CONFIG))


def test_create_app_refuses_an_empty_secret_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLASK_SECRET_KEY", "")

    with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY must be set"):
        create_app(load_settings(REPO_CONFIG))


def test_create_app_refuses_a_short_secret_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLASK_SECRET_KEY", "x" * (MIN_KEY_LENGTH - 1))

    with pytest.raises(RuntimeError, match="at least 32 characters"):
        create_app(load_settings(REPO_CONFIG))


def test_create_app_accepts_a_key_of_exactly_the_minimum_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "k" * MIN_KEY_LENGTH
    monkeypatch.setenv("FLASK_SECRET_KEY", key)

    app = create_app(load_settings(REPO_CONFIG))

    assert app.config["SECRET_KEY"] == key


def test_session_cookie_is_secure_when_the_variable_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A forgotten variable in production must fail closed, not send cookies over http.
    monkeypatch.delenv("SESSION_COOKIE_SECURE")

    app = create_app(load_settings(REPO_CONFIG))

    assert app.config["SESSION_COOKIE_SECURE"] is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("true", True),
        ("TRUE", True),
        (" true ", True),
        ("false", False),
        ("False", False),
    ],
)
def test_session_cookie_secure_flag_follows_the_variable(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool
) -> None:
    monkeypatch.setenv("SESSION_COOKIE_SECURE", raw)

    app = create_app(load_settings(REPO_CONFIG))

    assert app.config["SESSION_COOKIE_SECURE"] is expected


@pytest.mark.parametrize("raw", ["", "0", "no", "yes", "1"])
def test_session_cookie_secure_rejects_anything_but_true_or_false(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    # "0" or "no" must not silently become secure=True, nor "yes" secure=False.
    monkeypatch.setenv("SESSION_COOKIE_SECURE", raw)

    with pytest.raises(RuntimeError, match="'true' or 'false'"):
        create_app(load_settings(REPO_CONFIG))


def test_session_cookie_flags_and_lifetime_come_from_settings() -> None:
    settings = load_settings(REPO_CONFIG)

    app = create_app(settings)

    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert app.config["PERMANENT_SESSION_LIFETIME"] == timedelta(
        hours=settings.auth.session_lifetime_h
    )


def test_html_is_never_cached_so_back_shows_current_data(
    anon_client: FlaskClient,
) -> None:
    html = anon_client.get("/login")
    static = anon_client.get("/static/boost.js")

    assert html.mimetype == "text/html"
    assert html.headers["Cache-Control"] == "no-store"
    assert "no-store" not in static.headers.get("Cache-Control", "")
