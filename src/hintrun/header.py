"""What the app header shows about the logged-in person (FR-100): name and initials.

Students see their own name on their own screen (nobody should submit on a classmate's
session at a shared PC). It is read from the database at the start of the request and
never logged.
"""

from flask import Flask, g, request

from hintrun.db_accounts import get_account_name
from hintrun.request_context import current_user, get_conn


def initials(name: str) -> str:
    """First letter of the first and of the last word, upper case: "Ana Marković" is AM."""
    words = name.split()
    if not words:
        return ""
    if len(words) == 1:
        return words[0][:1].upper()
    return (words[0][:1] + words[-1][:1]).upper()


def header_person() -> tuple[str, str]:
    """(name, initials) of the logged-in user; empty strings for a visitor."""
    name = g.get("account_name") or ""
    return name, initials(name)


def _load_account_name() -> None:
    # Before the view runs: a view that caught a database error renders with its
    # transaction aborted, and a query then would fail.
    if request.endpoint == "static":
        return
    user = current_user()
    if user is not None:
        g.account_name = get_account_name(get_conn(), user.role, user.id)


def install(app: Flask) -> None:
    app.jinja_env.globals["header_person"] = header_person
    app.before_request(_load_account_name)
