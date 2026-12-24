import argparse

import psycopg
import pytest
from web_helpers import EMAIL, PASSWORD, seed_teacher

from hintrun.auth import authenticate
from hintrun.cli import (
    ADMIN_EMAIL_VAR,
    ADMIN_NAME_VAR,
    ADMIN_PASSWORD_VAR,
    ensure_admin,
    run_ensure_admin,
)

ADMIN_EMAIL = "admin@school.example"
ADMIN_PASSWORD = "admin pass 123"


def admins(conn: psycopg.Connection) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT email, name FROM teachers WHERE is_admin ORDER BY id"
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


# --- ensure_admin ---


def test_creates_an_admin_who_can_log_in(conn: psycopg.Connection) -> None:
    result = ensure_admin(conn, ADMIN_EMAIL, "Ana", ADMIN_PASSWORD)

    assert result == "created"
    assert admins(conn) == [(ADMIN_EMAIL, "Ana")]
    assert authenticate(conn, ADMIN_EMAIL, ADMIN_PASSWORD) is not None


def test_does_nothing_when_an_admin_exists(conn: psycopg.Connection) -> None:
    # The variables bootstrap the first admin only; they never overwrite an account.
    ensure_admin(conn, ADMIN_EMAIL, "Ana", ADMIN_PASSWORD)

    result = ensure_admin(conn, "someone@else.example", "Bo", "another pass 1")

    assert result == "exists"
    assert admins(conn) == [(ADMIN_EMAIL, "Ana")]


def test_changing_the_password_variable_later_changes_nothing(
    conn: psycopg.Connection,
) -> None:
    ensure_admin(conn, ADMIN_EMAIL, "Ana", ADMIN_PASSWORD)

    ensure_admin(conn, ADMIN_EMAIL, "Ana", "a different pass")

    assert authenticate(conn, ADMIN_EMAIL, ADMIN_PASSWORD) is not None
    assert authenticate(conn, ADMIN_EMAIL, "a different pass") is None


def test_promotes_an_existing_teacher_and_keeps_their_password(
    conn: psycopg.Connection,
) -> None:
    conn.execute(
        "INSERT INTO teachers (email, name, password_hash) VALUES (%s, 'T', 'x')",
        (ADMIN_EMAIL,),
    )

    result = ensure_admin(conn, ADMIN_EMAIL.upper(), "Ana", ADMIN_PASSWORD)

    assert result == "promoted"
    assert admins(conn) == [(ADMIN_EMAIL, "T")]
    row = conn.execute("SELECT password_hash FROM teachers").fetchone()
    assert row == ("x",)


@pytest.mark.parametrize(
    ("email", "password", "message"),
    [
        ("no-at-sign", ADMIN_PASSWORD, "must contain @"),
        (ADMIN_EMAIL, "short", "at least 8"),
        (ADMIN_EMAIL, "", "at least 8"),
    ],
)
def test_invalid_values_create_nothing(
    conn: psycopg.Connection, email: str, password: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        ensure_admin(conn, email, "Ana", password)
    assert admins(conn) == []


# --- the CLI command ---


@pytest.fixture
def cli_env(
    db_url: str, monkeypatch: pytest.MonkeyPatch, db: psycopg.Connection
) -> None:
    monkeypatch.setenv("DATABASE_URL", db_url)
    for var in (ADMIN_EMAIL_VAR, ADMIN_NAME_VAR, ADMIN_PASSWORD_VAR):
        monkeypatch.delenv(var, raising=False)


def test_cli_creates_and_commits_the_admin(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(ADMIN_EMAIL_VAR, ADMIN_EMAIL)
    monkeypatch.setenv(ADMIN_PASSWORD_VAR, ADMIN_PASSWORD)

    run_ensure_admin(argparse.Namespace())

    assert admins(db) == [(ADMIN_EMAIL, "Administrator")]  # default name
    output = capsys.readouterr()
    assert "Admin created" in output.out
    assert ADMIN_PASSWORD not in output.out + output.err


def test_cli_is_safe_to_run_on_every_start(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(ADMIN_EMAIL_VAR, ADMIN_EMAIL)
    monkeypatch.setenv(ADMIN_PASSWORD_VAR, ADMIN_PASSWORD)

    run_ensure_admin(argparse.Namespace())
    run_ensure_admin(argparse.Namespace())

    assert len(admins(db)) == 1
    assert "already exists" in capsys.readouterr().out


def test_cli_without_the_email_does_nothing_and_succeeds(
    cli_env: None, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    # A deploy that does not use the bootstrap must not fail on it.
    run_ensure_admin(argparse.Namespace())

    assert admins(db) == []
    assert "not set" in capsys.readouterr().out


def test_cli_with_a_bad_password_exits_1_and_creates_nothing(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(ADMIN_EMAIL_VAR, ADMIN_EMAIL)
    monkeypatch.setenv(ADMIN_PASSWORD_VAR, "short")

    with pytest.raises(SystemExit) as exit_info:
        run_ensure_admin(argparse.Namespace())

    assert exit_info.value.code == 1
    assert admins(db) == []
    assert "No admin was created" in capsys.readouterr().err


def test_cli_promotes_the_seeded_teacher(
    cli_env: None, monkeypatch: pytest.MonkeyPatch, db: psycopg.Connection
) -> None:
    seed_teacher(db)
    monkeypatch.setenv(ADMIN_EMAIL_VAR, EMAIL)
    monkeypatch.setenv(ADMIN_PASSWORD_VAR, "ignored for an existing teacher")

    run_ensure_admin(argparse.Namespace())

    assert admins(db) == [(EMAIL, "Teacher One")]
    assert authenticate(db, EMAIL, PASSWORD) is not None
