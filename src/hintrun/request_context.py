"""Per-request helpers shared by the app and its blueprints.

They live here, not in app.py, because app.py registers the blueprints: a blueprint
that imported them from app.py would be a circular import.
"""

import functools
import hmac
import secrets
from collections.abc import Callable
from typing import Any, cast

import psycopg
from flask import abort, current_app, g, redirect, request, session, url_for
from flask.typing import ResponseReturnValue

from hintrun.auth import AuthenticatedUser, Role
from hintrun.config import Settings
from hintrun.db import connect
from hintrun.teacher_db import StaffMember, get_staff_member

SETTINGS_KEY = "hintrun_settings"
# In the signed session, so it cannot be cleared by the student. Set at login, cleared
# only by changing the password. A reset while the student is logged in takes effect
# at their next login.
MUST_CHANGE_PASSWORD_KEY = "must_change_password"  # noqa: S105 - a session key, not a password
CHANGE_PASSWORD_ENDPOINT = "student.change_password"  # noqa: S105 - a route name


def get_settings() -> Settings:
    """The settings the app was created with, so tests can pass their own."""
    return cast(Settings, current_app.extensions[SETTINGS_KEY])


def get_conn() -> psycopg.Connection:
    """One database connection per request, opened on first use.

    psycopg connections are not safe to share between threads, and Flask serves
    requests on several, so the connection lives on `g` (one per app context).
    The connection is in transaction mode: a route that writes must call
    `conn.commit()` itself, or the write is rolled back when the connection closes.
    """
    if "conn" not in g:
        g.conn = connect()
    return cast(psycopg.Connection, g.conn)


def close_conn(exception: BaseException | None = None) -> None:
    """Runs when the request ends, also after an error. close() rolls back what was
    not committed, so a failed request cannot leave a half-written change behind."""
    conn = g.pop("conn", None)
    if conn is not None:
        conn.close()


def log_in(user: AuthenticatedUser) -> None:
    """Log in a user by storing their ID and role in the session."""
    session.clear()  # Prevent session fixation attacks
    session["user_id"] = user.id
    session["user_role"] = user.role
    if user.must_change_password:
        session[MUST_CHANGE_PASSWORD_KEY] = True
    session.permanent = True  # Session cookie lasts until browser closes, or 31 days if "remember me" is checked


def password_changed() -> None:
    """The student chose their own password: lift the forced change (D46)."""
    session.pop(MUST_CHANGE_PASSWORD_KEY, None)


def log_out() -> None:
    """Log out a user by clearing their session."""
    session.clear()


def current_user() -> AuthenticatedUser | None:
    """Return the currently logged-in user, or None if not logged in."""
    user_id = session.get("user_id")
    user_role = session.get("user_role")
    if user_id is None or user_role is None or user_role not in ("teacher", "student"):
        return None

    return AuthenticatedUser(id=user_id, role=user_role)


def require_user() -> AuthenticatedUser:
    """Return the currently logged-in user, or raise a 401 if not logged in or not the right role."""
    user = current_user()
    if user is None:
        abort(401)
    return user


def role_guard(role: Role | None) -> ResponseReturnValue | None:
    """Return a redirect to login if the user is not logged in, or a 404 if they are not the right role. Return None if the user is logged in and has the right role."""
    user = current_user()
    if user is None:
        return redirect(url_for("auth.login"))
    if role is not None and user.role != role:
        abort(404)
    # D46: until the student picks their own password, every logged-in page leads to
    # the change form. Logout is not behind this guard, so they can still leave.
    if (
        session.get(MUST_CHANGE_PASSWORD_KEY)
        and request.endpoint != CHANGE_PASSWORD_ENDPOINT
    ):
        return redirect(url_for(CHANGE_PASSWORD_ENDPOINT))
    return None


def login_required(role: Role | None) -> Callable[..., Any]:
    """Decorator for routes that require a logged-in user with the given role."""

    def decorator(view: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(view)
        def wrapped_view(*args: Any, **kwargs: Any) -> Any:
            blocked = role_guard(role)
            if blocked is not None:
                return blocked
            return view(*args, **kwargs)

        return wrapped_view

    return decorator


def staff_guard(admin_only: bool = False) -> ResponseReturnValue | None:
    """Guard for teacher and admin pages, meant for a blueprint's before_request.

    Loads the teacher row and keeps it on `g` for current_staff(). The admin flag is
    read from the database on every request, never from the session, so it cannot be
    forged and removing it takes effect at once. A non-admin gets 404 on admin pages,
    like any other page they may not see. A session whose teacher was deleted is
    logged out.
    """
    blocked = role_guard("teacher")
    if blocked is not None:
        return blocked
    member = get_staff_member(get_conn(), require_user().id)
    if member is None:
        log_out()
        return redirect(url_for("auth.login"))
    if admin_only and not member.is_admin:
        abort(404)
    g.staff = member
    return None


def current_staff() -> StaffMember:
    """The teacher loaded by staff_guard. Only valid on guarded pages."""
    return cast(StaffMember, g.staff)


def staff_or_none() -> StaffMember | None:
    """For templates: the teacher on guarded pages, None everywhere else."""
    return cast(StaffMember | None, g.get("staff"))


def csrf_token() -> str:
    """Return the CSRF token for the current session, creating one if necessary."""
    token = session.get("csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return str(token)


def check_csrf() -> None:
    expected = session.get("csrf_token", "").encode()
    submitted = request.form.get(
        "csrf_token", ""
    ).encode()  # because the attacker might send a bytestring, and hmac.compare_digest() requires both arguments to be the same type

    if expected == b"":
        abort(400)

    if not hmac.compare_digest(expected, submitted):
        abort(400)


# FR-40: the form field that says "yes, really". Only the server's confirmation page
# puts it into a form; the first button never carries it.
CONFIRM_FIELD = "confirm"


def is_confirmed() -> bool:
    """Whether a destructive action's POST carries the explicit confirmation. Without
    it the route shows the confirmation page instead of acting (FR-40)."""
    return request.form.get(CONFIRM_FIELD) == "1"
