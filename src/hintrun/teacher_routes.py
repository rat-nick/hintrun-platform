"""Teacher pages: classes, assignments with the test-case editor, statistics, one
submission, and student password resets (FR-1, FR-2c, FR-5 to FR-7, FR-24 to FR-26).

Access (D40): a teacher sees only their own classes, the admin sees all. The rule is in
the queries (teacher_db.CAN_SEE_CLASS); routes turn a None into 404, so a teacher cannot
tell another teacher's class from one that does not exist.

Language (D30): routes pass stable codes, templates choose the words. Logs carry
internal IDs only: never names, usernames, emails, code or passwords.
"""

import logging
import re
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

import yaml
from flask import (
    Blueprint,
    Response,
    abort,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask.typing import ResponseReturnValue
from pydantic import ValidationError
from werkzeug.datastructures import MultiDict

from hintrun import assignment_steps
from hintrun.assignment_ai.changes import (
    SOLUTION_STEP,
    TESTS_ADDED,
    get_change,
    list_changes,
    record_ai_change,
    step_fields,
    undo_change,
    undo_plan,
)
from hintrun.assignment_ai.checks import clarity_panel, own_check_panel
from hintrun.assignment_ai.proposals import THEME_IDEAS, solve_panel, story_panel
from hintrun.assignment_ai.queue import (
    AiRunRefused,
    StoredAiRun,
    close_open_runs,
    close_run,
    get_ai_run,
    queue_ai_run,
)
from hintrun.assignment_live import build_live, chosen_filter
from hintrun.cli import (
    MAX_ASSIGNMENT_TITLE_LENGTH,
    MAX_CLASS_NAME_LENGTH,
    generate_class_code,
)
from hintrun.code_view import code_html
from hintrun.config import Settings, school_today
from hintrun.db_accounts import set_student_password as store_student_password
from hintrun.db_assignments import (
    AssignmentRecord,
    insert_assignment,
    set_assignment_open,
)
from hintrun.db_classes import (
    insert_class,
    set_class_active,
    set_class_languages,
    set_class_ui_language,
)
from hintrun.db_hints import is_hint_pending
from hintrun.drafts.contract import Draft
from hintrun.drafts.pages import list_drafts, visible_draft
from hintrun.i18n import LANGUAGES as PAGE_LANGUAGES
from hintrun.kursevi import (
    assignment_titles,
    course_activity,
    last_seen_text,
    students_of_courses,
)
from hintrun.languages import (
    DEFAULT_LANGUAGE,
    Language,
    allowed_for_any_kind,
    configured_profiles,
    has_choice,
    language,
    names_of_kind,
    profiles_of_kind,
    read_class_languages,
    shows_language,
)
from hintrun.limits import default_limits, limit_problems
from hintrun.list_params import parse_date, read_list_params
from hintrun.llm_prompt import build_llm_prompt
from hintrun.napredak import (
    REFRESH_COOKIE,
    SORT_STUCK,
    build_napredak,
    refresh_choice,
)
from hintrun.page_state import PageState, page_state, refresh_seconds
from hintrun.passwords import find_password_problem, hash_password
from hintrun.predaje import (
    OUTCOME_FILTERS,
    PredajeFilters,
    list_course_assignments,
    list_predaje,
    parse_keyset,
    weekday_name,
)
from hintrun.reference_checks import ReferenceCheck, get_reference_check
from hintrun.request_context import (
    current_staff,
    get_conn,
    get_settings,
    is_confirmed,
    staff_guard,
)
from hintrun.structured_logging import log_event
from hintrun.teacher_db import (
    CLASS_ASSIGNMENT_LIST_SPEC,
    HINT_LIST_SPEC,
    SUBMISSION_LIST_SPEC,
    HintRecord,
    HintToImprove,
    TeacherAssignment,
    TeacherClass,
    TeacherSubmission,
    change_tests,
    copy_assignment,
    count_submissions,
    get_assignment,
    get_class,
    get_class_student,
    get_hint_record,
    get_hint_to_improve,
    get_student_progress,
    get_submission,
    list_attempts,
    list_case_results,
    list_class_assignments,
    list_class_students,
    list_classes,
    list_grid_assignments,
    list_hints,
    list_submissions,
    list_submitters,
    list_teacher_hints,
    save_teacher_hint,
    set_assignment_archived,
    update_assignment,
)
from hintrun.test_case_form import (
    MAX_FORM_ROWS,
    CaseProblem,
    CaseRow,
    PasteError,
    find_problems,
    read_rows,
    rows_from_pasted_yaml,
    rows_from_test_file,
    to_test_file,
)
from hintrun.testcases import (
    DATABASE_MAX_LENGTH,
    EMPTY_WEB_FILE,
    INPUT_MAX_LENGTH,
    MAX_CASES_PER_TEST_FILE,
    MAX_TEST_FILE_BYTES,
    NAME_MAX_LENGTH,
    Case,
    HttpCase,
    TestKind,
    cases_by_name,
    empty_test_file,
    file_kind,
    is_empty_test_file,
    parse_test_file,
    stored_cases,
    stored_kind,
)
from hintrun.tests_review import (
    ExistingChoice,
    Pick,
    add_picked,
    apply_choices,
    generate_card,
    tests_panel,
    tests_request,
)
from hintrun.texts import is_english, tr
from hintrun.tracebacks import clean_error_message
from hintrun.web_result import WebCaseView, web_case_view
from hintrun.web_test_form import (
    EXAMPLE_CASES,
    WebFields,
    WebProblem,
    build_test_file,
    fields_from_test_file,
    read_sql_upload,
)
from hintrun.where_stuck import chosen_mode, get_where_stuck

bp = Blueprint("teacher", __name__, url_prefix="/teacher")
logger = logging.getLogger(__name__)

# The description is Markdown (FR-49) shown to students; this keeps one paste accident from
# filling the page. Generous for a task statement.
MAX_DESCRIPTION_CHARS = 20000
NEW_FORM_BLANK_ROWS = 2
# Same beat as the student page (student_routes imports this module, so no import back).
WAIT_DOTS_CYCLE_MS = 1200


@bp.before_request
def teachers_only() -> ResponseReturnValue | None:
    return staff_guard()


def _class_or_404(class_id: int) -> TeacherClass:
    staff = current_staff()
    found = get_class(get_conn(), class_id, staff.id, staff.is_admin)
    if found is None:
        abort(404)
    return found


def _assignment_or_404(assignment_id: int) -> TeacherAssignment:
    staff = current_staff()
    found = get_assignment(get_conn(), assignment_id, staff.id, staff.is_admin)
    if found is None:
        abort(404)
    return found


def password_form_problem(password: str, confirmation: str) -> str | None:
    """The code for the first problem with a new password, or None. Shared with the
    admin pages. The password is checked exactly as typed, never stripped (FR-2d)."""
    problem = find_password_problem(password)
    if problem is not None:
        return problem.value
    if password != confirmation:
        return "password_mismatch"
    return None


def sr_plural(count: int, one: str, few: str, many: str) -> str:
    """The Serbian form that goes with a count: 1 kurs, 3 kursa, 5 kurseva, 11 kurseva.
    Registered as a Jinja global so templates do not repeat the rule. English pages
    translate the one form for 1 and the few form otherwise (the catalog holds both)."""
    if is_english():
        return tr(one if count == 1 else few)
    if count % 10 == 1 and count % 100 != 11:
        return one
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return few
    return many


# --- classes ---------------------------------------------------------------------------


def _render_home(
    error: str | None = None, name: str = "", status: int = 200
) -> ResponseReturnValue:
    staff = current_staff()
    classes = list_classes(get_conn(), staff.id, staff.is_admin)
    settings = get_settings()
    zone = ZoneInfo(settings.llm.budget_timezone)
    today = school_today(settings)
    now = datetime.now(UTC)
    activity = {c.id: course_activity(get_conn(), c.id, today, zone) for c in classes}
    last_seen = {
        c.id: last_seen_text(activity[c.id].last_at, now, zone) for c in classes
    }
    context: dict[str, object] = {
        "activity": activity,
        "last_seen": last_seen,
        "page": None,
    }
    if classes and error is None:
        context.update(_home_submissions(classes, zone))
    return (
        render_template(
            "teacher_home.html",
            classes=classes,
            error=error,
            name=name,
            max_name_length=MAX_CLASS_NAME_LENGTH,
            **context,
        ),
        status,
    )


def _home_submissions(classes: list[TeacherClass], zone: ZoneInfo) -> dict[str, object]:
    """The combined "Poslednje predaje" of the Kursevi page: the submissions to the
    assignments of the teacher's courses, filtered by course, outcome and student. A
    value that is not one of the teacher's is dropped, not an error."""
    try:
        keyset = parse_keyset(request.args.get("pre"))
        newest = parse_keyset(request.args.get("od"))
    except ValueError:
        abort(400)
    all_ids = [c.id for c in classes]
    course_id = _positive_arg("kurs")
    course_id = course_id if course_id in all_ids else None
    class_ids = [course_id] if course_id else all_ids
    students = students_of_courses(get_conn(), all_ids)
    student_id = _positive_arg("ucenik")
    outcome = request.args.get("ishod")
    filters = PredajeFilters(
        None,
        outcome if outcome in OUTCOME_FILTERS else None,
        student_id if student_id in {s.id for s in students} else None,
    )
    page = list_predaje(
        get_conn(),
        class_ids,
        filters,
        keyset,
        newest,
        zone,
        assignment_titles(get_conn(), class_ids),
    )
    args = {**filters.as_args(), **({"kurs": course_id} if course_id else {})}
    args.pop("zadatak", None)
    return {
        "page": page,
        "paged": keyset is not None,
        "filters": filters,
        "filter_args": args,
        "course_id": course_id,
        "students": students,
    }


@bp.get("/")
def home() -> ResponseReturnValue:
    return _render_home()


@bp.post("/classes")
def create_class() -> ResponseReturnValue:
    name = request.form.get("name", "").strip()
    if name == "":
        return _render_home("name_missing", name, 400)
    if len(name) > MAX_CLASS_NAME_LENGTH:
        return _render_home("name_too_long", name, 400)

    staff = current_staff()
    new_class = insert_class(get_conn(), staff.id, name, generate_class_code())
    get_conn().commit()
    log_event(logger, "class_created", class_id=new_class.id, actor_id=staff.id)
    return redirect(url_for("teacher.view_class", class_id=new_class.id), 303)


def _render_course(found: TeacherClass, tab: str, **context: object) -> str:
    """One tab of the course page (FR-105): the head and tab row are the same on every
    tab, `context` holds what only that tab shows."""
    return render_template(
        "teacher_class.html",
        cls=found,
        tab=tab,
        changed=CLASS_CHANGES.get(request.args.get("promena", "")),
        **context,
    )


@bp.get("/class/<int:class_id>")
def view_class(class_id: int) -> ResponseReturnValue:
    """The Napredak tab, the course's first page (FR-104, FR-105)."""
    found = _class_or_404(class_id)
    settings = get_settings()
    grid_assignments = list_grid_assignments(get_conn(), class_id)
    # No grid without both rows and columns, so no progress query either.
    show_napredak = bool(found.student_count and grid_assignments)
    chosen = request.args.get("osvezavanje")
    refresh = _napredak_refresh(settings, chosen)
    sort_stuck = request.args.get("redosled") == SORT_STUCK
    response = make_response(
        _render_course(
            found,
            "napredak",
            nap=(
                build_napredak(get_conn(), settings, class_id, sort_stuck)
                if show_napredak
                else None
            ),
            refresh=refresh,
            sort_stuck=sort_stuck,
            weekday=_weekday_name(),
            now_epoch=int(time.time()),
        )
    )
    return _remember_refresh(response, chosen, refresh)


def _remember_refresh(response: Response, chosen: str | None, refresh: int) -> Response:
    if chosen is not None and chosen == str(refresh):
        # Remembered per browser; the teacher's choice needs no migration (FR-104).
        response.set_cookie(
            REFRESH_COOKIE, chosen, max_age=365 * 24 * 3600, samesite="Lax"
        )
    return response


@bp.get("/class/<int:class_id>/zadaci")
def class_assignments(class_id: int) -> ResponseReturnValue:
    """The Zadaci tab: the assignments table and the teacher's drafts (FR-105)."""
    found = _class_or_404(class_id)
    staff = current_staff()
    # FR-46: filter and sort come from the URL, checked against a fixed list.
    params = read_list_params(CLASS_ASSIGNMENT_LIST_SPEC, request.args)
    return _render_course(
        found,
        "zadaci",
        params=params,
        assignments=list_class_assignments(
            get_conn(), class_id, params, staff.id, staff.is_admin
        ),
        drafts=list_drafts(get_conn(), staff.id, staff.is_admin),
    )


@bp.get("/class/<int:class_id>/ucenici")
def class_students(class_id: int) -> ResponseReturnValue:
    """The Učenici tab (FR-105)."""
    found = _class_or_404(class_id)
    return _render_course(
        found, "ucenici", students=list_class_students(get_conn(), class_id)
    )


def _positive_arg(name: str) -> int | None:
    raw = request.args.get(name, "")
    return (
        int(raw) if raw.isascii() and raw.isdigit() and 0 < int(raw) < 2**62 else None
    )


@bp.get("/class/<int:class_id>/predaje")
def class_predaje(class_id: int) -> ResponseReturnValue:
    """The Predaje tab: every submission to the course's assignments, newest first
    (FR-106). Filters and the keyset of "Prikaži starije" are GET parameters; the
    student filter is an id, never a name, so no name reaches an access log."""
    found = _class_or_404(class_id)
    try:
        keyset = parse_keyset(request.args.get("pre"))
        newest = parse_keyset(request.args.get("od"))
    except ValueError:
        abort(400)
    assignments = list_course_assignments(get_conn(), class_id)
    students = list_class_students(get_conn(), class_id)
    # A value that is not one of this course's is dropped, not an error.
    assignment_id = _positive_arg("zadatak")
    student_id = _positive_arg("ucenik")
    outcome = request.args.get("ishod")
    filters = PredajeFilters(
        assignment_id if assignment_id in {a.id for a in assignments} else None,
        outcome if outcome in OUTCOME_FILTERS else None,
        student_id if student_id in {s.id for s in students} else None,
    )
    page = list_predaje(
        get_conn(),
        [class_id],
        filters,
        keyset,
        newest,
        ZoneInfo(get_settings().llm.budget_timezone),
        {a.id: (a.title, found.name) for a in assignments},
    )
    return _render_course(
        found,
        "predaje",
        page=page,
        filters=filters,
        paged=keyset is not None,
        assignments=assignments,
        students=students,
        now_epoch=int(time.time()),
    )


@bp.get("/class/<int:class_id>/podesavanja")
def class_settings(class_id: int) -> ResponseReturnValue:
    """The Podešavanja tab: course language, languages, end of year (FR-105)."""
    found = _class_or_404(class_id)
    settings = get_settings()
    return _render_course(
        found,
        "podesavanja",
        # FR-52: only when there is something to choose.
        languages=configured_profiles(settings) if has_choice(settings) else [],
        # What students may use now (the empty list means all of them).
        allowed=allowed_for_any_kind(settings, found.languages),
    )


def _napredak_refresh(settings: Settings, chosen: str | None) -> int:
    """The grid's refresh interval: this request's choice, else the cookie, else the
    configured default."""
    default = settings.web.napredak_refresh_s
    remembered = refresh_choice(request.cookies.get(REFRESH_COOKIE), default)
    return refresh_choice(chosen, remembered)


def _weekday_name() -> str:
    return weekday_name(school_today(get_settings()))


@bp.get("/class/<int:class_id>/napredak")
def class_napredak(class_id: int) -> ResponseReturnValue:
    """FR-104: the grid alone, for the page's refresh. 404 for another teacher's class
    like the page (D40)."""
    found = _class_or_404(class_id)
    settings = get_settings()
    sort_stuck = request.args.get("redosled") == SORT_STUCK
    response = make_response(
        render_template(
            "_napredak.html",
            cls=found,
            nap=build_napredak(get_conn(), settings, class_id, sort_stuck),
            refresh=_napredak_refresh(settings, None),
            sort_stuck=sort_stuck,
            now_epoch=int(time.time()),
            oob=True,
        )
    )
    response.headers["Cache-Control"] = "no-store"
    return response


# The flag after a redirect, so the page can confirm what happened.
CLASS_CHANGES = {
    "deaktiviran": "deactivated",
    "aktiviran": "activated",
    "jezici": "languages",
    "jezik": "ui_language",
}


@bp.post("/class/<int:class_id>/ui-language")
def set_class_page_language(class_id: int) -> ResponseReturnValue:
    """FR-85: the language the class's students see. The owner or an admin only
    (404 else)."""
    found = _class_or_404(class_id)
    ui_language = request.form.get("ui_language", "")
    if ui_language not in PAGE_LANGUAGES:
        abort(400)
    set_class_ui_language(get_conn(), found.id, ui_language)
    get_conn().commit()
    log_event(
        logger,
        "class_ui_language_set",
        class_id=found.id,
        actor_id=current_staff().id,
        ui_language=ui_language,
    )
    return redirect(
        url_for(
            "teacher.class_settings",
            class_id=found.id,
            promena="jezik",
            _anchor="jezik-h",
        ),
        303,
    )


@bp.post("/class/<int:class_id>/languages")
def set_class_language_list(class_id: int) -> ResponseReturnValue:
    """FR-52: the languages the class allows. The owner or an admin only (404 else).
    No box checked allows every configured language."""
    found = _class_or_404(class_id)
    languages = read_class_languages(get_settings(), request.form.getlist("language"))
    if languages is None:
        abort(400)
    set_class_languages(get_conn(), found.id, languages)
    get_conn().commit()
    log_event(
        logger,
        "class_languages_set",
        class_id=found.id,
        actor_id=current_staff().id,
        # One token (the log allows no commas): "python:nasm", or "all".
        language=":".join(languages) or "all",
    )
    return redirect(
        url_for(
            "teacher.class_settings",
            class_id=found.id,
            promena="jezici",
            _anchor="jezici-h",
        ),
        303,
    )


@bp.post("/class/<int:class_id>/active")
def set_class_active_state(class_id: int) -> ResponseReturnValue:
    """FR-4: deactivate or reactivate a class. The owner or an admin only (404 else)."""
    found = _class_or_404(class_id)
    active = request.form.get("active") == "1"
    if not active and not is_confirmed():
        # FR-40: deactivating needs a confirmation; reactivating does not.
        return render_template(
            "confirm.html",
            action="deactivate_class",
            cls=found,
            post_url=url_for("teacher.set_class_active_state", class_id=found.id),
            fields={"active": "0"},
            back_url=url_for("teacher.class_settings", class_id=found.id),
        )
    set_class_active(get_conn(), found.id, active)
    get_conn().commit()
    log_event(
        logger,
        "class_activated" if active else "class_deactivated",
        class_id=found.id,
        actor_id=current_staff().id,
    )
    flag = "aktiviran" if active else "deaktiviran"
    return redirect(
        url_for("teacher.class_settings", class_id=found.id, promena=flag), 303
    )


# --- assignment form -------------------------------------------------------------------


@dataclass(frozen=True)
class AssignmentFields:
    """The non-case fields of the form, as typed (limits stay text until checked)."""

    title: str
    description: str
    reference_solution: str
    time_limit_ms: str
    memory_limit_mb: str
    # FR-54. The form shows a choice only when more than one language is configured.
    reference_language: str = DEFAULT_LANGUAGE
    # FR-93, FR-96: on for a new assignment (and one filled from a draft) until the
    # teacher unticks it; product rules (his, 2026-12-12), not settings.
    editor_completion: bool = True
    hints_enabled: bool = True
    # FR-103, ISO yyyy-mm-dd as the date input sends it. Empty: no date yet; the first
    # opening for students sets it.
    lesson_date: str = ""


@dataclass(frozen=True)
class CheckedFields:
    title: str
    description: str
    reference_solution: str | None
    time_limit_ms: int
    memory_limit_mb: int
    reference_language: str
    editor_completion: bool
    hints_enabled: bool
    lesson_date: date | None


def _read_fields(
    form: MultiDict[str, str], base: AssignmentFields, steps: frozenset[str]
) -> AssignmentFields:
    """The fields the posted steps carry, as typed; the others stay as in `base` (the
    stored assignment, or the defaults of a new one). So does a text field the post
    lacks (a page drawn before it existed, FR-103); a posted empty one is emptied. An
    unticked checkbox is not posted at all, so on a posted step absent means off."""
    fields = base
    if assignment_steps.TEXT in steps:
        fields = replace(
            fields,
            title=form.get("title", base.title).strip(),
            description=form.get("description", base.description).replace("\r\n", "\n"),
            lesson_date=form.get("lesson_date", base.lesson_date).strip(),
        )
    if assignment_steps.SOLUTION in steps:
        fields = replace(
            fields,
            reference_solution=form.get(
                "reference_solution", base.reference_solution
            ).replace("\r\n", "\n"),
            reference_language=form.get("reference_language", base.reference_language),
        )
    if assignment_steps.SETTINGS in steps:
        fields = replace(
            fields,
            time_limit_ms=form.get("time_limit_ms", base.time_limit_ms).strip(),
            memory_limit_mb=form.get("memory_limit_mb", base.memory_limit_mb).strip(),
            editor_completion=form.get("editor_completion") == "1",
            hints_enabled=form.get("hints_enabled") == "1",
        )
    return fields


def _posted_steps(form: MultiDict[str, str]) -> frozenset[str]:
    """The steps whose fields this post carries: the one it names. A post that names
    none is the whole form of a page drawn before the steps existed, or a hand-made
    request: it carries everything."""
    step = form.get("step")
    if step in assignment_steps.STEPS:
        return frozenset({str(step)})
    return frozenset(assignment_steps.STEPS)


def _limit_minima() -> tuple[int, int]:
    sandbox = get_settings().sandbox
    return sandbox.min_time_limit_ms, sandbox.min_memory_limit_mb


def _limit_maxima() -> tuple[int, int]:
    # A case can never get more than the container itself has (sandbox.py caps the
    # whole run at sandbox.timeout_s and memory at sandbox.memory_mb).
    sandbox = get_settings().sandbox
    return sandbox.timeout_s * 1000, sandbox.memory_mb


def _positive_int(text: str) -> int | None:
    if not text.isdigit():  # also rejects "", "-1" and "1.5"
        return None
    value = int(text)
    return value if value > 0 else None


# A lesson date outside these years is a typo ("0226-12-21" in a plain text box).
LESSON_YEARS = range(2000, 2100)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _lesson_date(text: str) -> date | None:
    """The date in `text`, only as the date input sends it (yyyy-mm-dd) and in a
    plausible year; None for anything else, empty included."""
    if not _ISO_DATE.fullmatch(text):
        return None
    day = parse_date(text)
    return day if day is not None and day.year in LESSON_YEARS else None


def _check_fields(
    fields: AssignmentFields,
    kind: TestKind,
    stored: tuple[int, int] | None = None,
    stored_language: str | None = None,
    keep_lesson_date: bool = False,
) -> tuple[CheckedFields | None, list[str]]:
    """The checked values, or None and every problem code.

    `stored` is the (time ms, memory MB) of the assignment being edited. An old
    assignment below the minimums keeps its value: saving it unchanged is not refused.
    Likewise `stored_language`, its reference language: kept even when that language
    is no longer configured, so an edit never rewrites it unasked. `keep_lesson_date`:
    the edited assignment is open and has a lesson date, which cannot be emptied: only
    the next opening would fill it again, and the Napredak grid would lose the
    assignment until then. This also catches an edit page loaded before another tab
    opened the assignment.
    """
    problems: list[str] = []
    if fields.title == "":
        problems.append("title_missing")
    elif len(fields.title) > MAX_ASSIGNMENT_TITLE_LENGTH:
        problems.append("title_too_long")
    # An empty text is allowed here: the assignment exists from its first saved title
    # (FR-114), and the checklist of step 3 keeps it from being opened without one.
    if len(fields.description) > MAX_DESCRIPTION_CHARS:
        problems.append("description_too_long")
    # In page order, so the error list reads top to bottom.
    lesson_date = _lesson_date(fields.lesson_date)
    if fields.lesson_date and lesson_date is None:
        # A browser without a date picker shows a text box, so this can be typed.
        problems.append("lesson_date_invalid")
    elif keep_lesson_date and lesson_date is None:
        problems.append("lesson_date_missing_open")
    if len(fields.reference_solution) > get_settings().submissions.max_code_chars:
        problems.append("reference_too_long")
    accepted = [*names_of_kind(get_settings(), kind), stored_language]
    if fields.reference_language not in accepted:
        # Only a hand-made request.
        problems.append("reference_language_invalid")

    time_limit_ms = _positive_int(fields.time_limit_ms)
    memory_limit_mb = _positive_int(fields.memory_limit_mb)
    if time_limit_ms is None:
        problems.append("time_invalid")
    if memory_limit_mb is None:
        problems.append("memory_invalid")
    problems += limit_problems(
        get_settings().sandbox, time_limit_ms, memory_limit_mb, stored
    )

    if problems or time_limit_ms is None or memory_limit_mb is None:
        return None, problems
    reference = fields.reference_solution
    return (
        CheckedFields(
            title=fields.title,
            description=fields.description,
            # An empty box means "no reference solution", not an empty one.
            reference_solution=reference if reference.strip() else None,
            time_limit_ms=time_limit_ms,
            memory_limit_mb=memory_limit_mb,
            reference_language=fields.reference_language,
            editor_completion=fields.editor_completion,
            hints_enabled=fields.hints_enabled,
            lesson_date=lesson_date,
        ),
        [],
    )


def _row_action(form: MultiDict[str, str], rows: list[CaseRow]) -> list[CaseRow] | None:
    """Handle the "add case" and "remove case" buttons, which only redraw the form.

    Returns the new rows, or None when the button was "save". Nothing is written for
    add or remove; that is how the editor works without JavaScript.
    """
    remove = form.get("remove_case")
    if remove is not None:
        if remove.isdigit() and int(remove) < len(rows):
            index = int(remove)
            rows = rows[:index] + rows[index + 1 :]
        return rows or [CaseRow()]
    if form.get("action") == "add_case":
        return [*rows, CaseRow()] if len(rows) < MAX_FORM_ROWS else rows
    return None


def _load_yaml_redraw(
    target: "FormTarget", kind: TestKind, fields: AssignmentFields, rows: list[CaseRow]
) -> ResponseReturnValue | None:
    """FR-80: "Učitaj u testove" replaces the rows with the pasted cases and redraws;
    nothing is saved. A refused paste keeps the rows and the pasted text. None when
    the button was another one. Callers call this only for an editable stdin form."""
    if request.form.get("action") != "load_yaml":
        return None
    pasted = request.form.get("yaml_paste", "")
    try:
        loaded = rows_from_pasted_yaml(pasted)
    except PasteError as e:
        return _render_form(
            target,
            kind=kind,
            fields=fields,
            rows=rows,
            yaml_paste=pasted,
            yaml_error=e.code,
            status=400,
        )
    return _render_form(target, kind=kind, fields=fields, rows=loaded, notice="loaded")


def _redraw_notice(
    form: MultiDict[str, str], before: list[CaseRow], after: list[CaseRow]
) -> str | None:
    """Which info alert the redrawn form shows: "added", "removed" or none."""
    if "remove_case" in form:
        return "removed"
    return "added" if len(after) > len(before) else None


@dataclass(frozen=True)
class FormTarget:
    """Where the form is: a new assignment in a class, or an existing assignment."""

    mode: Literal["new", "edit"]
    cls_id: int
    cls_name: str
    assignment_id: int | None
    assignment_title: str | None = None  # the stored title, for the breadcrumb on edit
    # The stored reference language on edit: offered even if no longer configured.
    reference_language: str | None = None
    # FR-114: which of the three steps is drawn, and the assignment as stored (None
    # while it is not saved yet).
    step: str = assignment_steps.TEXT
    stored: TeacherAssignment | None = None


def _reference_choices(target: FormTarget, kind: TestKind) -> list[Language]:
    """The reference language's options (FR-54, FR-75): none when only one language of
    the assignment's kind is configured, else every one of the kind plus the stored one
    if it no longer is."""
    settings = get_settings()
    names = names_of_kind(settings, kind)
    if len(names) < 2:
        return []
    choices = profiles_of_kind(settings, kind)
    stored = target.reference_language
    if stored is not None and stored not in names:
        choices.append(language(settings, stored))
    return choices


def _llm_prompts(
    kind: TestKind, fields: AssignmentFields, web: WebFields | None
) -> dict[str, str]:
    """FR-81: the prompt for an LLM, as drawn now (for the fold-out) and with tokens the
    browser fills from the live fields, each with and without the request for a solution."""
    settings = get_settings()
    language_label = language(settings, fields.reference_language).label
    database = web.database if web is not None else ""

    def prompt(want_solution: bool, live: bool) -> str:
        return build_llm_prompt(
            kind=kind,
            description=fields.description,
            solution=fields.reference_solution,
            language=language_label,
            database=database,
            want_solution=want_solution,
            live=live,
        )

    return {
        "language": language_label,
        "plain": prompt(False, False),
        "with_solution": prompt(True, False),
        "live_plain": prompt(False, True),
        "live_with_solution": prompt(True, True),
    }


def _progress(found: TeacherAssignment | None) -> assignment_steps.Progress:
    """What step bar and checklist know about the assignment as stored."""
    if found is None:
        return assignment_steps.Progress(False, False, False, 0, 0, False)
    cases = stored_cases(found.test_file)
    return assignment_steps.Progress(
        title=found.title.strip() != "",
        text=found.description.strip() != "",
        solution=(found.reference_solution or "").strip() != "",
        tests=len(cases),
        visible_tests=sum(1 for c in cases if not c.hidden),
        opened=found.open or found.has_submissions,
    )


def _solution_check(
    check: "ReferenceCheckView | None",
) -> assignment_steps.SolutionCheck:
    if check is None:
        return "none"
    if check.waiting:
        return "waiting"
    if check.status == "failed":
        return "failed"
    return "fails" if check.problems else "passes"


def _step_context(
    target: FormTarget,
    rows: list[CaseRow],
    tests_locked: bool,
    reference_language: str,
    kind: TestKind,
) -> dict[str, object]:
    """What the step bar, the bottom bar and the steps' own panels need (FR-114)."""
    found = target.stored
    progress = _progress(found)
    context: dict[str, object] = {
        "step": target.step,
        "steps": assignment_steps.step_views(target.step, progress),
        "back_step": assignment_steps.step_before(target.step),
        "next_step": assignment_steps.step_after(target.step),
        # Step 2's "Dalje" is a secondary button while there is nothing to go on with.
        "stored_tests": progress.tests,
        "has_tests": progress.tests > 0 or any(not r.is_blank() for r in rows),
        "submission_count": count_submissions(get_conn(), found.id)
        if found is not None and tests_locked
        else 0,
        "check": None,
        "readiness": None,
        "language_label": _language_label(reference_language),
    }
    if found is None:
        return context
    check = _reference_check_view(found)
    context["check"] = check
    context["check_poll_url"] = url_for(
        "teacher.reference_check_panel", assignment_id=found.id
    )
    if target.step == assignment_steps.SOLUTION:
        example = _reference_example_view(found)
        context["example"] = example
        context["example_url"] = url_for(
            "teacher.reference_example", assignment_id=found.id
        )
        if kind == "stdin":
            context.update(_ai_tests_context(found, example))
            context["ai_own_check"] = own_check_panel(
                get_conn(),
                get_settings(),
                found.id,
                has_solution=(found.reference_solution or "").strip() != "",
                example_state=example.state,
            )
            context["ai_solve"] = solve_panel(
                get_conn(),
                get_settings(),
                found.id,
                has_text=found.description.strip() != "",
            )
    if target.step == assignment_steps.TEXT:
        context["ai_story"] = story_panel(
            get_conn(), get_settings(), found.id, description=found.description
        )
        context["theme_ideas"] = THEME_IDEAS
        context["ai_clarity"] = clarity_panel(
            get_conn(),
            get_settings(),
            found.id,
            has_text=found.description.strip() != "",
        )
    context["ai_notice"] = request.args.get("ai")
    context["ai_currency"] = get_settings().llm.cost_currency
    zone = ZoneInfo(get_settings().llm.budget_timezone)
    context["ai_changes"] = list_changes(get_conn(), found.id, target.step, zone)
    context["autosave_url"] = url_for(
        "teacher.autosave_step", assignment_id=found.id, step=target.step
    )
    context["autosave_pause_ms"] = int(get_settings().web.form_autosave_pause_s * 1000)
    context["step_urls"] = {
        step: _step_url(found.id, step) for step in assignment_steps.STEPS
    }
    if target.step == assignment_steps.SETTINGS:
        context["readiness"] = assignment_steps.Readiness(
            text=progress.text,
            tests=progress.tests,
            visible_tests=progress.visible_tests,
            solution=_solution_check(check),
            solution_failing=len(check.problems) if check else 0,
            solution_total=check.total if check else 0,
            lesson_date=_lesson_text(found.lesson_date) or "",
        )
    return context


def _language_label(name: str | None) -> str:
    return language(get_settings(), name).label if name else ""


def _render_form(
    target: FormTarget,
    *,
    kind: TestKind,
    fields: AssignmentFields,
    rows: list[CaseRow],
    web: WebFields | None = None,
    web_problems: list[WebProblem] | None = None,
    tests_locked: bool = False,
    problems: list[str] | None = None,
    case_problems: list[CaseProblem] | None = None,
    notice: str | None = None,
    yaml_paste: str = "",
    yaml_error: str | None = None,
    status: int = 200,
) -> ResponseReturnValue:
    min_time_ms, max_time_ms = _limit_minima()[0], _limit_maxima()[0]
    max_code_chars = get_settings().submissions.max_code_chars
    web_names = names_of_kind(get_settings(), "http")
    web_profile = language(get_settings(), web_names[0]) if web_names else None
    # The box is not drawn when the tests are locked (FR-5b).
    prompts = None if tests_locked else _llm_prompts(kind, fields, web)
    by_row: dict[int, list[str]] = {}
    for p in case_problems or []:
        if p.row is not None:
            by_row.setdefault(p.row, []).append(p.code)
    return (
        render_template(
            "assignment_form.html",
            target=target,
            kind=kind,
            # FR-75: the kind can be chosen while the assignment is new, if the school
            # has a profile for the other one.
            fields=fields,
            rows=rows,
            # None: the teacher never saw the web fields on this form, so a web form
            # starts from the example; an emptied field is "" and stays empty.
            web=web if web is not None else WebFields(cases=EXAMPLE_CASES),
            web_seen=web is not None,
            llm=prompts,
            web_label=web_profile.label if web_profile else "",
            web_default_memory_mb=_default_limits("http")[1] if web_profile else "",
            max_test_file_bytes=MAX_TEST_FILE_BYTES,
            max_test_file_bytes_text=f"{MAX_TEST_FILE_BYTES:,}".replace(",", "."),
            web_problems=web_problems or [],
            max_sql_chars=DATABASE_MAX_LENGTH,
            tests_locked=tests_locked,
            problems=problems or [],
            case_problems=[p.code for p in case_problems or [] if p.row is None],
            row_problems=by_row,
            notice=notice,
            yaml_paste=yaml_paste,
            yaml_error=yaml_error,
            **_limit_context(),
            max_cases=MAX_CASES_PER_TEST_FILE,
            name_max=NAME_MAX_LENGTH,
            io_max=INPUT_MAX_LENGTH,
            max_rows=MAX_FORM_ROWS,
            min_time_text=f"{min_time_ms:,}".replace(",", "."),
            max_time_text=f"{max_time_ms:,}".replace(",", "."),
            max_code_chars=max_code_chars,
            max_code_chars_text=f"{max_code_chars:,}".replace(",", "."),
            # FR-54: the reference solution's language, a choice only when there is one.
            languages=_reference_choices(target, kind),
            **_step_context(
                target, rows, tests_locked, fields.reference_language, kind
            ),
        ),
        status,
    )


def _default_limits(kind: TestKind) -> tuple[str, str]:
    """What the limit fields of a new assignment of this kind start with: its profile's
    defaults, else the sandbox limits."""
    settings = get_settings()
    profile = settings.languages[names_of_kind(settings, kind)[0]]
    time_ms, memory_mb = default_limits(settings.sandbox, profile)
    return str(time_ms), str(memory_mb)


def _posted_kind(form: MultiDict[str, str]) -> TestKind:
    """The kind a new assignment's form was drawn for; stdin for anything else."""
    if form.get("kind") == "http" and names_of_kind(get_settings(), "http"):
        return "http"
    return "stdin"


def _read_web_fields(form: MultiDict[str, str]) -> WebFields | None:
    """The web fields as posted; None when the form did not carry them at all (a stdin
    form the teacher has not switched from), which is not the same as emptied."""
    if "cases_yaml" not in form and "database_sql" not in form:
        return None
    return WebFields(
        database=form.get("database_sql", "").replace("\r\n", "\n"),
        cases=form.get("cases_yaml", "").replace("\r\n", "\n"),
    )


def _web_test_file(web: WebFields) -> tuple[WebFields, str | None, list[WebProblem]]:
    """The fields (with an uploaded .sql file in place of the typed SQL), the test file
    they make, and what is wrong with them: the checks of FR-74, run on save."""
    uploaded, upload_problem = read_sql_upload(request.files.get("database_file"))
    if upload_problem is not None:
        return web, None, [upload_problem]
    if uploaded is not None:
        web = replace(web, database=uploaded)
    built = build_test_file(web)
    return web, built.test_file, built.problems


@dataclass(frozen=True)
class DraftedForm:
    """What a draft puts in the new-assignment form."""

    kind: TestKind
    fields: AssignmentFields
    rows: list[CaseRow]
    web: WebFields | None = None
    yaml_paste: str = ""
    yaml_error: str | None = None


def _form_from_web_draft(draft: Draft, fields: AssignmentFields) -> DraftedForm:
    """A web draft's cases_yaml is a whole test file (FR-74): the SQL goes in its field
    and the rest in the cases box. When it does not parse, the whole text goes in the
    cases box and the other fields are still filled; saving reports what is wrong."""
    try:
        web = fields_from_test_file(draft.cases_yaml)
    except (yaml.YAMLError, KeyError, AttributeError, TypeError, RecursionError):
        web = WebFields(cases=draft.cases_yaml)
    return DraftedForm("http", fields, [], web)


def _form_from_draft(raw_id: str | None) -> DraftedForm | None:
    """FR-90: the new-assignment form filled with a done draft (`?nacrt=`), as the
    teacher's own typing would; nothing is stored until they save it. None when no
    draft is asked for or it has none to give; 404 for one the viewer may not see
    (D40). Cases the form cannot load stay in the paste box with the reason."""
    if raw_id is None:
        return None
    if not raw_id.isdecimal() or len(raw_id) > 18:
        abort(404)
    staff = current_staff()
    stored = visible_draft(get_conn(), int(raw_id), staff.id, staff.is_admin)
    if stored is None:
        abort(404)
    raw = (stored.outcome or {}).get("draft")
    if raw is None:
        return None
    try:
        draft = Draft.model_validate(raw)
    except ValidationError:
        return None
    settings = get_settings()
    web_languages = names_of_kind(settings, "http")
    is_web = stored.language in web_languages
    stdin_languages = names_of_kind(settings, "stdin")
    fields = AssignmentFields(
        draft.title,
        draft.description_md,
        draft.reference_solution,
        str(draft.time_limit_ms),
        str(draft.memory_limit_mb),
        stored.language
        if is_web or stored.language in stdin_languages
        else stdin_languages[0],
    )
    if is_web:
        return _form_from_web_draft(draft, fields)
    try:
        return DraftedForm("stdin", fields, rows_from_pasted_yaml(draft.cases_yaml))
    except PasteError as e:
        blank = [CaseRow() for _ in range(NEW_FORM_BLANK_ROWS)]
        return DraftedForm("stdin", fields, blank, None, draft.cases_yaml, e.code)


def _default_fields(kind: TestKind) -> AssignmentFields:
    """What a new assignment of this kind starts with."""
    time_limit, memory_limit = _default_limits(kind)
    return AssignmentFields(
        "",
        "",
        "",
        time_limit,
        memory_limit,
        names_of_kind(get_settings(), kind)[0],
    )


def _stored_fields(found: TeacherAssignment) -> AssignmentFields:
    return AssignmentFields(
        title=found.title,
        description=found.description,
        reference_solution=found.reference_solution or "",
        time_limit_ms=str(found.time_limit_ms),
        memory_limit_mb=str(found.memory_limit_mb),
        reference_language=found.reference_language,
        editor_completion=found.editor_completion,
        hints_enabled=found.hints_enabled,
        lesson_date=_date_text(found.lesson_date),
    )


def _blank_rows() -> list[CaseRow]:
    return [CaseRow() for _ in range(NEW_FORM_BLANK_ROWS)]


def _stored_tests(
    found: TeacherAssignment | None, kind: TestKind
) -> tuple[list[CaseRow], WebFields | None]:
    """The stored tests as form fields: rows for stdin, the two fields for web. An
    assignment without tests yet gets blank rows, and None for web (the example)."""
    if found is None or is_empty_test_file(found.test_file):
        return _blank_rows(), None
    if kind == "http":
        return [], fields_from_test_file(found.test_file)
    return rows_from_test_file(found.test_file) or _blank_rows(), None


def _web_is_blank(web: WebFields) -> bool:
    """Nothing written yet: no SQL, and the cases box empty or still the example."""
    return web.database.strip() == "" and web.cases.strip() in (
        "",
        EXAMPLE_CASES.strip(),
    )


def _web_candidate(
    web: WebFields | None, *, may_be_empty: bool
) -> tuple[WebFields, str | None, list[WebProblem]]:
    """The test file of the posted web fields. Nothing written is no tests yet, unless
    `may_be_empty` is off (the assignment is open)."""
    web = web or WebFields()
    upload = request.files.get("database_file")
    if may_be_empty and _web_is_blank(web) and not (upload and upload.filename):
        return web, EMPTY_WEB_FILE, []
    return _web_test_file(web)


def _step_url(assignment_id: int, step: str) -> str:
    return url_for("teacher.edit_step", assignment_id=assignment_id, step=step)


def _after_save(assignment_id: int) -> ResponseReturnValue:
    """Where a save goes: to the step "Nazad" or "Dalje" names, else back to the step
    saved. A post that names no step is an old page's whole form: the text tab."""
    form = request.form
    step = form.get("step")
    if step not in assignment_steps.STEPS:
        return redirect(
            url_for("teacher.assignment_text", assignment_id=assignment_id), 303
        )
    go = form.get("go")
    return redirect(
        _step_url(assignment_id, go if go in assignment_steps.STEPS else str(step)),
        303,
    )


@bp.route("/class/<int:class_id>/assignments/new", methods=["GET", "POST"])
def new_assignment(class_id: int) -> ResponseReturnValue:
    found = _class_or_404(class_id)
    target = FormTarget("new", found.id, found.name, None)
    if request.method == "POST" and "nacrt" in request.form:
        return _create_from_draft(found)
    return _step_page(target, None)


def _create_from_draft(found: TeacherClass) -> ResponseReturnValue:
    """FR-90: "Napravi zadatak iz nacrta" makes the closed assignment from the draft and
    opens its first step. Tests the form cannot load leave the assignment without
    tests, and step 2 opens with them in the paste box and the reason."""
    drafted = _form_from_draft(request.form.get("nacrt"))
    if drafted is None:
        abort(404)
    test_file: str | None = None
    if drafted.kind == "http":
        _, test_file, web_problems = _web_candidate(drafted.web, may_be_empty=False)
        if web_problems:
            test_file = None
    elif drafted.yaml_error is None and not find_problems(drafted.rows):
        test_file = to_test_file(drafted.rows)
    checked, _ = _check_fields(drafted.fields, drafted.kind)
    if checked is None:
        abort(400)
    record = _insert(found.id, checked, test_file or empty_test_file(drafted.kind))
    _log_created(record.id, found.id, drafted.kind, checked)
    if test_file is not None:
        return redirect(_step_url(record.id, assignment_steps.TEXT), 303)
    return redirect(
        url_for(
            "teacher.edit_step",
            assignment_id=record.id,
            step=assignment_steps.SOLUTION,
            nacrt=request.form.get("nacrt"),
        ),
        303,
    )


def _insert(class_id: int, checked: CheckedFields, test_file: str) -> AssignmentRecord:
    record = insert_assignment(
        get_conn(),
        class_id=class_id,
        title=checked.title,
        description=checked.description,
        reference_solution=checked.reference_solution,
        test_file=test_file,
        time_limit_ms=checked.time_limit_ms,
        memory_limit_mb=checked.memory_limit_mb,
        reference_language=checked.reference_language,
        editor_completion=checked.editor_completion,
        hints_enabled=checked.hints_enabled,
        lesson_date=checked.lesson_date,
    )
    get_conn().commit()
    return record


def _log_created(
    assignment_id: int, class_id: int, kind: TestKind, checked: CheckedFields
) -> None:
    log_event(
        logger,
        "assignment_created",
        assignment_id=assignment_id,
        class_id=class_id,
        actor_id=current_staff().id,
        kind=kind,
        editor_completion=checked.editor_completion,
        hints_enabled=checked.hints_enabled,
        lesson_date=_date_text(checked.lesson_date) or None,
    )


def _date_text(day: date | None) -> str:
    """A lesson date as the date input carries it; "" for none."""
    return day.isoformat() if day else ""


def _same_cases(a: str, b: str) -> bool:
    if a == b:
        return True
    try:
        return parse_test_file(a) == parse_test_file(b)
    except ValueError:
        return False


def _edit_target(found: TeacherAssignment, step: str) -> FormTarget:
    return FormTarget(
        "edit",
        found.class_id,
        found.class_name,
        found.id,
        found.title,
        found.reference_language,
        step,
        found,
    )


@bp.route("/assignment/<int:assignment_id>/edit", methods=["GET", "POST"])
def edit_assignment(assignment_id: int) -> ResponseReturnValue:
    """The old address of the form: step 1. A post to it is the whole form of a page
    drawn before the steps existed (it names no step), and saves everything."""
    found = _assignment_or_404(assignment_id)
    if request.method == "GET":
        return redirect(_step_url(found.id, assignment_steps.TEXT), 302)
    return _step_page(_edit_target(found, assignment_steps.TEXT), found)


@bp.route("/assignment/<int:assignment_id>/edit/<step>", methods=["GET", "POST"])
def edit_step(assignment_id: int, step: str) -> ResponseReturnValue:
    if step not in assignment_steps.STEPS:
        abort(404)
    found = _assignment_or_404(assignment_id)
    return _step_page(_edit_target(found, step), found)


def _step_page(
    target: FormTarget, found: TeacherAssignment | None
) -> ResponseReturnValue:
    if request.method == "POST":
        return _save_step(target, found)
    if found is None:
        return _render_form(
            target, kind="stdin", fields=_default_fields("stdin"), rows=_blank_rows()
        )
    kind = stored_kind(found.test_file) or "stdin"
    rows, web = _stored_tests(found, kind)
    yaml_paste, yaml_error = "", None
    drafted = None
    if (
        target.step == assignment_steps.SOLUTION
        and is_empty_test_file(found.test_file)
        and not found.has_submissions
    ):
        drafted = _form_from_draft(request.args.get("nacrt"))
    if drafted is not None:
        web, yaml_paste, yaml_error = (
            drafted.web,
            drafted.yaml_paste,
            drafted.yaml_error,
        )
    return _render_form(
        target,
        kind=kind,
        fields=_stored_fields(found),
        rows=rows,
        web=web,
        tests_locked=found.has_submissions,
        yaml_paste=yaml_paste,
        yaml_error=yaml_error,
    )


def _save_step(
    target: FormTarget, found: TeacherAssignment | None
) -> ResponseReturnValue:
    """Save the fields of the posted step (all of them for a post that names none) and
    go where "Nazad", "Dalje" or the open buttons say (FR-114)."""
    form = request.form
    kind = (
        _posted_kind(form) if found is None else stored_kind(found.test_file) or "stdin"
    )
    steps = _posted_steps(form)
    locked = found is not None and found.has_submissions
    # A page that shows generated proposals instead of the editor posts no tests: they
    # are what is stored, not "no tests".
    tests_posted = (
        assignment_steps.SOLUTION in steps
        and not locked
        and _tests_fields_posted(form, kind)
    )
    stored_rows, stored_web = _stored_tests(found, kind)
    base = _default_fields(kind) if found is None else _stored_fields(found)
    fields = _read_fields(form, base, steps)
    rows = (
        _with_example(read_rows(form), form)
        if tests_posted and kind == "stdin"
        else stored_rows
    )
    web = (_read_web_fields(form) or stored_web) if tests_posted else stored_web
    if tests_posted and kind == "stdin":
        redraw = _redraw(
            replace(target, step=assignment_steps.SOLUTION), kind, fields, rows
        )
        if redraw is not None:
            return redraw

    is_open = found is not None and found.open
    checked, problems = _check_fields(
        fields,
        kind,
        stored=(found.time_limit_ms, found.memory_limit_mb) if found else None,
        stored_language=found.reference_language if found else None,
        keep_lesson_date=found is not None
        and found.open
        and found.lesson_date is not None,
    )
    case_problems: list[CaseProblem] = []
    web_problems: list[WebProblem] = []
    candidate: str | None = None
    if tests_posted and kind == "http":
        web, candidate, web_problems = _web_candidate(web, may_be_empty=not is_open)
    elif tests_posted:
        case_problems = find_problems(rows)
        if not is_open:
            # No test yet is fine while the assignment is closed; the checklist
            # of step 3 keeps it from being opened that way.
            case_problems = [p for p in case_problems if p.code != "no_cases"]
        if not case_problems:
            candidate = to_test_file(rows)
    effective = candidate or (found.test_file if found else empty_test_file(kind))
    go = form.get("go")
    if go == "open" and checked is not None:
        problems += _not_ready_problems(checked.description, effective)
    if checked is None or problems or case_problems or web_problems:
        return _render_form(
            _error_target(target, problems, bool(case_problems or web_problems)),
            kind=kind,
            fields=fields,
            rows=rows,
            web=web,
            web_problems=web_problems,
            tests_locked=locked,
            problems=problems,
            case_problems=case_problems,
            status=400,
        )

    if found is None:
        record = _insert(target.cls_id, checked, candidate or empty_test_file(kind))
        _log_created(record.id, target.cls_id, kind, checked)
        return _after_save(record.id)
    return _update_stored(target, found, kind, checked, candidate, go)


# The first test a teacher writes in step 2, as the "Primer ulaza" and "Očekivani izlaz"
# fields of the solution card (FR-114). It is a visible test like any other.
EXAMPLE_TEST_NAME = "Primer"


def _with_example(rows: list[CaseRow], form: MultiDict[str, str]) -> list[CaseRow]:
    """The posted example as the one test, when no row of the editor was filled in and
    the example has an expected output. Without one it is not a test yet."""
    if any(not row.is_blank() for row in rows):
        return rows
    expected = form.get("example_output", "").replace("\r\n", "\n")
    if expected.strip() == "":
        return rows
    return [
        CaseRow(
            name=EXAMPLE_TEST_NAME,
            hidden=False,
            input=form.get("example_input", "").replace("\r\n", "\n"),
            expected_output=expected,
        )
    ]


# --- saving as the teacher types (FR-114) -----------------------------------------------

# Which form field and which element a problem code of the fields belongs to. In order:
# "reference_language" must come before "reference_".
_PROBLEM_FIELDS = (
    ("title_", "title"),
    ("description_", "description"),
    ("lesson_date_", "lesson_date"),
    ("reference_language", "reference_language"),
    ("reference_", "reference_solution"),
    ("time_", "time_limit_ms"),
    ("memory_", "memory_limit_mb"),
)
_CHECKBOX_FIELDS = ("editor_completion", "hints_enabled")


def _field_of_problem(code: str) -> str | None:
    for prefix, name in _PROBLEM_FIELDS:
        if code.startswith(prefix):
            return name
    return None


def _autosave_form(
    form: MultiDict[str, str], base: AssignmentFields
) -> MultiDict[str, str]:
    """The posted fields with the unticked boxes that were not posted filled in from
    what is stored: autosave sends only what changed, and a checkbox that is not in
    the post is "not sent", not "off" (the full form's reading)."""
    posted = MultiDict(form)
    for name in _CHECKBOX_FIELDS:
        if name not in posted:
            posted[name] = "1" if getattr(base, name) else "0"
    return posted


@dataclass(frozen=True)
class AutosaveTests:
    """What the post says about the tests: a new test file, or why it cannot be one."""

    candidate: str | None = None
    case_problems: list[CaseProblem] = field(default_factory=list)
    web_problems: list[WebProblem] = field(default_factory=list)


def _autosave_tests(
    form: MultiDict[str, str], found: TeacherAssignment, kind: TestKind
) -> AutosaveTests:
    """The tests of an autosave post. Rows and the two web fields are a unit: the page
    sends all of them when one changed. Nothing is read when the tests are locked."""
    if found.has_submissions:
        return AutosaveTests()
    if kind == "http":
        if "database_sql" not in form and "cases_yaml" not in form:
            return AutosaveTests()
        _, candidate, web_problems = _web_candidate(
            _read_web_fields(form), may_be_empty=not found.open
        )
        return AutosaveTests(candidate, [], web_problems)
    if "case_count" not in form and "example_output" not in form:
        return AutosaveTests()
    rows = _with_example(read_rows(form), form)
    problems = find_problems(rows)
    if not found.open:
        problems = [p for p in problems if p.code != "no_cases"]
    if problems:
        return AutosaveTests(None, problems)
    return AutosaveTests(to_test_file(rows))


@bp.post("/assignment/<int:assignment_id>/edit/<step>/autosave")
def autosave_step(assignment_id: int, step: str) -> ResponseReturnValue:
    """Save the fields the step's page sends as the teacher types (FR-114). A field that
    does not validate is left as stored and named in the answer; the others are saved.
    The answer is a small HTML fragment for the page's script (_autosave_result.html)."""
    if step not in assignment_steps.STEPS:
        abort(404)
    found = _assignment_or_404(assignment_id)
    form = request.form
    kind = stored_kind(found.test_file) or "stdin"
    base = _stored_fields(found)
    fields = _read_fields(
        _autosave_form(form, base), base, frozenset(assignment_steps.STEPS)
    )

    def check(typed: AssignmentFields) -> tuple[CheckedFields | None, list[str]]:
        return _check_fields(
            typed,
            kind,
            stored=(found.time_limit_ms, found.memory_limit_mb),
            stored_language=found.reference_language,
            keep_lesson_date=found.open and found.lesson_date is not None,
        )

    checked, problems = check(fields)
    if checked is None:
        # Keep every field that is fine; a bad one stays as it is stored.
        for code in problems:
            name = _field_of_problem(code)
            if name is not None:
                fields = replace(fields, **{name: getattr(base, name)})
        checked, _ = check(fields)
    tests = _autosave_tests(form, found, kind)
    changed_tests = tests.candidate is not None and not _same_cases(
        tests.candidate, found.test_file
    )
    if checked is None:
        return _autosave_answer(found, step, kind, problems, tests, saved=False)
    if fields == base and not changed_tests:
        return _autosave_answer(found, step, kind, problems, tests, saved=True)
    saved = update_assignment(
        get_conn(),
        found.id,
        title=checked.title,
        description=checked.description,
        reference_solution=checked.reference_solution,
        time_limit_ms=checked.time_limit_ms,
        memory_limit_mb=checked.memory_limit_mb,
        test_file=tests.candidate if changed_tests else None,
        reference_language=checked.reference_language,
        editor_completion=checked.editor_completion,
        hints_enabled=checked.hints_enabled,
        lesson_date=checked.lesson_date,
    )
    if saved is None:
        get_conn().rollback()
        return _autosave_answer(
            found,
            step,
            kind,
            ["tests_locked_meanwhile"],
            tests,
            saved=False,
            status=409,
        )
    get_conn().commit()
    log_event(
        logger,
        "assignment_edited",
        assignment_id=found.id,
        actor_id=current_staff().id,
        test_file_changed=changed_tests,
        editor_completion=checked.editor_completion,
        hints_enabled=checked.hints_enabled,
        lesson_date=_date_text(saved.lesson_date) or None,
        lesson_date_changed=saved.lesson_date != saved.previous_lesson_date,
    )
    return _autosave_answer(
        found,
        step,
        kind,
        problems,
        tests,
        saved=True,
        # The check restarts when what it runs changed.
        check_moved=changed_tests
        or checked.reference_solution != found.reference_solution
        or checked.reference_language != found.reference_language
        or checked.time_limit_ms != found.time_limit_ms
        or checked.memory_limit_mb != found.memory_limit_mb,
        example_made=changed_tests and not stored_cases(found.test_file),
    )


def _autosave_answer(
    found: TeacherAssignment,
    step: str,
    kind: TestKind,
    problems: list[str],
    tests: AutosaveTests,
    *,
    saved: bool,
    check_moved: bool = False,
    example_made: bool = False,
    status: int = 200,
) -> ResponseReturnValue:
    by_row: dict[int, list[str]] = {}
    for p in tests.case_problems:
        if p.row is not None:
            by_row.setdefault(p.row, []).append(p.code)
    return (
        render_template(
            "_autosave_result.html",
            saved=saved,
            check_moved=check_moved,
            example_made=example_made,
            problems=problems,
            web_problems=tests.web_problems,
            case_problems=[p.code for p in tests.case_problems if p.row is None],
            row_problems=by_row,
            languages=_reference_choices(_edit_target(found, step), kind),
            **_limit_context(),
        ),
        status,
        {"Cache-Control": "no-store"},
    )


def _limit_context() -> dict[str, object]:
    """The numbers the texts of _form_problems.html name."""
    max_time_ms, max_memory_mb = _limit_maxima()
    min_time_ms, min_memory_mb = _limit_minima()
    return {
        "max_time_ms": max_time_ms,
        "max_memory_mb": max_memory_mb,
        "min_time_ms": min_time_ms,
        "min_memory_mb": min_memory_mb,
        "max_sql_chars_text": f"{DATABASE_MAX_LENGTH:,}".replace(",", "."),
        "max_test_file_kb": MAX_TEST_FILE_BYTES // 1024,
    }


def _error_target(
    target: FormTarget, problems: list[str], test_problems: bool
) -> FormTarget:
    """The step to draw a refused save on: the one posted. A whole form of an old page
    names none, so it goes to the first step with an error."""
    if request.form.get("step") in assignment_steps.STEPS:
        return target
    steps = {code: _step_of_problem(code) for code in problems}
    if assignment_steps.TEXT in steps.values():
        return replace(target, step=assignment_steps.TEXT)
    if test_problems or assignment_steps.SOLUTION in steps.values():
        return replace(target, step=assignment_steps.SOLUTION)
    return replace(target, step=assignment_steps.SETTINGS)


def _step_of_problem(code: str) -> str:
    if code.startswith(("title_", "description_", "lesson_date_")):
        return assignment_steps.TEXT
    if code.startswith("reference_"):
        return assignment_steps.SOLUTION
    return assignment_steps.SETTINGS


def _not_ready_problems(description: str, test_file: str) -> list[str]:
    """Why the assignment cannot be opened yet: the two items of the checklist that
    block (a failing solution does not, FR-82)."""
    problems = []
    if description.strip() == "":
        problems.append("open_no_text")
    if not stored_cases(test_file):
        problems.append("open_no_tests")
    return problems


def _tests_fields_posted(form: MultiDict[str, str], kind: TestKind) -> bool:
    names = (
        ("database_sql", "cases_yaml")
        if kind == "http"
        else ("case_count", "example_output")
    )
    return any(name in form for name in names)


def _redraw(
    target: FormTarget, kind: TestKind, fields: AssignmentFields, rows: list[CaseRow]
) -> ResponseReturnValue | None:
    """The buttons that only redraw step 2: "Učitaj u testove", "Dodaj test", "Ukloni"."""
    pasted = _load_yaml_redraw(target, kind, fields, rows)
    if pasted is not None:
        return pasted
    redrawn = _row_action(request.form, rows)
    if redrawn is None:
        return None
    return _render_form(
        target,
        kind=kind,
        fields=fields,
        rows=redrawn,
        notice=_redraw_notice(request.form, rows, redrawn),
    )


def _update_stored(
    target: FormTarget,
    found: TeacherAssignment,
    kind: TestKind,
    checked: CheckedFields,
    candidate: str | None,
    go: str | None,
) -> ResponseReturnValue:
    # Only a real change counts, so saving a typo fix in the title does not trip the
    # lock if a submission arrived while the page was open.
    new_test_file = None
    if candidate is not None and not _same_cases(candidate, found.test_file):
        new_test_file = candidate

    saved = update_assignment(
        get_conn(),
        found.id,
        title=checked.title,
        description=checked.description,
        reference_solution=checked.reference_solution,
        time_limit_ms=checked.time_limit_ms,
        memory_limit_mb=checked.memory_limit_mb,
        test_file=new_test_file,
        reference_language=checked.reference_language,
        editor_completion=checked.editor_completion,
        hints_enabled=checked.hints_enabled,
        lesson_date=checked.lesson_date,
    )
    if saved is None:
        get_conn().rollback()
        rows, web = _stored_tests(found, kind)
        return _render_form(
            target,
            kind=kind,
            fields=_stored_fields(found),
            rows=rows,
            web=web,
            tests_locked=True,
            problems=["tests_locked_meanwhile"],
            status=409,
        )
    get_conn().commit()
    log_event(
        logger,
        "assignment_edited",
        assignment_id=found.id,
        actor_id=current_staff().id,
        test_file_changed=new_test_file is not None,
        editor_completion=checked.editor_completion,
        hints_enabled=checked.hints_enabled,
        lesson_date=_date_text(saved.lesson_date) or None,
        lesson_date_changed=saved.lesson_date != saved.previous_lesson_date,
    )
    if go in ("open", "done"):
        return _finish_step_three(found.id, go == "open")
    return _after_save(found.id)


def _finish_step_three(assignment_id: int, is_open: bool) -> ResponseReturnValue:
    """ "Otvori za učenike" or "Ostavi zatvoren": both end on the assignment page."""
    if is_open:
        today = school_today(get_settings())
        if not set_assignment_open(get_conn(), assignment_id, True, today):
            get_conn().rollback()
            return redirect(
                _assignment_tab_url(
                    assignment_id, DEFAULT_ASSIGNMENT_TAB, "arhiviran-ne-otvara"
                ),
                303,
            )
        get_conn().commit()
        log_event(
            logger,
            "assignment_opened",
            assignment_id=assignment_id,
            actor_id=current_staff().id,
        )
    return redirect(
        url_for("teacher.view_assignment", assignment_id=assignment_id), 303
    )


# The tabs of the assignment page (FR-107) and the endpoint each one is.
ASSIGNMENT_TAB_ENDPOINTS = {
    "uzivo": "teacher.view_assignment",
    "tekst": "teacher.assignment_text",
    "submissions": "teacher.list_assignment_submissions",
    "hints": "teacher.list_assignment_hints",
}
DEFAULT_ASSIGNMENT_TAB = "uzivo"


def _assignment_tab_url(
    assignment_id: int, tab: str, promena: str | None = None
) -> str:
    """The URL of one tab; an unknown name (a forged form field) is the default tab."""
    endpoint = ASSIGNMENT_TAB_ENDPOINTS.get(
        tab, ASSIGNMENT_TAB_ENDPOINTS[DEFAULT_ASSIGNMENT_TAB]
    )
    return url_for(endpoint, assignment_id=assignment_id, promena=promena)


@bp.post("/assignment/<int:assignment_id>/open")
def set_open(assignment_id: int) -> ResponseReturnValue:
    found = _assignment_or_404(assignment_id)
    is_open = request.form.get("open") == "1"
    # Poništi on the notice after a close (FR-107): it reopens, logged as an undo.
    is_undo = is_open and request.form.get("ponisti") == "1"
    tab = request.form.get("tab", DEFAULT_ASSIGNMENT_TAB)
    # FR-39: an archived assignment stays closed until restored. The page offers no
    # open button then; set_assignment_open and a table constraint refuse it too. A
    # stale page or a second tab still gets here: the page says why nothing happened.
    # FR-114: an assignment still without tests cannot be judged, so it stays closed.
    if is_open and not stored_cases(found.test_file):
        return redirect(_assignment_tab_url(found.id, tab, "bez-testova"), 303)
    today = school_today(get_settings())
    if not set_assignment_open(get_conn(), found.id, is_open, today):
        get_conn().rollback()
        return redirect(_assignment_tab_url(found.id, tab, "arhiviran-ne-otvara"), 303)
    get_conn().commit()
    if is_undo:
        event = "assignment_close_undone"
    else:
        event = "assignment_opened" if is_open else "assignment_closed"
    log_event(logger, event, assignment_id=found.id, actor_id=current_staff().id)
    return redirect(
        _assignment_tab_url(found.id, tab, None if is_open else "zatvoren"), 303
    )


# The flag after an archive or restore redirect, so the page can confirm what happened.
ASSIGNMENT_CHANGES = {
    "arhiviran": "archived",
    "vracen": "restored",
    "arhiviran-ne-otvara": "open_refused",
    "bez-testova": "no_tests",
    "zatvoren": "closed",
}


@bp.post("/assignment/<int:assignment_id>/archive")
def archive_assignment(assignment_id: int) -> ResponseReturnValue:
    """FR-39: archive (and close) an assignment, after a confirmation (FR-40)."""
    found = _assignment_or_404(assignment_id)
    back_url = url_for("teacher.assignment_text", assignment_id=found.id)
    if not is_confirmed():
        return render_template(
            "confirm.html",
            action="archive_assignment",
            assignment=found,
            post_url=url_for("teacher.archive_assignment", assignment_id=found.id),
            fields={},
            back_url=back_url,
        )
    return _set_archived(found, archived=True)


@bp.post("/assignment/<int:assignment_id>/restore")
def restore_assignment(assignment_id: int) -> ResponseReturnValue:
    """FR-39: bring an archived assignment back, still closed. No confirmation."""
    return _set_archived(_assignment_or_404(assignment_id), archived=False)


def _set_archived(found: TeacherAssignment, archived: bool) -> ResponseReturnValue:
    staff = current_staff()
    changed = set_assignment_archived(
        get_conn(), found.id, archived, staff.id, staff.is_admin
    )
    if not changed:
        # Already in that state (a second tab, a repeated post). Access was checked by
        # _assignment_or_404, so this is a no-op: no event, no success message.
        get_conn().rollback()
        return redirect(url_for("teacher.assignment_text", assignment_id=found.id), 303)
    get_conn().commit()
    log_event(
        logger,
        "assignment_archived" if archived else "assignment_restored",
        assignment_id=found.id,
        class_id=found.class_id,
        actor_id=staff.id,
    )
    flag = "arhiviran" if archived else "vracen"
    return redirect(
        url_for("teacher.assignment_text", assignment_id=found.id, promena=flag), 303
    )


@bp.route("/assignment/<int:assignment_id>/copy", methods=["GET", "POST"])
def copy_assignment_to_class(assignment_id: int) -> ResponseReturnValue:
    source = _assignment_or_404(assignment_id)
    staff = current_staff()
    classes = list_classes(get_conn(), staff.id, staff.is_admin)
    if request.method == "GET":
        return render_template(
            "teacher_copy.html",
            assignment=source,
            classes=classes,
            target_id=source.class_id,
        )

    # The target is picked from the teacher's own classes on the server, so a
    # hand-posted id of someone else's class is refused like a missing one.
    class_text = request.form.get("class_id", "")
    target = next((c for c in classes if str(c.id) == class_text), None)
    if target is None:
        abort(404)
    copy_id = copy_assignment(get_conn(), source.id, target.id)
    if copy_id is None:
        get_conn().rollback()
        abort(404)
    get_conn().commit()
    log_event(
        logger,
        "assignment_copied",
        source_assignment_id=source.id,
        assignment_id=copy_id,
        class_id=target.id,
        actor_id=staff.id,
    )
    return redirect(
        url_for("teacher.edit_step", assignment_id=copy_id, step=assignment_steps.TEXT),
        303,
    )


# --- statistics (FR-24, FR-26) ---------------------------------------------------------


def _lesson_text(lesson_date: date | None) -> str | None:
    """The head's lesson date: "danas, 18. 12." for today, else the date (with the year
    when it is not this one)."""
    if lesson_date is None:
        return None
    today = school_today(get_settings())
    short = f"{lesson_date.day}. {lesson_date.month}."
    if lesson_date == today:
        return tr("danas, %(date)s", date=short)
    if lesson_date.year == today.year:
        return short
    return f"{short} {lesson_date.year}."


def _head_context(found: TeacherAssignment, tab: str) -> dict[str, object]:
    """What _assignment_head.html needs, the same on every tab of the page."""
    cases = stored_cases(found.test_file)
    return {
        "assignment": found,
        "tab": tab,
        "changed": ASSIGNMENT_CHANGES.get(request.args.get("promena", "")),
        "case_count": len(cases),
        "hidden_count": sum(1 for c in cases if c.hidden),
        "lesson_text": _lesson_text(found.lesson_date),
    }


@bp.get("/assignment/<int:assignment_id>")
def view_assignment(assignment_id: int) -> ResponseReturnValue:
    """Tab Uživo (FR-107): the stat strip, the students and "Gde razred zapinje" (all
    refreshed by `assignment_live`)."""
    found = _assignment_or_404(assignment_id)
    settings = get_settings()
    chosen = request.args.get("osvezavanje")
    refresh = _napredak_refresh(settings, chosen)
    response = make_response(
        render_template(
            "teacher_assignment.html",
            **_head_context(found, "uzivo"),
            **_live_context(found, refresh),
        )
    )
    return _remember_refresh(response, chosen, refresh)


def _live_context(found: TeacherAssignment, refresh: int) -> dict[str, object]:
    """What _assignment_live.html needs, for the page and for its refresh."""
    progress = get_student_progress(get_conn(), found.id, found.class_id)
    return {
        "live": build_live(
            progress,
            chosen_filter(request.args.get("ucenici")),
            datetime.now(UTC),
        ),
        "stuck": get_where_stuck(
            get_conn(),
            found.id,
            found.class_id,
            found.test_file,
            chosen_mode(request.args.get("zapinje")),
            get_settings().llm.budget_timezone,
        ),
        "refresh": refresh,
        "now_epoch": int(time.time()),
    }


@bp.get("/assignment/<int:assignment_id>/uzivo")
def assignment_live(assignment_id: int) -> ResponseReturnValue:
    """FR-107: the strip and the student list alone, for the page's refresh. 404 for
    another teacher's assignment like the page (D40)."""
    found = _assignment_or_404(assignment_id)
    response = make_response(
        render_template(
            "_assignment_live.html",
            assignment=found,
            **_live_context(found, _napredak_refresh(get_settings(), None)),
            oob=True,
        )
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.get("/assignment/<int:assignment_id>/tekst")
def assignment_text(assignment_id: int) -> ResponseReturnValue:
    """Tab Tekst i testovi (FR-107): the text, the reference check, the tests, the archive."""
    found = _assignment_or_404(assignment_id)
    return render_template(
        "teacher_assignment_text.html",
        **_head_context(found, "tekst"),
        cases=stored_cases(found.test_file),
        check=_reference_check_view(found),
        check_poll_url=url_for("teacher.reference_check_panel", assignment_id=found.id),
    )


@dataclass(frozen=True)
class CheckedCaseView:
    """One case the reference solution did not pass, for the teacher (FR-82).

    Hidden cases included: the teacher wrote them (D39 is about students).
    """

    name: str
    hidden: bool
    outcome: str
    expected_output: str | None
    output: str | None
    # The stored output was trimmed; a web answer line cut that way cannot be parsed.
    output_cut: bool
    is_web: bool
    error: str | None
    web: WebCaseView | None


@dataclass(frozen=True)
class ReferenceCheckView:
    """What the T-4 panel draws. `waiting` is whether the fragment keeps polling."""

    status: str
    waiting: bool
    slow: bool
    # Too old to keep polling: the panel says a reload is needed.
    stopped: bool
    total: int
    problems: list[CheckedCaseView]


def _reference_check_view(found: TeacherAssignment) -> ReferenceCheckView | None:
    """None when the assignment has no check: no reference solution, or one saved
    before checks existed (it gets one at its next save)."""
    check = get_reference_check(get_conn(), found.id)
    if check is None:
        return None
    age = (datetime.now(UTC) - check.created_at).total_seconds()
    state = page_state(check.status, age, "none", hint_shown=False)
    return ReferenceCheckView(
        status=check.status,
        waiting=state.waiting,
        slow=state.slow,
        stopped=state.stopped,
        total=len(check.results),
        problems=_checked_case_views(found, check),
    )


def _checked_case_views(
    found: TeacherAssignment, check: ReferenceCheck
) -> list[CheckedCaseView]:
    cases = cases_by_name(found.test_file)
    max_chars = get_settings().submissions.result_output_max_chars
    views = []
    for result in check.results:
        if result.outcome == "passed":
            continue
        case = cases.get(result.name)
        web = (
            web_case_view(case, result.outcome, result.output, max_chars)
            if isinstance(case, HttpCase)
            and result.outcome in ("failed", "correct_mle")
            and not result.output_cut
            else None
        )
        views.append(
            CheckedCaseView(
                name=result.name,
                hidden=result.hidden,
                outcome=result.outcome,
                expected_output=case.expected_output
                if isinstance(case, Case)
                else None,
                output=None if web else result.output,
                output_cut=result.output_cut,
                is_web=isinstance(case, HttpCase),
                error=clean_error_message(result.stderr_tail)
                if result.stderr_tail
                else None,
                web=web,
            )
        )
    return views


@bp.get("/assignment/<int:assignment_id>/reference-check")
def reference_check_panel(assignment_id: int) -> ResponseReturnValue:
    """The panel alone, which the waiting panel swaps itself for every few seconds.
    A finished panel carries no hx- attribute, so the polling stops by itself."""
    found = _assignment_or_404(assignment_id)
    check = _reference_check_view(found)
    if check is None:
        # A save in another tab replaced the check: the waiting panel reloads the page.
        if request.headers.get("HX-Request"):
            return "", 200, {"HX-Refresh": "true"}
        abort(404)
    return render_template(
        "_reference_check.html",
        check=check,
        check_poll_url=url_for("teacher.reference_check_panel", assignment_id=found.id),
    )


@dataclass(frozen=True)
class ExampleLineView:
    """What step 2 says under the solution about the example, the first visible test
    (FR-114). `state`: "none" (nothing to say yet), "waiting", "passes", "wrong",
    "compile", "crash", "failed" (the check itself failed) or "stopped" (waited too
    long). Web assignments get "none": their tests are requests, not an example."""

    state: str
    expected: str = ""
    output: str = ""
    error: str = ""
    # The fragment keeps polling while this is set.
    waiting: bool = False


def _first_visible_case(found: TeacherAssignment) -> Case | None:
    for case in stored_cases(found.test_file):
        if isinstance(case, Case) and not case.hidden:
            return case
    return None


def _reference_example_view(found: TeacherAssignment) -> ExampleLineView:
    """The verdict of the reference check on the first visible test."""
    example = _first_visible_case(found)
    check = get_reference_check(get_conn(), found.id)
    if example is None or check is None:
        return ExampleLineView("none")
    age = (datetime.now(UTC) - check.created_at).total_seconds()
    state = page_state(check.status, age, "none", hint_shown=False)
    if state.waiting:
        return ExampleLineView("waiting", waiting=True)
    if state.stopped:
        return ExampleLineView("stopped")
    if check.status == "failed":
        return ExampleLineView("failed")
    result = next((r for r in check.results if r.name == example.name), None)
    if result is None:
        return ExampleLineView("none")
    max_chars = get_settings().submissions.result_output_max_chars
    expected = example.expected_output.strip()
    output = (result.output or "").strip()
    if result.outcome == "passed":
        return ExampleLineView("passes", expected=expected[:max_chars])
    if result.outcome == "failed":
        return ExampleLineView(
            "wrong", expected=expected[:max_chars], output=output[:max_chars]
        )
    error = clean_error_message(result.stderr_tail) if result.stderr_tail else ""
    return ExampleLineView(
        "compile" if result.outcome == "compile_error" else "crash", error=error
    )


@bp.get("/assignment/<int:assignment_id>/reference-example")
def reference_example(assignment_id: int) -> ResponseReturnValue:
    """The example line alone: what the page fetches after a save, and what the waiting
    line swaps itself for. A finished line carries no hx- attribute, so the polling
    stops at the result."""
    found = _assignment_or_404(assignment_id)
    return (
        render_template(
            "_reference_example.html",
            example=_reference_example_view(found),
            example_url=url_for("teacher.reference_example", assignment_id=found.id),
        ),
        200,
        {"Cache-Control": "no-store"},
    )


# --- tests from the teacher's solution (FR-116, ticket 176) ------------------------------


def _ai_tests_context(
    found: TeacherAssignment, example: ExampleLineView
) -> dict[str, object]:
    """What step 2 of a stdin assignment needs for "Generiši testove": the panel, its
    urls and the wording code of the last action (`?ai=`)."""
    panel = tests_panel(
        get_conn(),
        get_settings(),
        found.id,
        has_solution=(found.reference_solution or "").strip() != "",
        example_state=example.state,
    )
    base = found.id
    return {
        "ai_tests": panel,
        "ai_generate_url": url_for("teacher.generate_tests", assignment_id=base),
        "ai_save_url": url_for("teacher.save_existing_tests", assignment_id=base),
        "ai_poll_url": url_for("teacher.tests_ai_panel", assignment_id=base),
        "solution_lines": len((found.reference_solution or "").splitlines()),
    }


def _stdin_assignment_or_404(assignment_id: int) -> TeacherAssignment:
    found = _assignment_or_404(assignment_id)
    if stored_kind(found.test_file) == "http":
        abort(404)
    return found


def _back_to_tests(
    assignment_id: int, notice: str | None = None
) -> ResponseReturnValue:
    url = _step_url(assignment_id, assignment_steps.SOLUTION)
    return redirect(f"{url}?ai={notice}" if notice else url, 303)


def _posted_choice(name: str, offered: list[int]) -> int:
    """A count the card offers, from the post; anything else is a hand-made request."""
    try:
        value = int(request.form.get(name, ""))
    except ValueError:
        abort(400)
    if value not in offered:
        abort(400)
    return value


@bp.post("/assignment/<int:assignment_id>/tests-ai/generate")
def generate_tests(assignment_id: int) -> ResponseReturnValue:
    """ "Generiši testove", "Predloži još", "Pokušaj ponovo" and "Predloži nove testove":
    queue a run of the tests action from what is stored. A new run closes the proposals
    of the earlier ones."""
    found = _stdin_assignment_or_404(assignment_id)
    settings = get_settings()
    count = _posted_choice("count", settings.assignment_ai.test_counts)
    visible = _posted_choice("visible", settings.assignment_ai.visible_counts)
    edge_cases = request.form.get("edge_cases") == "1"
    card = generate_card(
        get_conn(),
        settings,
        found.id,
        has_solution=(found.reference_solution or "").strip() != "",
        example_state=_reference_example_view(found).state,
    )
    if card.blocked is not None:
        return _back_to_tests(found.id, f"blocked-{card.blocked}")
    try:
        queue_ai_run(
            get_conn(),
            found.id,
            current_staff().id,
            "tests",
            tests_request(
                title=found.title,
                description=found.description,
                language=found.reference_language,
                time_limit_ms=found.time_limit_ms,
                memory_limit_mb=found.memory_limit_mb,
                reference_solution=found.reference_solution or "",
                test_file=found.test_file,
                count=count,
                visible=visible,
                edge_cases=edge_cases,
            ),
            settings=settings,
        )
    except AiRunRefused as refused:
        get_conn().rollback()
        return _back_to_tests(found.id, f"blocked-{refused.reason}")
    close_open_runs(get_conn(), found.id, "tests")
    get_conn().commit()
    return _back_to_tests(found.id)


def _open_tests_run(found: TeacherAssignment, run_id: int) -> StoredAiRun:
    """The ended, unclosed "tests" run of this assignment, else 404."""
    run = get_ai_run(get_conn(), run_id)
    if (
        run is None
        or run.assignment_id != found.id
        or run.action != "tests"
        or run.closed_at is not None
        or run.status not in ("done", "failed")
    ):
        abort(404)
    return run


@bp.get("/assignment/<int:assignment_id>/tests-ai/panel")
def tests_ai_panel(assignment_id: int) -> ResponseReturnValue:
    """The waiting box alone, which it swaps itself for every few seconds. When the run
    has ended the answer tells htmx to load the page again, which then shows the
    proposals or the failure; that stops the polling."""
    found = _stdin_assignment_or_404(assignment_id)
    panel = tests_panel(
        get_conn(),
        get_settings(),
        found.id,
        has_solution=True,
        example_state="passes",
    )
    if not panel.waiting:
        return "", 200, {"HX-Refresh": "true"}
    return (
        render_template(
            "_tests_generating.html",
            ai_tests=panel,
            ai_poll_url=url_for("teacher.tests_ai_panel", assignment_id=found.id),
        ),
        200,
        {"Cache-Control": "no-store"},
    )


def _posted_text(name: str, fallback: str) -> str:
    return request.form.get(name, fallback).replace("\r\n", "\n")


@bp.post("/assignment/<int:assignment_id>/tests-ai/<int:run_id>/add")
def add_tests(assignment_id: int, run_id: int) -> ResponseReturnValue:
    """ "Dodaj N izabranih testova": append the chosen proposals to the stored tests
    through the same checks as a save by hand, queue the solution's check (FR-82) and
    close the run's proposals. A failed proposal cannot be added."""
    found = _stdin_assignment_or_404(assignment_id)
    run = _open_tests_run(found, run_id)
    stored = (run.result or {}).get("proposals", [])
    picks: list[Pick] = []
    for raw in request.form.getlist("pick"):
        if not raw.isdigit():
            abort(400)
        index = int(raw)
        proposal = stored[index] if index < len(stored) else None
        picks.append(
            Pick(
                index=index,
                input=_posted_text(
                    f"input-{index}", proposal["input"] if proposal else ""
                ).removesuffix("\n"),
                expected_output=_posted_text(
                    f"expected-{index}", (proposal or {}).get("expected_output") or ""
                ).removesuffix("\n"),
                hidden=f"visible-{index}" not in request.form,
            )
        )
    outcome: dict[str, Any] = {}

    def build(stored_file: str) -> str | None:
        outcome["before"] = stored_file
        added = add_picked(stored_file, run, picks)
        outcome["added"] = added
        return added.test_file

    changed = change_tests(get_conn(), found.id, build)
    if not changed:
        get_conn().rollback()
        problem = outcome["added"].problem if "added" in outcome else "stale"
        if problem == "failed_proposal":
            abort(400)
        return _back_to_tests(found.id, f"add-{problem}")
    close_run(get_conn(), run.id)
    after = step_fields(get_conn(), found.id, SOLUTION_STEP)
    change_id = record_ai_change(
        get_conn(),
        assignment_id=found.id,
        run_id=run.id,
        step=SOLUTION_STEP,
        action=TESTS_ADDED,
        before={**after, "test_file": outcome["before"]},
        after=after,
        teacher_id=current_staff().id,
    )
    get_conn().commit()
    log_event(
        logger,
        "ai_tests_added",
        assignment_id=found.id,
        actor_id=current_staff().id,
        run_id=run.id,
        added=len(picks),
        added_visible=sum(1 for pick in picks if not pick.hidden),
    )
    return _back_to_tests(found.id, f"added-{len(picks)}-{change_id}")


@bp.post("/assignment/<int:assignment_id>/tests-ai/<int:run_id>/dismiss")
def dismiss_tests(assignment_id: int, run_id: int) -> ResponseReturnValue:
    """ "Odbaci predloge": close the run's proposals; nothing changes in the tests."""
    found = _stdin_assignment_or_404(assignment_id)
    run = _open_tests_run(found, run_id)
    close_run(get_conn(), run.id)
    get_conn().commit()
    log_event(
        logger,
        "ai_tests_dismissed",
        assignment_id=found.id,
        actor_id=current_staff().id,
        run_id=run.id,
    )
    return _back_to_tests(found.id, "dismissed")


@bp.post("/assignment/<int:assignment_id>/ai-changes/<int:change_id>/undo")
def undo_ai_change(assignment_id: int, change_id: int) -> ResponseReturnValue:
    """ "Poništi" (FR-118): put the step back as it was before an accepted AI change.
    When the step was edited since, or later AI changes sit on it, those are lost too,
    so the first post shows what will be lost and asks (confirm.html)."""
    found = _assignment_or_404(assignment_id)
    change = get_change(get_conn(), found.id, change_id)
    if change is None:
        abort(404)
    back_url = _step_url(found.id, change.step)
    if change.undone:
        return redirect(back_url, 303)
    plan = undo_plan(get_conn(), change)
    if plan.needs_confirmation and not is_confirmed():
        return render_template(
            "confirm.html",
            action="undo_ai_change",
            assignment=found,
            plan=plan,
            post_url=url_for(
                "teacher.undo_ai_change", assignment_id=found.id, change_id=change.id
            ),
            fields={},
            back_url=back_url,
        )
    undo_change(get_conn(), change)
    get_conn().commit()
    log_event(
        logger,
        "assignment_ai_change_undone",
        assignment_id=found.id,
        change_id=change.id,
        teacher_id=current_staff().id,
    )
    return redirect(f"{back_url}?ai=undone", 303)


@bp.post("/assignment/<int:assignment_id>/tests-ai/save")
def save_existing_tests(assignment_id: int) -> ResponseReturnValue:
    """ "Sačuvaj testove" of an assignment with submissions (AF-edit): switched-off tests
    leave the test file, the others get their visibility, and the solution is run on
    every test again (FR-82). Old submissions keep their results."""
    found = _stdin_assignment_or_404(assignment_id)
    form = request.form
    choices: list[ExistingChoice] = []
    index = 0
    while f"name-{index}" in form and index < MAX_CASES_PER_TEST_FILE:
        choices.append(
            ExistingChoice(
                name=form[f"name-{index}"],
                keep=f"keep-{index}" in form,
                hidden=f"visible-{index}" not in form,
            )
        )
        index += 1
    new_file: dict[str, str | None] = {}

    def build(stored_file: str) -> str | None:
        new_file["after"] = apply_choices(stored_file, choices)
        return new_file["after"]

    if not change_tests(get_conn(), found.id, build):
        get_conn().rollback()
        return _back_to_tests(found.id, "save-invalid")
    get_conn().commit()
    log_event(
        logger,
        "assignment_tests_saved",
        assignment_id=found.id,
        actor_id=current_staff().id,
        kept=sum(1 for choice in choices if choice.keep),
        switched_off=sum(1 for choice in choices if not choice.keep),
    )
    return _back_to_tests(found.id, "saved")


# --- all submissions of an assignment (FR-45) -------------------------------------------


@bp.get("/assignment/<int:assignment_id>/submissions")
def list_assignment_submissions(assignment_id: int) -> ResponseReturnValue:
    found = _assignment_or_404(assignment_id)
    conn = get_conn()
    timezone = get_settings().llm.budget_timezone
    params = read_list_params(SUBMISSION_LIST_SPEC, request.args)
    staff = current_staff()
    # A page past the end (a stale bookmark, a narrower filter) comes back as the last.
    page = list_submissions(conn, found.id, params, timezone, staff.id, staff.is_admin)
    return render_template(
        "teacher_submissions.html",
        **_head_context(found, "submissions"),
        params=params.with_page(page.page),
        rows=page.rows,
        total_rows=page.total_rows,
        pages=page.pages,
        submitters=list_submitters(conn, found.id, staff.id, staff.is_admin),
        show_language=shows_language(get_settings(), [r.language for r in page.rows]),
    )


# --- all hints of an assignment (FR-47) ------------------------------------------------


@bp.get("/assignment/<int:assignment_id>/hints")
def list_assignment_hints(assignment_id: int) -> ResponseReturnValue:
    found = _assignment_or_404(assignment_id)
    params = read_list_params(HINT_LIST_SPEC, request.args)
    staff = current_staff()
    page = list_hints(get_conn(), found.id, params, staff.id, staff.is_admin)
    hidden_tests = {
        name for name, case in cases_by_name(found.test_file).items() if case.hidden
    }
    return render_template(
        "teacher_hints.html",
        **_head_context(found, "hints"),
        params=params.with_page(page.page),
        rows=page.rows,
        total_rows=page.total_rows,
        pages=page.pages,
        hidden_tests=hidden_tests,
        show_language=shows_language(get_settings(), [r.language for r in page.rows]),
        teacher_hints=list_teacher_hints(get_conn(), [r.id for r in page.rows]),
        from_list=FROM_HINT_LIST,
    )


# --- a teacher's better hint (FR-64) ---------------------------------------------------

# The form's `od` argument: it was opened from the hint list. Anything else (or none)
# means from the submission page.
FROM_HINT_LIST = "lista"


def _better_hint_urls(found: HintToImprove) -> tuple[str, str]:
    """(back, action): the page the form returns to, and the form's own URL, which
    keeps that way back through the POST.

    From the hint list, the list's filters and page survive the round trip, read
    through the list's own spec (FR-47), so nothing from the URL reaches a link
    unchecked. Otherwise the submission page.
    """
    form_values: dict[str, Any] = {"hint_id": found.id}
    if request.args.get("od") != FROM_HINT_LIST:
        back = url_for("teacher.view_submission", submission_id=found.submission_id)
        return back, url_for("teacher.better_hint", **form_values)
    params = read_list_params(HINT_LIST_SPEC, request.args)
    # "No better hint yet" would hide the row just saved: come back without it.
    better = (
        None if params.filters.get("better") == "no" else params.filters.get("better")
    )
    list_args = params.url_args(better=better)
    list_values: dict[str, Any] = {"assignment_id": found.assignment_id, **list_args}
    form_values.update(od=FROM_HINT_LIST, **list_args)
    return (
        url_for("teacher.list_assignment_hints", **list_values),
        url_for("teacher.better_hint", **form_values),
    )


def teacher_hint_problem(text: str, max_chars: int) -> str | None:
    """empty | too_long | None, for the text as it will be stored."""
    if not text:
        return "empty"
    if len(text) > max_chars:
        return "too_long"
    return None


@bp.route("/hint/<int:hint_id>/better", methods=["GET", "POST"])
def better_hint(hint_id: int) -> ResponseReturnValue:
    staff = current_staff()
    found = get_hint_to_improve(get_conn(), hint_id, staff.id, staff.is_admin)
    if found is None:
        abort(404)
    back, action = _better_hint_urls(found)
    max_chars = get_settings().hints.teacher_hint_max_chars

    def form(text: str, problem: str | None) -> str:
        return render_template(
            "teacher_better_hint.html",
            hint=found,
            text=text,
            problem=problem,
            max_chars=max_chars,
            back=back,
            action=action,
        )

    if request.method == "GET":
        return form(found.my_text or "", None)

    # A browser sends line breaks as \r\n but counts them as one character against
    # maxlength; store \n so the server counts the same. PostgreSQL refuses NUL in
    # text, and no browser sends one from a textarea.
    text = (
        request.form.get("text", "").replace("\r\n", "\n").replace("\x00", "").strip()
    )
    problem = teacher_hint_problem(text, max_chars)
    if problem is not None:
        return form(text, problem), 400
    if save_teacher_hint(get_conn(), found.id, staff.id, staff.is_admin, text) is None:
        # Access went away between the two queries (a class changed hands).
        get_conn().rollback()
        abort(404)
    get_conn().commit()
    # Never the text: it is free text and may name a student.
    log_event(logger, "teacher_hint_saved", hint_id=found.id, teacher_id=staff.id)
    return redirect(f"{back}#savet-{found.id}", 303)


# --- one submission (FR-25) ------------------------------------------------------------


@dataclass(frozen=True)
class CaseView:
    """One case on the teacher's submission page. Teachers see everything, hidden
    cases included: they wrote them (D39 is about students)."""

    name: str
    hidden: bool
    outcome: str
    duration_ms: int
    peak_memory_kb: int | None
    input: str | None
    expected_output: str | None
    output: str | None
    error: str | None
    # A web case: its steps with the judge's marks (FR-77); output is then empty.
    web: WebCaseView | None = None


def _teacher_hint_state(found: TeacherSubmission, hint: HintRecord | None) -> str:
    """none | pending | shown | rejected | failed: the same split the page draws (D40).

    The teacher sees every hint, so the token must move when a rejected or failed one
    arrives too, not only a shown one.
    """
    if hint is None:
        pending = is_hint_pending(
            get_conn(), found.id, get_settings().hints.pending_timeout_s
        )
        return "pending" if pending else "none"
    if hint.error_reason:
        return "failed"
    return "shown" if hint.leak_check_passed else "rejected"


def _submission_snapshot(
    submission_id: int,
) -> tuple[TeacherSubmission, HintRecord | None, str, PageState]:
    """Access check plus everything the page and its poll route both decide on."""
    staff = current_staff()
    found = get_submission(get_conn(), submission_id, staff.id, staff.is_admin)
    if found is None:
        abort(404)
    hint = get_hint_record(get_conn(), found.id)
    hint_state = _teacher_hint_state(found, hint)
    age_seconds = (datetime.now(UTC) - found.created_at).total_seconds()
    page = page_state(found.status, age_seconds, hint_state, hint_shown=False)
    return found, hint, hint_state, page


@bp.get("/submission/<int:submission_id>/poll")
def poll_submission(submission_id: int) -> ResponseReturnValue:
    """Tells the waiting page whether to reload (FR-48). No body, no log line."""
    _, _, _, page = _submission_snapshot(submission_id)
    if request.args.get("shown") == page.token:
        return "", 204
    return "", 200, {"HX-Refresh": "true"}


@bp.get("/submission/<int:submission_id>")
def view_submission(submission_id: int) -> ResponseReturnValue:
    found, hint, hint_state, page = _submission_snapshot(submission_id)

    cases = cases_by_name(found.test_file)
    max_chars = get_settings().submissions.result_output_max_chars
    web_assignment = file_kind(found.test_file) == "http"
    views = []
    for r in list_case_results(get_conn(), found.id):
        found_case = cases.get(r.name)
        case = found_case if isinstance(found_case, Case) else None
        web = (
            web_case_view(found_case, r.outcome, r.output, max_chars)
            if isinstance(found_case, HttpCase)
            else None
        )
        views.append(
            CaseView(
                name=r.name,
                hidden=r.hidden,
                outcome=r.outcome,
                duration_ms=r.duration_ms,
                peak_memory_kb=r.peak_memory_kb,
                input=case.input if case else None,
                expected_output=case.expected_output if case else None,
                # A web result's output is the harness's answer line, not printed text.
                output=None if web_assignment else r.output,
                error=clean_error_message(r.stderr_tail) if r.stderr_tail else None,
                web=web,
            )
        )
    attempts = list_attempts(get_conn(), found.assignment_id, found.student_id)
    submitted_in = language(get_settings(), found.language)
    return render_template(
        "teacher_submission.html",
        submission=found,
        submitted_in=submitted_in,
        code_markup=code_html(found.code, submitted_in.highlight),
        show_language=shows_language(get_settings(), [a.language for a in attempts]),
        code_lines=len(found.code.split("\n")),
        attempt_number=next((a.number for a in attempts if a.id == found.id), 1),
        wait_phase_ms=int(time.time() * 1000) % WAIT_DOTS_CYCLE_MS,
        cases=views,
        passed=sum(1 for v in views if v.outcome == "passed"),
        hint=hint,
        hint_state=hint_state,
        teacher_hints=list_teacher_hints(get_conn(), [hint.id]).get(hint.id, [])
        if hint
        else [],
        attempts=attempts,
        refresh_seconds=refresh_seconds(get_settings()) if page.waiting else None,
        poll_url=url_for(
            "teacher.poll_submission", submission_id=found.id, shown=page.token
        )
        if page.waiting
        else None,
    )


# --- student passwords (FR-2c) ---------------------------------------------------------


@bp.route(
    "/class/<int:class_id>/student/<int:student_id>/password", methods=["GET", "POST"]
)
def reset_student_password(class_id: int, student_id: int) -> ResponseReturnValue:
    found = _class_or_404(class_id)
    student = get_class_student(get_conn(), found.id, student_id)
    if student is None:
        abort(404)

    # FR-40: this page is the confirmation. It names the student, and its form carries
    # the confirm field. A POST without it changes nothing and shows the page again,
    # with empty fields: a typed password is never sent back into the HTML.
    if request.method == "GET" or not is_confirmed():
        return render_template(
            "student_password.html", cls=found, student=student, problem=None
        )

    problem = password_form_problem(
        request.form.get("password", ""), request.form.get("confirmation", "")
    )
    if problem is not None:
        return render_template(
            "student_password.html", cls=found, student=student, problem=problem
        ), 400

    password = request.form["password"]
    store_student_password(get_conn(), student.id, hash_password(password))
    get_conn().commit()
    log_event(
        logger,
        "student_password_reset",
        student_id=student.id,
        actor_id=current_staff().id,
    )
    return render_template(
        "student_password.html", cls=found, student=student, problem=None, done=True
    )
