import psycopg
import pytest
from argon2 import PasswordHasher

from hintrun import auth
from hintrun.auth import AuthenticatedUser, authenticate
from hintrun.passwords import DUMMY_HASH, hash_password, needs_rehash, verify_password

PASSWORD = "correct horse"

# Cheaper and weaker than the app's defaults, so needs_rehash() flags it as outdated.
WEAK_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


def add_student(
    conn: psycopg.Connection,
    username: str = "2024-1a-01",
    password_hash: str | None = None,
) -> int:
    row = conn.execute(
        "INSERT INTO students (username, name, password_hash) "
        "VALUES (%s, 'Student One', %s) RETURNING id",
        (username, password_hash or hash_password(PASSWORD)),
    ).fetchone()
    assert row is not None
    return int(row[0])


def add_teacher(
    conn: psycopg.Connection,
    email: str = "teacher@example.com",
    password_hash: str | None = None,
) -> int:
    row = conn.execute(
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES (%s, 'Teacher One', %s) RETURNING id",
        (email, password_hash or hash_password(PASSWORD)),
    ).fetchone()
    assert row is not None
    return int(row[0])


def stored_hash(conn: psycopg.Connection, table: str, user_id: int) -> str:
    # table is a constant from this file, never user input.
    query = {
        "students": "SELECT password_hash FROM students WHERE id = %s",
        "teachers": "SELECT password_hash FROM teachers WHERE id = %s",
    }[table]
    row = conn.execute(query, (user_id,)).fetchone()
    assert row is not None
    return str(row[0])


def last_login(conn: psycopg.Connection, student_id: int) -> object:
    row = conn.execute(
        "SELECT last_login FROM students WHERE id = %s", (student_id,)
    ).fetchone()
    assert row is not None
    return row[0]


# --- who gets in ---


def test_student_with_the_right_password_logs_in(conn: psycopg.Connection) -> None:
    student_id = add_student(conn)

    result = authenticate(conn, "2024-1a-01", PASSWORD)

    # A new account must choose its own password first (D46).
    assert result == AuthenticatedUser(
        id=student_id, role="student", must_change_password=True
    )


def test_teacher_logs_in_by_email_and_gets_the_teacher_role(
    conn: psycopg.Connection,
) -> None:
    teacher_id = add_teacher(conn)

    result = authenticate(conn, "teacher@example.com", PASSWORD)

    assert result == AuthenticatedUser(id=teacher_id, role="teacher")


def test_username_and_email_are_matched_case_insensitively(
    conn: psycopg.Connection,
) -> None:
    student_id = add_student(conn, username="Ana-1A-01")
    teacher_id = add_teacher(conn, email="Teacher@Example.com")

    assert authenticate(conn, "ANA-1a-01", PASSWORD) == AuthenticatedUser(
        id=student_id, role="student", must_change_password=True
    )
    assert authenticate(conn, "teacher@EXAMPLE.com", PASSWORD) == AuthenticatedUser(
        id=teacher_id, role="teacher"
    )


def test_the_password_is_case_sensitive(conn: psycopg.Connection) -> None:
    add_student(conn)

    assert authenticate(conn, "2024-1a-01", PASSWORD.upper()) is None


@pytest.mark.parametrize("identifier", ["2024-1a-01", "teacher@example.com"])
def test_wrong_password_is_rejected(conn: psycopg.Connection, identifier: str) -> None:
    add_student(conn)
    add_teacher(conn)

    assert authenticate(conn, identifier, "wrong password") is None


@pytest.mark.parametrize("identifier", ["nobody", "nobody@example.com"])
def test_unknown_user_is_rejected(conn: psycopg.Connection, identifier: str) -> None:
    assert authenticate(conn, identifier, PASSWORD) is None


def test_a_student_cannot_log_in_with_a_teacher_email_and_vice_versa(
    conn: psycopg.Connection,
) -> None:
    # The "@" rule picks the table. A student's username must never match a teacher row.
    add_student(conn, username="shared")
    add_teacher(conn, email="shared@example.com")

    student = authenticate(conn, "shared", PASSWORD)
    teacher = authenticate(conn, "shared@example.com", PASSWORD)

    assert student is not None and student.role == "student"
    assert teacher is not None and teacher.role == "teacher"


# --- timing: a missing user must cost the same as a wrong password ---


@pytest.mark.parametrize("identifier", ["nobody", "nobody@example.com"])
def test_unknown_user_still_verifies_against_the_dummy_hash(
    conn: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    identifier: str,
) -> None:
    calls: list[str] = []

    def spy(password_hash: str, password: str) -> bool:
        calls.append(password_hash)
        return verify_password(password_hash, password)

    monkeypatch.setattr(auth, "verify_password", spy)

    authenticate(conn, identifier, PASSWORD)

    assert calls == [DUMMY_HASH]


# --- last_login ---


def test_successful_student_login_sets_last_login(conn: psycopg.Connection) -> None:
    student_id = add_student(conn)
    assert last_login(conn, student_id) is None

    authenticate(conn, "2024-1a-01", PASSWORD)

    assert last_login(conn, student_id) is not None


def test_failed_student_login_leaves_last_login_unset(
    conn: psycopg.Connection,
) -> None:
    student_id = add_student(conn)

    authenticate(conn, "2024-1a-01", "wrong password")

    assert last_login(conn, student_id) is None


# --- rehash on login ---


def test_student_login_upgrades_an_outdated_hash(conn: psycopg.Connection) -> None:
    weak = WEAK_HASHER.hash(PASSWORD)
    assert needs_rehash(weak)  # guards the test itself
    student_id = add_student(conn, password_hash=weak)

    result = authenticate(conn, "2024-1a-01", PASSWORD)

    assert result is not None
    new_hash = stored_hash(conn, "students", student_id)
    assert new_hash != weak
    assert not needs_rehash(new_hash)
    # Catches the bug where the plaintext password is stored instead of its hash.
    assert new_hash != PASSWORD
    assert verify_password(new_hash, PASSWORD)


def test_teacher_login_upgrades_an_outdated_hash(conn: psycopg.Connection) -> None:
    weak = WEAK_HASHER.hash(PASSWORD)
    teacher_id = add_teacher(conn, password_hash=weak)

    result = authenticate(conn, "teacher@example.com", PASSWORD)

    assert result is not None
    new_hash = stored_hash(conn, "teachers", teacher_id)
    assert new_hash != weak
    assert not needs_rehash(new_hash)
    assert new_hash != PASSWORD
    assert verify_password(new_hash, PASSWORD)


def test_failed_login_does_not_touch_an_outdated_hash(
    conn: psycopg.Connection,
) -> None:
    weak = WEAK_HASHER.hash(PASSWORD)
    student_id = add_student(conn, password_hash=weak)

    authenticate(conn, "2024-1a-01", "wrong password")

    assert stored_hash(conn, "students", student_id) == weak


def test_current_hash_is_left_alone_on_login(conn: psycopg.Connection) -> None:
    current = hash_password(PASSWORD)
    student_id = add_student(conn, password_hash=current)

    authenticate(conn, "2024-1a-01", PASSWORD)

    assert stored_hash(conn, "students", student_id) == current
