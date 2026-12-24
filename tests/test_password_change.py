"""A student replaces a password someone else chose (D46): forced after the first login
and after every reset, open at any other time."""

import psycopg
import pytest
from flask.testing import FlaskClient
from web_helpers import PASSWORD, USERNAME, log_in, post_form, seed_student

from hintrun.auth import authenticate
from hintrun.db_accounts import set_student_password
from hintrun.passwords import hash_password

NEW_PASSWORD = "my own secret"


def must_change(db: psycopg.Connection, student_id: int) -> bool:
    row = db.execute(
        "SELECT must_change_password FROM students WHERE id = %s", (student_id,)
    ).fetchone()
    assert row is not None
    return bool(row[0])


def change(
    client: FlaskClient,
    current: str = PASSWORD,
    new: str = NEW_PASSWORD,
    confirmation: str | None = None,
) -> int:
    response = post_form(
        client,
        "/password",
        {
            "current_password": current,
            "password": new,
            "confirmation": new if confirmation is None else confirmation,
        },
    )
    return response.status_code


@pytest.fixture
def forced_student(db: psycopg.Connection) -> int:
    return seed_student(db, must_change_password=True)


@pytest.fixture
def forced_client(anon_client: FlaskClient, forced_student: int) -> FlaskClient:
    response = log_in(anon_client, USERNAME)
    assert response.status_code == 302
    return anon_client


# --- the forced change ---


@pytest.mark.parametrize("page", ["/", "/dashboard", "/assignment/1", "/results/1"])
def test_a_flagged_student_is_sent_to_the_password_page_from_everywhere(
    forced_client: FlaskClient, page: str
) -> None:
    response = forced_client.get(page, follow_redirects=True)

    assert response.request.path == "/password"
    assert b"Izaberi svoju lozinku" in response.data


def test_a_flagged_student_can_still_log_out(forced_client: FlaskClient) -> None:
    response = post_form(forced_client, "/logout")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")


def test_changing_the_password_lifts_the_redirect_and_the_flag(
    forced_client: FlaskClient, forced_student: int, db: psycopg.Connection
) -> None:
    assert change(forced_client) == 303

    assert forced_client.get("/dashboard").status_code == 200
    assert must_change(db, forced_student) is False
    assert authenticate(db, USERNAME, NEW_PASSWORD) is not None
    assert authenticate(db, USERNAME, PASSWORD) is None


def test_a_student_who_already_chose_a_password_is_not_redirected(
    logged_in_student: FlaskClient,
) -> None:
    assert logged_in_student.get("/dashboard").status_code == 200


def test_the_flag_comes_back_at_the_next_login_until_it_is_changed(
    forced_client: FlaskClient,
) -> None:
    post_form(forced_client, "/logout")
    log_in(forced_client, USERNAME)

    assert forced_client.get("/dashboard").headers["Location"].endswith("/password")


# --- what is refused, and that a refusal changes nothing ---


@pytest.mark.parametrize(
    ("current", "new", "confirmation", "message"),
    [
        ("wrong password", NEW_PASSWORD, None, "Trenutna lozinka nije tačna"),
        (PASSWORD, PASSWORD, None, "mora da bude drugačija"),
        (PASSWORD, "short", None, "najmanje 8 znakova"),
        (PASSWORD, "has, a comma", None, "bez zareza"),
        (PASSWORD, NEW_PASSWORD, "something else", "ne poklapaju"),
    ],
)
def test_a_refused_change_keeps_the_old_password_and_the_flag(
    forced_client: FlaskClient,
    forced_student: int,
    db: psycopg.Connection,
    current: str,
    new: str,
    confirmation: str | None,
    message: str,
) -> None:
    response = post_form(
        forced_client,
        "/password",
        {
            "current_password": current,
            "password": new,
            "confirmation": new if confirmation is None else confirmation,
        },
    )

    assert response.status_code == 400
    assert message in response.data.decode()
    assert must_change(db, forced_student) is True
    assert authenticate(db, USERNAME, PASSWORD) is not None


def test_a_change_without_a_csrf_token_is_refused(
    forced_client: FlaskClient, forced_student: int, db: psycopg.Connection
) -> None:
    response = forced_client.post(
        "/password",
        data={
            "current_password": PASSWORD,
            "password": NEW_PASSWORD,
            "confirmation": NEW_PASSWORD,
        },
    )

    assert response.status_code == 400
    assert must_change(db, forced_student) is True


def test_the_page_never_echoes_a_password(forced_client: FlaskClient) -> None:
    response = post_form(
        forced_client,
        "/password",
        {"current_password": "typed-current", "password": "x", "confirmation": "x"},
    )

    assert b"typed-current" not in response.data


def test_teachers_do_not_have_the_page(logged_in_teacher: FlaskClient) -> None:
    assert logged_in_teacher.get("/password").status_code == 404


# --- who sets the flag ---


def test_a_new_student_row_must_change_by_default(db: psycopg.Connection) -> None:
    row = db.execute(
        "INSERT INTO students (username, name, password_hash) "
        "VALUES ('2024-1a-50', 'New', 'x') RETURNING must_change_password"
    ).fetchone()

    assert row == (True,)


def test_a_reset_by_someone_else_sets_the_flag_again(
    db: psycopg.Connection, student_id: int
) -> None:
    # Teacher, admin and CLI resets all go through this one function.
    set_student_password(db, student_id, hash_password("teacher chose this"))
    db.commit()

    assert must_change(db, student_id) is True
