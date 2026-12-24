"""The theme setting (FR-99): Kao na uređaju (system), Svetla (light) or Tamna (dark).

A logged-in user's choice is stored on their account and follows them to any PC; a
visitor's lives in a cookie. The page applies it as `data-theme` on `<html>`; "system"
renders no attribute, so the stylesheet follows the device (prefers-color-scheme).

The account's value is read at the start of every request, never kept in the session:
Flask re-sends the whole session cookie with every response, so a poll that was in
flight when the user chose a theme would put the old one back. The cookie is never read
for a logged-in user, so logging in never replaces the account's choice.
"""

from typing import Literal

from flask import Flask, abort, g, redirect, request
from flask.typing import ResponseReturnValue
from werkzeug.wrappers import Response

from hintrun.db_accounts import get_account_theme, set_account_theme
from hintrun.i18n import COOKIE_MAX_AGE_S, local_path
from hintrun.request_context import current_user, get_conn

Theme = Literal["system", "light", "dark"]
THEMES: tuple[Theme, ...] = ("system", "light", "dark")
DEFAULT_THEME: Theme = "system"
THEME_COOKIE = "theme"


def _known(value: str | None) -> Theme:
    for theme in THEMES:
        if value == theme:
            return theme
    return DEFAULT_THEME


def current_theme() -> Theme:
    """The account's theme for a logged-in user, else the visitor's cookie."""
    if current_user() is not None:
        return _known(g.get("account_theme"))
    return _known(request.cookies.get(THEME_COOKIE))


def html_theme() -> str:
    """The `data-theme` value for `<html>`: empty when the page follows the device."""
    theme = current_theme()
    return "" if theme == DEFAULT_THEME else theme


def _load_account_theme() -> None:
    """Read the account's theme before the view runs.

    Here, not when the page renders: a view that caught a database error renders
    with its transaction aborted, and a query then would fail.
    """
    if request.endpoint == "static":
        return
    user = current_user()
    if user is not None:
        g.account_theme = get_account_theme(get_conn(), user.role, user.id)


def _wants_no_page() -> bool:
    """A script (htmx or fetch asking for JSON) saves in the background: no redirect."""
    if request.headers.get("HX-Request"):
        return True
    best = request.accept_mimetypes.best_match(["text/html", "application/json"])
    return best == "application/json"


def install(app: Flask) -> None:
    """The template helper, the per-request load and the route that saves a choice."""
    app.jinja_env.globals["html_theme"] = html_theme
    app.before_request(_load_account_theme)

    @app.post("/theme")
    def set_theme() -> ResponseReturnValue:
        """Save the chosen theme on the account (or in a cookie) and go back."""
        # The app-wide hook has already checked the CSRF token.
        value = request.form.get("theme", "")
        if value not in THEMES:
            abort(400)
        user = current_user()
        if user is not None:
            conn = get_conn()
            set_account_theme(conn, user.role, user.id, value)
            conn.commit()
        response: Response
        if _wants_no_page():
            response = Response(status=204)
        else:
            response = redirect(local_path(request.form.get("next", "/")))
        # Also for a logged-in user: after logout the login page keeps their look.
        response.set_cookie(
            THEME_COOKIE,
            value,
            max_age=COOKIE_MAX_AGE_S,
            samesite="Lax",
            httponly=True,
            secure=bool(app.config["SESSION_COOKIE_SECURE"]),
        )
        return response
