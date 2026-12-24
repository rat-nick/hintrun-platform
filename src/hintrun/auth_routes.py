from flask import Blueprint, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from hintrun.auth import authenticate
from hintrun.request_context import get_conn, log_in, log_out

bp = Blueprint("auth", __name__, url_prefix="")


@bp.route("/login", methods=["GET", "POST"])
def login() -> ResponseReturnValue:
    """Handle user login."""
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")

        if not username or not password:
            return render_template(
                "login.html", error="missing_fields", username=username
            ), 400

        user = authenticate(get_conn(), username, password)
        get_conn().commit()  # get_conn() does not automatically commit, and we have conditional writes
        if user:
            log_in(user)
            return redirect(url_for("index"))
        else:
            return render_template(
                "login.html", error="invalid_credentials", username=username
            ), 401
    return render_template("login.html")


@bp.post("/logout")
def logout() -> ResponseReturnValue:
    """Handle user logout."""
    log_out()
    return redirect(url_for("auth.login"))
