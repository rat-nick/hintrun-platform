"""Helpers for tests that talk to the app through the Flask test client.

Unlike db_helpers, the seed functions here commit: the routes run on their own
database connection and cannot see rows that are still in the test's transaction.
The `db` fixture truncates them after the test.
"""

from collections.abc import Mapping

import psycopg
from flask.testing import FlaskClient
from werkzeug.test import TestResponse

from hintrun.passwords import hash_password

USERNAME = "2024-1a-01"
EMAIL = "teacher@example.com"
PASSWORD = "correct horse"
CLASS_CODE = "JOINCODE01"
CLASS_NAME = "Test Class"


def seed_student(
    db: psycopg.Connection,
    username: str = USERNAME,
    password: str = PASSWORD,
    must_change_password: bool = False,
) -> int:
    # Most tests are about other pages, so by default the student has already chosen
    # their own password; the forced change (D46) has its own tests.
    row = db.execute(
        "INSERT INTO students (username, name, password_hash, must_change_password) "
        "VALUES (%s, 'Student One', %s, %s) RETURNING id",
        (username, hash_password(password), must_change_password),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def seed_teacher(
    db: psycopg.Connection, email: str = EMAIL, password: str = PASSWORD
) -> int:
    row = db.execute(
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES (%s, 'Teacher One', %s) RETURNING id",
        (email, hash_password(password)),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def seed_class(
    db: psycopg.Connection,
    teacher_id: int,
    name: str = CLASS_NAME,
    code: str = CLASS_CODE,
) -> int:
    row = db.execute(
        "INSERT INTO classes (class_code, name, teacher_id) "
        "VALUES (%s, %s, %s) RETURNING id",
        (code, name, teacher_id),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def read_session(client: FlaskClient) -> dict[str, object]:
    with client.session_transaction() as session:
        return dict(session)


def csrf_token_for(client: FlaskClient) -> str:
    """Load a page so the server issues a token, then read it from the session."""
    client.get("/login")
    token = read_session(client)["csrf_token"]
    assert isinstance(token, str)
    return token


def post_form(
    client: FlaskClient,
    url: str,
    data: Mapping[str, object] | None = None,
    **kwargs: object,
) -> TestResponse:
    """POST a form the way a browser would: with the token the server issued."""
    form = dict(data or {})
    form["csrf_token"] = csrf_token_for(client)
    return client.post(url, data=form, **kwargs)


def log_in(
    client: FlaskClient, username: str, password: str = PASSWORD
) -> TestResponse:
    return post_form(client, "/login", {"username": username, "password": password})


def enroll_all_students(db: psycopg.Connection, assignment_id: int) -> None:
    """Enroll every seeded student in the class the assignment belongs to, and commit.

    Submitting needs an enrollment. Tests that are not about enrollment call this so
    their one logged-in student is allowed to submit.
    """
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) "
        "SELECT s.id, a.class_id FROM students AS s, assignments AS a WHERE a.id = %s",
        (assignment_id,),
    )
    db.commit()
