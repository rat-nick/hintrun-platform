"""Admin dashboard: costs, hint and queue health, teacher accounts, and resetting any
student's password (requirements section 3, Admin role; D40). Also the waitlist from the
landing page: list, CSV export, deletion on request (FR-95).

Only a teacher with teachers.is_admin gets in; everyone else gets 404. Making someone
admin is deliberately not possible here: it is a manual SQL step, so the web UI can
never create a second admin.
"""

import datetime
import logging
import statistics
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from flask import (
    Blueprint,
    Response,
    abort,
    redirect,
    render_template,
    request,
    url_for,
)
from flask.typing import ResponseReturnValue

from hintrun.admin_db import (
    DailyActivity,
    LanguageOutcomes,
    get_all_time_totals,
    get_check_tile,
    get_daily_activity,
    get_error_groups,
    get_error_times,
    get_hint_outcomes,
    get_hint_service,
    get_hint_tile,
    get_language_counts,
    get_language_outcomes,
    get_queue_health,
    get_rating_counts,
    get_recent_activity,
    get_teacher_account,
    get_teacher_contributions,
    get_today_counts,
    list_teachers,
)
from hintrun.admin_health import (
    PROBLEM,
    Banner,
    check_status,
    check_tile,
    cost_tile,
    error_rows,
    error_run,
    hint_status,
    hint_tile,
    problem_banner,
    thresholds_line,
)
from hintrun.config import Settings, school_today
from hintrun.db_accounts import (
    get_student_by_username,
    insert_teacher,
    set_student_password,
    set_teacher_password,
)
from hintrun.db_hints import get_current_monthly_spending
from hintrun.languages import configured_names, has_choice, language
from hintrun.passwords import hash_password
from hintrun.request_context import (
    current_staff,
    get_conn,
    get_settings,
    is_confirmed,
    staff_guard,
)
from hintrun.structured_logging import log_event
from hintrun.teacher_routes import password_form_problem
from hintrun.waitlist import (
    count_entries,
    delete_entry,
    entries_csv,
    get_entry,
    list_entries,
)

bp = Blueprint("admin", __name__, url_prefix="/admin")
logger = logging.getLogger(__name__)

SPEND_HISTORY_DAYS = 30  # FR-68: also the long window of "who uses the system"
RECENT_DAYS = 7
CONTRIBUTION_DAYS = 30  # FR-65: "last 30 days"
MAX_TEACHER_FIELD_LENGTH = 255  # teachers.email and teachers.name are varchar(255)

# Shown once after a redirect, as ?done=<code>. Anything else is ignored.
DONE_CODES = ("teacher_created", "student_password")


def unusual_days(daily: list[DailyActivity]) -> set[datetime.date]:
    """Days whose cost is more than twice the median cost of the days with hints.

    A day with submissions but no hint neither moves the median nor is flagged. A day
    of zero cost can only be flagged if the median is 0 too, and then it has no cost
    to flag.
    """
    with_hints = [d for d in daily if d.hints >= 1]
    if not with_hints:
        return set()
    median = statistics.median(d.cost for d in with_hints)
    return {d.day for d in with_hints if d.cost > 2 * median}


def share_pct(part: int, whole: int) -> int | None:
    """Percent rounded down, so 100% means all of them. None with nothing to measure."""
    return part * 100 // whole if whole else None


@dataclass(frozen=True)
class LanguageRow:
    label: str
    outcomes: LanguageOutcomes
    compile_error_pct: int | None
    timeout_pct: int | None
    memory_pct: int | None


def language_rows(
    conn: psycopg.Connection, settings: Settings, timezone: str
) -> list[LanguageRow]:
    """Per language, 30 days, only when there is a choice, as on every other page. A
    language since removed from the config keeps its stored name."""
    if not has_choice(settings):
        return []
    return [
        LanguageRow(
            language(settings, o.language).label,
            o,
            share_pct(o.with_compile_error, o.checked),
            share_pct(o.with_timeout, o.checked),
            share_pct(o.with_memory, o.checked),
        )
        for o in get_language_outcomes(conn, timezone, SPEND_HISTORY_DAYS)
    ]


def prompt_versions(settings: Settings) -> str:
    """The prompt version each language's hints use (FR-56), as one line. Languages
    are named only when there is a choice, as on every other page. A language with an
    English prompt (FR-85) shows both, Serbian first."""
    named = has_choice(settings)
    parts = []
    for name in configured_names(settings):
        profile = settings.languages[name]
        if not profile.hint_prompt:
            continue
        versions = " / ".join(
            version
            for version in (profile.hint_prompt, profile.hint_prompt_en)
            if version
        )
        parts.append(f"{versions} ({profile.label})" if named else versions)
    return ", ".join(parts) or "nijedan"


def language_counts(
    conn: psycopg.Connection, settings: Settings
) -> list[tuple[str, int]]:
    """(label, submissions) per language, only when there is a choice, as on every
    other page. A language since removed from the config keeps its stored name."""
    if not has_choice(settings):
        return []
    return [
        (language(settings, row.language).label, row.submissions)
        for row in get_language_counts(conn)
    ]


@bp.before_request
def admin_only() -> ResponseReturnValue | None:
    return staff_guard(admin_only=True)


def _statistics_context() -> dict[str, Any]:
    conn = get_conn()
    llm = get_settings().llm
    spent = get_current_monthly_spending(conn, llm.budget_timezone)
    daily = get_daily_activity(conn, llm.budget_timezone, SPEND_HISTORY_DAYS)
    return {
        "spent": spent,
        "cap": llm.monthly_cost_cap,
        "currency": llm.cost_currency,
        "hints_enabled": bool(llm.provider) and llm.monthly_cost_cap > 0,
        "model": llm.model,
        "prompt_versions": prompt_versions(get_settings()),
        "daily": daily,
        "max_daily_cost": max((d.cost for d in daily), default=0),
        "unusual_days": unusual_days(daily),
        "history_days": SPEND_HISTORY_DAYS,
        "outcomes": get_hint_outcomes(conn, llm.budget_timezone),
        "queue": get_queue_health(conn),
        "totals": get_all_time_totals(conn, llm.budget_timezone),
        "language_counts": language_counts(conn, get_settings()),
        "recent": get_recent_activity(
            conn, llm.budget_timezone, RECENT_DAYS, SPEND_HISTORY_DAYS
        ),
        "recent_days": RECENT_DAYS,
        "language_rows": language_rows(conn, get_settings(), llm.budget_timezone),
        "ratings": get_rating_counts(conn, llm.budget_timezone),
        "service": get_hint_service(
            conn, llm.budget_timezone, get_settings().hints.pending_timeout_s
        ),
    }


def _pregled_context() -> dict[str, Any]:
    """What _admin_pregled.html needs: the three tiles and Danas (FR-111)."""
    conn = get_conn()
    settings = get_settings()
    llm = settings.llm
    config = settings.admin
    today = get_today_counts(conn, llm.budget_timezone)
    checks = get_check_tile(conn)
    hints = get_hint_tile(
        conn,
        llm.budget_timezone,
        settings.hints.pending_timeout_s,
        config.hint_wait_problem_s,
        config.hint_problem_window_s,
    )
    spent = get_current_monthly_spending(conn, llm.budget_timezone)
    zone = ZoneInfo(llm.budget_timezone)
    now = datetime.datetime.now(zone)
    banners: list[Banner] = []
    for place, is_problem in (
        ("hint", hint_status(hints.stalled) == PROBLEM),
        ("check", check_status(checks.oldest_queued_s, config) == PROBLEM),
    ):
        times = [
            (at.astimezone(zone), reason)
            for at, reason in get_error_times(conn, place, config.errors_days)
        ]
        banner = problem_banner(
            place,
            is_problem,
            error_run(times, now, config.error_run_gap_s),
            now,
            config,
        )
        if banner is not None:
            banners.append(banner)
    return {
        "banners": banners,
        "errors": error_rows(
            get_error_groups(conn, config.errors_days), zone, now.date()
        ),
        "errors_days": config.errors_days,
        "tiles": [
            check_tile(checks, config),
            hint_tile(hints, config, today.hints_shown),
            cost_tile(
                spent,
                llm.monthly_cost_cap,
                llm.cost_currency,
                school_today(settings),
                config,
            ),
        ],
        "thresholds": thresholds_line(config),
        "today": today,
        "updated_at": now.strftime("%H:%M:%S"),
        "refresh": config.refresh_s,
    }


def _render_admin(tab: str, status: int = 200, **context: Any) -> ResponseReturnValue:
    """One template for Pregled, Statistika and Nalozi; the tab picks the sections."""
    if tab == "pregled":
        context.update(_pregled_context())
    if tab == "statistika":
        context.update(_statistics_context())
    return render_template("admin.html", tab=tab, **context), status


def _render_accounts(
    teacher_problem: str | None = None,
    teacher_email: str = "",
    teacher_name: str = "",
    student_problem: str | None = None,
    student_username: str = "",
    status: int = 200,
) -> ResponseReturnValue:
    conn = get_conn()
    done = request.args.get("done")
    return _render_admin(
        "nalozi",
        status,
        teachers=list_teachers(conn),
        contributions=get_teacher_contributions(conn, CONTRIBUTION_DAYS),
        contribution_days=CONTRIBUTION_DAYS,
        me=current_staff().id,
        done=done if done in DONE_CODES else None,
        teacher_problem=teacher_problem,
        teacher_email=teacher_email,
        teacher_name=teacher_name,
        student_problem=student_problem,
        student_username=student_username,
    )


@bp.context_processor
def _waitlist_tab_count() -> dict[str, Any]:
    return {"waitlist_count": lambda: count_entries(get_conn())}


@bp.get("/")
def dashboard() -> ResponseReturnValue:
    return _render_admin("pregled")


@bp.get("/pregled/stanje")
def pregled_live() -> ResponseReturnValue:
    """FR-111: the body of Pregled alone, for its 30 s refresh."""
    return render_template("_admin_pregled.html", live=True, **_pregled_context())


@bp.get("/statistika")
def statistics_tab() -> ResponseReturnValue:
    return _render_admin("statistika")


@bp.get("/nalozi")
def accounts() -> ResponseReturnValue:
    return _render_accounts()


def _teacher_problem(email: str, name: str) -> str | None:
    if email == "":
        return "email_missing"
    # Login tells teachers from students by "@" (D29): without one, the teacher could
    # never log in.
    if "@" not in email or any(c.isspace() for c in email):
        return "email_invalid"
    if len(email) > MAX_TEACHER_FIELD_LENGTH:
        return "email_too_long"
    if name == "":
        return "name_missing"
    if len(name) > MAX_TEACHER_FIELD_LENGTH:
        return "name_too_long"
    return None


@bp.post("/teachers")
def create_teacher() -> ResponseReturnValue:
    email = request.form.get("email", "").strip()
    name = request.form.get("name", "").strip()
    password = request.form.get("password", "")
    problem = _teacher_problem(email, name) or password_form_problem(
        password, request.form.get("confirmation", "")
    )
    if problem is None:
        created = insert_teacher(get_conn(), email, name, hash_password(password))
        if not created:
            problem = "email_taken"
    if problem is not None:
        get_conn().rollback()
        return _render_accounts(
            teacher_problem=problem,
            teacher_email=email,
            teacher_name=name,
            status=400,
        )

    get_conn().commit()
    log_event(logger, "teacher_created", actor_id=current_staff().id)
    return redirect(url_for("admin.accounts", done="teacher_created"), 303)


@bp.post("/student-password")
def reset_student_password() -> ResponseReturnValue:
    """The admin can reset any student, not only those in their classes (D40).

    Two steps (FR-40). The dashboard posts only the username; the answer is the
    confirmation page, which names the student and holds the password form. Only that
    form carries confirm=1, so a typed password is never sent back into the HTML.
    """
    username = request.form.get("username", "").strip()
    student = get_student_by_username(get_conn(), username)
    if student is None:
        return _render_accounts(
            student_problem="unknown_student",
            student_username=username,
            status=400,
        )
    if not is_confirmed():
        return render_template(
            "admin_student_password.html", student=student, problem=None
        )

    password = request.form.get("password", "")
    problem = password_form_problem(password, request.form.get("confirmation", ""))
    if problem is not None:
        return render_template(
            "admin_student_password.html", student=student, problem=problem
        ), 400

    set_student_password(get_conn(), student.id, hash_password(password))
    get_conn().commit()
    log_event(
        logger,
        "student_password_reset",
        student_id=student.id,
        actor_id=current_staff().id,
    )
    return redirect(url_for("admin.accounts", done="student_password"), 303)


@bp.get("/waitlist")
def waitlist() -> ResponseReturnValue:
    """FR-95: who signed up on the landing page, newest first."""
    return render_template(
        "admin_waitlist.html",
        entries=list_entries(get_conn()),
        zone=ZoneInfo(get_settings().llm.budget_timezone),
        deleted=request.args.get("done") == "deleted",
    )


@bp.get("/waitlist.csv")
def waitlist_csv() -> ResponseReturnValue:
    """The list for his own replies. Personal data: never cached, never logged."""
    entries = list_entries(get_conn())
    zone = ZoneInfo(get_settings().llm.budget_timezone)
    today = datetime.datetime.now(zone).date().isoformat()
    log_event(
        logger, "waitlist_exported", entries=len(entries), actor_id=current_staff().id
    )
    return Response(
        entries_csv(entries, zone),
        mimetype="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="lista-cekanja-{today}.csv"',
            "Cache-Control": "no-store",
        },
    )


@bp.post("/waitlist/<int:entry_id>/delete")
def delete_waitlist_entry(entry_id: int) -> ResponseReturnValue:
    """Deletion on request (FR-95). The first POST shows the confirmation (FR-40)."""
    entry = get_entry(get_conn(), entry_id)
    if entry is None:
        abort(404)
    if not is_confirmed():
        return render_template("admin_waitlist_delete.html", entry=entry)

    delete_entry(get_conn(), entry.id)
    get_conn().commit()
    log_event(
        logger, "waitlist_entry_deleted", entry_id=entry.id, actor_id=current_staff().id
    )
    return redirect(url_for("admin.waitlist", done="deleted"), 303)


@bp.route("/teacher/<int:teacher_id>/password", methods=["GET", "POST"])
def reset_teacher_password(teacher_id: int) -> ResponseReturnValue:
    account = get_teacher_account(get_conn(), teacher_id)
    if account is None:
        abort(404)

    # FR-40: this page is the confirmation; only its form carries confirm=1. A POST
    # without it changes nothing and shows the page again, with empty fields.
    if request.method == "GET" or not is_confirmed():
        return render_template("teacher_password.html", account=account, problem=None)

    problem = password_form_problem(
        request.form.get("password", ""), request.form.get("confirmation", "")
    )
    if problem is not None:
        return render_template(
            "teacher_password.html", account=account, problem=problem
        ), 400

    set_teacher_password(
        get_conn(), account.id, hash_password(request.form["password"])
    )
    get_conn().commit()
    log_event(
        logger,
        "teacher_password_reset",
        teacher_id=account.id,
        actor_id=current_staff().id,
    )
    return render_template(
        "teacher_password.html", account=account, problem=None, done=True
    )
