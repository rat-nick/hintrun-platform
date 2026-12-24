"""Moj nalog (FR-102): theme, language (teachers) and a link to the password page.

The forms post to routes that already exist: /theme (FR-99) and /language (FR-85).
Nothing here stores anything.
"""

from flask import Flask, render_template, request
from flask.typing import ResponseReturnValue

from hintrun.db_accounts import get_account_identity
from hintrun.i18n import requested_language
from hintrun.request_context import get_conn, login_required, require_user
from hintrun.theme import THEMES, current_theme


def install(app: Flask) -> None:
    @app.get("/account", endpoint="account")
    @login_required(None)
    def account() -> ResponseReturnValue:
        user = require_user()
        identity = get_account_identity(get_conn(), user.role, user.id)
        name, login = identity if identity else ("", "")
        return render_template(
            "account.html",
            is_teacher=user.role == "teacher",
            name=name,
            login=login,
            themes=THEMES,
            selected_theme=current_theme(),
            chosen_language=requested_language(),
            here=request.path,
        )
