from dataclasses import dataclass
from typing import Literal

import psycopg

from hintrun.db_accounts import (
    Student,
    Teacher,
    get_student_by_username,
    get_teacher_by_email,
    rehash_student_password,
    set_teacher_password,
    update_student_last_login,
)
from hintrun.passwords import DUMMY_HASH, hash_password, needs_rehash, verify_password

Role = Literal["teacher", "student"]


@dataclass(frozen=True)
class AuthenticatedUser:
    id: int
    role: Role
    # Only ever True for a student whose password someone else set (D46).
    must_change_password: bool = False


def authenticate(
    conn: psycopg.Connection, identifier: str, password: str
) -> AuthenticatedUser | None:
    """Authenticate a user by username or email and password.

    Returns an AuthenticatedUser if successful, None if not.
    """
    is_teacher = "@" in identifier
    user: Student | Teacher | None = None
    if is_teacher:
        user = get_teacher_by_email(conn, identifier)
    else:
        user = get_student_by_username(conn, identifier)

    if user is None:
        verify_password(DUMMY_HASH, password)  # Prevent timing attacks
        return None

    if not verify_password(user.password_hash, password):
        return None

    if not is_teacher:
        # Update last_login for students
        update_student_last_login(conn, user.id)

    if needs_rehash(user.password_hash):
        rehashed_password = hash_password(password)
        if is_teacher:
            set_teacher_password(conn, user.id, rehashed_password)
        else:
            rehash_student_password(conn, user.id, rehashed_password)

    if isinstance(user, Student):
        return AuthenticatedUser(
            id=user.id, role="student", must_change_password=user.must_change_password
        )
    return AuthenticatedUser(id=user.id, role="teacher")
