"""Flask app: stores submissions and reports their status. It never runs student code.

Running code is the worker's job, inside a throwaway container (architecture rule).
Run it with `uv run flask --app hintrun.app run`; Flask finds `create_app` itself.
"""

import hashlib
import os
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from flask import Flask, redirect, request, url_for
from flask.typing import ResponseReturnValue
from werkzeug.wrappers import Response

from hintrun import account, header, i18n, not_found, passwords, theme
from hintrun.admin_routes import bp as admin_bp
from hintrun.auth_routes import bp as auth_bp
from hintrun.check_routes import bp as checks_bp
from hintrun.config import Settings, load_settings
from hintrun.description_view import render_description
from hintrun.draft_routes import bp as draft_bp
from hintrun.hint_view import hint_html
from hintrun.languages import language
from hintrun.measures import mb_text
from hintrun.page_state import poll_every, refresh_seconds
from hintrun.proposal_routes import bp as proposals_bp
from hintrun.request_context import (
    SETTINGS_KEY,
    check_csrf,
    close_conn,
    csrf_token,
    current_user,
    staff_or_none,
)
from hintrun.roster import bp as roster_bp
from hintrun.structured_logging import configure_logging
from hintrun.student_courses import ago_parts
from hintrun.student_routes import bp as student_bp
from hintrun.student_routes import (
    max_draft_body_bytes,
    max_submit_body_bytes,
    when_text,
)
from hintrun.teacher_routes import bp as teacher_bp
from hintrun.teacher_routes import sr_plural
from hintrun.waitlist_routes import bp as waitlist_bp
from hintrun.waitlist_routes import render_landing

MIN_KEY_LENGTH = 32


def _configure_session(app: Flask, settings: Settings) -> None:
    key = os.environ.get("FLASK_SECRET_KEY")
    if not key:
        raise RuntimeError(
            "FLASK_SECRET_KEY must be set in the environment for session cookies"
        )

    if len(key) < MIN_KEY_LENGTH:
        raise RuntimeError(
            f"FLASK_SECRET_KEY must be at least {MIN_KEY_LENGTH} characters long"
        )
    app.config["SECRET_KEY"] = key
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    raw_secure = os.environ.get("SESSION_COOKIE_SECURE")
    secure = "true" if raw_secure is None else raw_secure.strip().lower()
    if secure not in ("true", "false"):
        raise RuntimeError("SESSION_COOKIE_SECURE must be 'true' or 'false' when set")
    app.config["SESSION_COOKIE_SECURE"] = secure == "true"
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(
        hours=settings.auth.session_lifetime_h
    )


def _add_static_version(app: Flask) -> None:
    """Put ?v=<content hash> on every static URL.

    nginx serves /static/ as immutable for a year (ticket 021), so a changed file needs
    a new URL. The hash is computed once per process and file, not per request.
    """
    static_root = Path(app.static_folder or "").resolve()
    versions: dict[str, str | None] = {}

    def version_of(filename: str) -> str | None:
        if filename not in versions:
            path = (static_root / filename).resolve()
            if path.is_file() and path.is_relative_to(static_root):
                versions[filename] = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
            else:
                versions[filename] = None
        return versions[filename]

    @app.url_defaults
    def add_version(endpoint: str, values: dict[str, Any]) -> None:
        if endpoint != "static" or "v" in values:
            return
        version = version_of(str(values.get("filename", "")))
        if version:
            values["v"] = version


def create_app(settings: Settings | None = None) -> Flask:
    """App factory. Tests pass their own settings and get a fresh app each time."""
    app = Flask(__name__)
    app.extensions[SETTINGS_KEY] = settings or load_settings()
    app.config["MAX_CONTENT_LENGTH"] = (
        app.extensions[SETTINGS_KEY].roster.max_file_size_kb * 1024
    )
    _configure_session(app, app.extensions[SETTINGS_KEY])
    configure_logging(app.extensions[SETTINGS_KEY].logging)

    app.teardown_appcontext(close_conn)
    _add_static_version(app)

    # Timestamps are stored as timestamptz and come back in the session's zone (UTC).
    # Pages show them at the school's clock, the same zone the cost cap counts in.
    school_zone = ZoneInfo(app.extensions[SETTINGS_KEY].llm.budget_timezone)
    app.jinja_env.filters["school_time"] = lambda value: value.astimezone(school_zone)
    app.jinja_env.filters["when_text"] = lambda value: when_text(value, school_zone)
    app.jinja_env.globals["sr_plural"] = sr_plural
    app.jinja_env.globals["ago_parts"] = ago_parts
    app.jinja_env.filters["mb_text"] = mb_text
    app.jinja_env.filters["description_html"] = render_description
    app.jinja_env.filters["hint_html"] = hint_html
    # How pages name a stored language: its profile's label, else the name itself.
    app.jinja_env.globals["language_label"] = lambda name: (
        language(app.extensions[SETTINGS_KEY], name).label
    )

    @app.before_request
    def check_csrf_for_forms() -> None:
        """Check the CSRF token of every request that can change something."""
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        if request.endpoint == "student.submit_code":
            # Tighter than the app-wide limit: a code file is small. Set before the
            # form is read, which is when Flask enforces it (413).
            request.max_content_length = max_submit_body_bytes(
                app.extensions[SETTINGS_KEY].submissions.max_code_chars
            )
        if request.endpoint == "student.save_draft":
            request.max_content_length = max_draft_body_bytes(
                app.extensions[SETTINGS_KEY].submissions.max_code_chars
            )

        check_csrf()

    @app.after_request
    def no_store_html(response: Response) -> Response:
        """NFR-20: Back refetches a page, so no cache may hand back an old copy."""
        if response.mimetype == "text/html":
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # The password limits live in passwords.py only; templates read them from here.
    app.jinja_env.globals["poll_every"] = poll_every(app.extensions[SETTINGS_KEY])
    app.jinja_env.globals["poll_refresh_s"] = refresh_seconds(
        app.extensions[SETTINGS_KEY]
    )
    app.jinja_env.globals["password_min"] = passwords.MIN_LENGTH
    app.jinja_env.globals["password_max"] = passwords.MAX_LENGTH

    @app.context_processor
    def inject_template_helpers() -> dict[str, Callable[..., Any]]:
        # Callables, not values: they are only evaluated by pages that need them.
        return {
            "csrf_token": csrf_token,
            "current_user": current_user,
            "current_staff": staff_or_none,
        }

    i18n.install(app)
    theme.install(app)
    header.install(app)
    not_found.install(app)
    account.install(app)

    app.register_blueprint(roster_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(student_bp)
    app.register_blueprint(teacher_bp)
    app.register_blueprint(draft_bp)
    app.register_blueprint(checks_bp)
    app.register_blueprint(proposals_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(waitlist_bp)

    @app.get("/")
    def index() -> ResponseReturnValue:
        """Send each user to their home page; a visitor gets the landing page (FR-94)."""
        user = current_user()
        if user is None:
            return render_landing()
        if user.role == "student":
            return redirect(url_for("student.dashboard"))
        return redirect(url_for("teacher.home"))

    return app
