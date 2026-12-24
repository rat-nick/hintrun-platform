"""FR-101: one styled 404 page for every role.

A missing URL and a page the user may not open (another teacher's class, a student's
foreign result) answer the same page, so it cannot be used to find out what exists
(D40). The texts live in the template, where the English catalog check finds them.
"""

from flask import Flask, render_template, url_for
from flask.typing import ResponseReturnValue
from werkzeug.exceptions import NotFound

from hintrun.request_context import current_user


def install(app: Flask) -> None:
    """Answer every 404 with the page for the user's role."""

    @app.errorhandler(NotFound)
    def not_found(_error: NotFound) -> ResponseReturnValue:
        user = current_user()
        if user is None:
            page_role, home = "anon", url_for("auth.login")
        elif user.role == "student":
            page_role, home = "student", url_for("student.dashboard")
        else:
            page_role, home = "teacher", url_for("teacher.home")
        return render_template(
            "not_found.html", page_role=page_role, home_url=home
        ), 404
