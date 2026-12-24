import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from flask import (
    Blueprint,
    Response,
    abort,
    g,
    redirect,
    render_template,
    request,
    url_for,
)
from flask.typing import ResponseReturnValue
from werkzeug.datastructures import FileStorage

from hintrun.code_view import code_html
from hintrun.config import school_today
from hintrun.db_accounts import change_own_student_password, get_student_password_hash
from hintrun.db_assignments import (
    AssignmentPage,
    get_assignment,
    get_assignment_for_student,
)
from hintrun.db_classes import (
    enroll_student,
    find_active_class_id_by_code,
    get_class_for_student,
    get_classes_for_student,
)
from hintrun.db_hints import (
    HINT_RATINGS,
    HintRequestResult,
    ShownHint,
    count_hint_requests_today,
    get_shown_hint,
    has_hint_request,
    insert_hint_rating,
    is_hint_pending,
    request_hint_for_submission,
    solving_attempt,
)
from hintrun.db_submissions import (
    AttemptRow,
    CodeDraft,
    LatestSubmission,
    SubmissionStatus,
    SubmissionSummary,
    create_submission,
    delete_code_draft,
    get_attempts,
    get_code_draft,
    get_example_case,
    get_latest_submission,
    get_submission_status,
    get_submission_summary,
    save_code_draft,
    seconds_until_next_submission,
)
from hintrun.hint_choice import (
    HINT_CHOICE_FIELD,
    HINT_CHOICE_HIDDEN,
    HINT_SELECT_FIELD,
    parse_hint_choice,
)
from hintrun.judging import first_difference
from hintrun.languages import (
    Language,
    allowed_languages,
    language,
    starting_language,
    submission_language,
)
from hintrun.page_state import (
    PageState,
    only_the_hint_changed,
    page_state,
    refresh_seconds,
    was_waiting_for_the_check,
)
from hintrun.passwords import hash_password, verify_password
from hintrun.predaje import day_label
from hintrun.request_context import (
    get_conn,
    get_settings,
    login_required,
    password_changed,
    require_user,
)
from hintrun.results import JudgeResult
from hintrun.structured_logging import log_event
from hintrun.student_courses import (
    CourseAssignment,
    CourseCard,
    NastaviCard,
    ago_parts,
    continue_assignment,
    course_progress,
    get_course_assignments,
    group_assignments,
)
from hintrun.teacher_routes import password_form_problem
from hintrun.testcases import (
    AnyTestFile,
    Case,
    HttpCase,
    HttpTestFile,
    TestKind,
    cases_by_name,
    example_http_case,
    parse_test_file,
    visible_case,
)
from hintrun.texts import is_english
from hintrun.tracebacks import (
    clean_error_message,
    error_line,
    is_own_note,
    names_a_line,
    translate_own_notes,
)
from hintrun.web_result import WebCaseView, web_case_view, web_example_view

bp = Blueprint("student", __name__)
logger = logging.getLogger(__name__)

# Length of one cycle of the waiting dots, in ms (keeps the beat across reloads).
WAIT_DOTS_CYCLE_MS = 1200


# S-5 shows only the newest attempts; the rest are one click away on S-7.
ATTEMPTS_ON_ASSIGNMENT_PAGE = 5


@dataclass(frozen=True)
class CaseDetail:
    """What a student may inspect of one visible case (FR-57)."""

    # None when the case is no longer in the assignment's tests: only the printed
    # output is known then, and the page says the test has changed.
    input: str | None
    expected_output: str | None
    output: str | None
    # True when output was cut to the configured length.
    output_cut: bool
    changed: bool
    # A web case: its steps with the judge's marks. Then the fields above are empty.
    web: WebCaseView | None = None
    # The line (from 1) where a wrong output first differs from the expected one, by the
    # same comparison that judged it; None when it was not a plain wrong output.
    first_diff: int | None = None


@dataclass(frozen=True)
class CaseRow:
    """One line of the results table. Only visible cases get one.

    Only these fields reach the template. Input, expected output and printed output
    reach it only inside detail, and detail is None unless the route decided the case is
    visible now as well as when it ran (FR-57). Stderr reaches the page only through
    visible_error_messages, which never reads a hidden case (D38). Hidden cases reach the
    page as counts only, not even by name (D39).
    """

    name: str
    outcome: str
    # FR-42: measured time and the program's own peak memory. peak_memory_kb is None for
    # results from before it was measured, and then the page shows neither.
    duration_ms: int = 0
    peak_memory_kb: int | None = None
    detail: CaseDetail | None = None


# Outcomes whose stderr the student needs: a crash, or a build that failed (FR-55).
_OUTCOMES_WITH_A_MESSAGE = ("error", "compile_error")


@dataclass(frozen=True)
class ErrorMessage:
    text: str
    # "compile_error" when the program did not build, else "error" (it crashed).
    outcome: str
    # False when the whole message is hintrun's own line (a signal, an exit code with
    # nothing on stderr): then no tool printed it, and the page must not name one.
    from_tool: bool = True
    # Whether the message names a line ("red N:"); the page sends the student there
    # only then.
    names_a_line: bool = False
    # The line of the student's file the message points at, for the editor to mark.
    line: int | None = None
    # The case it came from, so the page nests it only in that case's card. A build
    # error is the same on every case, so it fits any card.
    case_name: str = ""
    # 1 for the first message of the page, which keeps the id the editor and the links
    # use; the others get their own.
    number: int = 1

    @property
    def anchor(self) -> str:
        return "greska" if self.number == 1 else f"greska-{self.number}"


def visible_error_messages(results: list[JudgeResult]) -> list[ErrorMessage]:
    """The error of every visible case that crashed, or the one build error (D38).

    Hidden cases are skipped because a traceback can quote the hidden input, for example
    "invalid literal for int(): 'abc'". A build error is the exception: the build ran
    once, before any input, so it is the same on every case and quotes none; it is
    returned once. Messages are numbered from 1 in the order of the cases.
    """
    messages: list[ErrorMessage] = []
    for result in results:
        if result.outcome not in _OUTCOMES_WITH_A_MESSAGE or not result.stderr_tail:
            continue
        if result.hidden and result.outcome != "compile_error":
            continue
        text = clean_error_message(result.stderr_tail)
        # Read from the stored (Serbian) text; the words shown follow the page language.
        from_tool = not is_own_note(text)
        has_line = names_a_line(text)
        line = error_line(text)
        if is_english():
            text = translate_own_notes(text)
        messages.append(
            ErrorMessage(
                text,
                result.outcome,
                from_tool=from_tool,
                names_a_line=has_line,
                line=line,
                case_name=result.name,
                number=len(messages) + 1,
            )
        )
        if result.outcome == "compile_error":
            break
    return messages


def place_error_messages(
    messages: list[ErrorMessage], cases: list[CaseRow], open_case: int | None
) -> tuple[dict[str, ErrorMessage], list[ErrorMessage]]:
    """Which message goes into which test's card, and which have no card to go into.

    A card exists only for a visible case with detail. The build error fits any card, so
    it goes into the open one. The rest follow the first test, still on the page.
    """
    by_case: dict[str, ErrorMessage] = {}
    loose: list[ErrorMessage] = []
    with_detail = {c.name for c in cases if c.detail is not None}
    for message in messages:
        name = message.case_name
        if message.outcome == "compile_error":
            name = cases[open_case].name if open_case is not None else ""
        if name in with_detail and name not in by_case:
            by_case[name] = message
        else:
            loose.append(message)
    return by_case, loose


def _school_zone() -> ZoneInfo:
    return ZoneInfo(get_settings().llm.budget_timezone)


def _render_dashboard(
    error: str | None = None, status: int = 200, typed_code: str = ""
) -> ResponseReturnValue:
    user = require_user()
    classes = get_classes_for_student(get_conn(), user.id)
    rows = get_course_assignments(get_conn(), user.id)
    today = school_today(get_settings())
    by_class = {c.id: [r for r in rows if r.class_id == c.id] for c in classes}
    courses = [CourseCard(c, course_progress(by_class[c.id], today)) for c in classes]
    return (
        render_template(
            "dashboard.html",
            courses=courses,
            error=error,
            typed_code=typed_code,
            nastavi=_nastavi_card(rows, {c.id: c.name for c in classes}),
            ago=_ago(),
            draft_when=_draft_when(),
        ),
        status,
    )


def _nastavi_card(
    rows: list[CourseAssignment], class_names: dict[int, str]
) -> NastaviCard | None:
    row = continue_assignment(rows)
    if row is None:
        return None
    return NastaviCard(row, class_names.get(row.class_id, ""))


def _ago() -> Callable[[datetime], tuple[str, int]]:
    """For templates: the unit and amount of "pre N min" for a moment (seconds too,
    for "nacrt sačuvan pre 20 s")."""
    return _seconds_ago


def _draft_when() -> Callable[[datetime], str]:
    """For templates: "16. 12. u 10:44", a draft's save time in the school's zone."""
    zone = _school_zone()

    def when(moment: datetime) -> str:
        local = moment.astimezone(zone)
        return f"{local.day}. {local.month}. u {local:%H:%M}"

    return when


@bp.post("/join-class")
@login_required("student")
def join_class() -> ResponseReturnValue:
    typed = request.form.get("class_code", "").strip()
    class_code = typed.upper()
    if not class_code:
        return _render_dashboard("missing_code", 400)

    class_id = find_active_class_id_by_code(get_conn(), class_code)
    if class_id is None:
        return _render_dashboard("invalid_code", 400, typed_code=typed[:10])

    user = require_user()
    enroll_student(get_conn(), user.id, class_id)
    get_conn().commit()
    # FR-27: the pilot showed students could not tell that joining worked, so the class
    # page confirms it. A query flag, not a flash: no extra session state to test.
    return redirect(url_for("student.view_class", class_id=class_id, upisan=1))


@bp.get("/class/<int:class_id>")
@login_required("student")
def view_class(class_id: int) -> ResponseReturnValue:
    user = require_user()
    # Not enrolled and inactive look the same: 404, so a class id reveals nothing.
    class_ = get_class_for_student(get_conn(), user.id, class_id)
    if class_ is None:
        abort(404)

    rows = get_course_assignments(get_conn(), user.id, class_id)
    today = school_today(get_settings())
    zone = _school_zone()
    return render_template(
        "view_class.html",
        class_=class_,
        groups=group_assignments(rows, today, zone),
        progress=course_progress(rows, today),
        today=today,
        today_label=day_label(today, today),
        nastavi=_nastavi_card(rows, {class_.id: class_.name}),
        ago=_ago(),
        draft_when=_draft_when(),
        just_joined=request.args.get("upisan") == "1",
        error=None,
        typed_code="",
    )


@bp.get("/dashboard")
@login_required("student")
def dashboard() -> ResponseReturnValue:
    user = require_user()
    classes = get_classes_for_student(get_conn(), user.id)
    # One predmet: nothing to choose, so go straight in (FR-108). The join form is on
    # that page too.
    if len(classes) == 1:
        return redirect(url_for("student.view_class", class_id=classes[0].id))
    return _render_dashboard()


def _assignment_or_404(assignment_id: int) -> AssignmentPage:
    user = require_user()
    assignment = get_assignment_for_student(get_conn(), assignment_id, user.id)
    if assignment is None:
        abort(404)
    return assignment


# FR-32: a file is read as UTF-8 text. One character is at most 4 bytes, so a file with
# more bytes than this cannot be within the character limit, and is refused unread.
MAX_UTF8_BYTES_PER_CHAR = 4
UTF8_BOM = "\ufeff"
# Room for the other form fields (csrf token, the pasted text, multipart framing).
SUBMIT_BODY_SLACK_BYTES = 16 * 1024


def max_submit_body_bytes(max_code_chars: int) -> int:
    """The largest body the submit form may send: a file and a pasted text, both at the
    limit, plus slack. Flask refuses a bigger one with 413 before reading it whole."""
    return 2 * max_code_chars * MAX_UTF8_BYTES_PER_CHAR + SUBMIT_BODY_SLACK_BYTES


@dataclass(frozen=True)
class ExampleView:
    """The example test as the template shows it. Only a visible case ever gets here."""

    name: str
    input: str
    expected_output: str
    input_lines: str
    output_lines: str


@dataclass(frozen=True)
class VisibleTestView:
    """One visible test as S-5's Testovi tab lists it (FR-91): input and expected output
    (or the steps of a web case), no outcome. Hidden cases are only counted."""

    name: str
    input: str
    expected_output: str
    web: WebCaseView | None


def lines_label(text: str) -> str:
    """ "1 red", "2 reda", "5 redova": the Serbian plural of a line count."""
    if not text:
        return ""
    count = text.count("\n") + (0 if text.endswith("\n") else 1)
    if is_english():
        return f"{count} line" if count == 1 else f"{count} lines"
    if count % 10 == 1 and count % 100 != 11:
        return f"{count} red"
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return f"{count} reda"
    return f"{count} redova"


def thousands(number: int) -> str:
    """20000 -> "20.000", as Serbian writes it ("20,000" in English)."""
    if is_english():
        return f"{number:,}"
    return f"{number:,}".replace(",", ".")


_MONTHS_EN = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def when_text(moment: datetime, school_zone: ZoneInfo) -> str:
    """ "danas u 10:42", or "16. 11. u 13:05" for an earlier day."""
    local = moment.astimezone(school_zone)
    clock = local.strftime("%H:%M")
    today = local.date() == datetime.now(school_zone).date()
    if is_english():
        return (
            f"today at {clock}"
            if today
            else f"{_MONTHS_EN[local.month - 1]} {local.day} at {clock}"
        )
    if today:
        return f"danas u {clock}"
    return f"{local.day}. {local.month}. u {clock}"


def attempts_label(count: int) -> str:
    """ "1 pokušaj", "3 pokušaja", "5 pokušaja": the Serbian plural of an attempt count."""
    if is_english():
        return f"{count} attempt" if count == 1 else f"{count} attempts"
    if count % 10 == 1 and count % 100 != 11:
        return f"{count} pokušaj"
    return f"{count} pokušaja"


@dataclass(frozen=True)
class AttemptView:
    """An attempt row as the templates show it."""

    row: AttemptRow
    when: str


def _attempt_views(attempts: list[AttemptRow]) -> list[AttemptView]:
    school_zone = ZoneInfo(get_settings().llm.budget_timezone)
    return [AttemptView(a, when_text(a.created_at, school_zone)) for a in attempts]


def _stored_tests(assignment_id: int) -> AnyTestFile | None:
    """The assignment's parsed test file; None if it is missing or does not parse (the
    page must still open). Only its kind, for a web assignment its database SQL
    (FR-76), and the visible cases reach a student: the first as the example (FR-31), all
    of them in S-5's Testovi tab (FR-91, `_visible_tests`). Never a hidden case."""
    # Parsed once per request: the page asks for it several times.
    cached: dict[int, AnyTestFile | None] = g.setdefault("stored_tests", {})
    if assignment_id not in cached:
        found = get_assignment(get_conn(), assignment_id)
        cached[assignment_id] = _parse_or_none(found.test_file) if found else None
    return cached[assignment_id]


def _parse_or_none(test_file: str) -> AnyTestFile | None:
    try:
        return parse_test_file(test_file)
    except ValueError:
        return None


def _kind(tests: AnyTestFile | None) -> TestKind:
    return "http" if isinstance(tests, HttpTestFile) else "stdin"


def _class_languages(assignment: AssignmentPage) -> list[Language]:
    """FR-75: the languages of the assignment's kind that the class allows."""
    kind = _kind(_stored_tests(assignment.id))
    return allowed_languages(get_settings(), assignment.class_languages, kind)


def shows_attempt_language(allowed: list[Language], attempts: list[AttemptRow]) -> bool:
    """Whether the attempt history names each attempt's language (FR-53): only when
    the class offers a choice, or the attempts already differ in it."""
    return len(allowed) > 1 or len({a.language for a in attempts}) > 1


def pick_submission_language(
    assignment: AssignmentPage, student_id: int, posted: str | None
) -> Language | None:
    """The language of a new submission, as the form picks it (FR-53),
    or None, logged, when the class does not allow the posted one."""
    latest = None
    if posted is None:
        found = get_latest_submission(get_conn(), student_id, assignment.id)
        latest = found.language if found else None
    chosen = submission_language(_class_languages(assignment), posted, latest)
    if chosen is None:
        log_event(
            logger,
            "submission_refused",
            reason="language",
            assignment_id=assignment.id,
            student_id=student_id,
        )
    return chosen


def best_result(attempts: list[AttemptRow]) -> tuple[int, int] | None:
    """(passed, total) of the checked attempt with the highest share passed, or None.

    A tie goes to the newer attempt (the list is newest first and max keeps the first).
    """
    scored = [
        a for a in attempts if a.tests_passed is not None and a.tests_total is not None
    ]
    if not scored:
        return None
    best = max(scored, key=lambda a: (a.tests_passed or 0) / (a.tests_total or 1))
    return (best.tests_passed or 0, best.tests_total or 0)


def _example_view(assignment_id: int) -> ExampleView | None:
    case = get_example_case(get_conn(), assignment_id)
    if case is None:
        return None
    return ExampleView(
        name=case.name,
        input=case.input,
        expected_output=case.expected_output,
        input_lines=lines_label(case.input),
        output_lines=lines_label(case.expected_output),
    )


def _web_example(assignment_id: int) -> tuple[str, WebCaseView] | None:
    """FR-31 for a web assignment: the first visible case's name, steps and what they
    expect; None when every case is hidden or the assignment is not a web one."""
    tests = _stored_tests(assignment_id)
    case = example_http_case(tests) if isinstance(tests, HttpTestFile) else None
    if case is None:
        return None
    max_chars = get_settings().submissions.result_output_max_chars
    return case.name, web_example_view(case, max_chars)


def _visible_tests(assignment_id: int) -> tuple[list[VisibleTestView], int]:
    """The assignment's visible tests in file order, and how many are hidden. A hidden
    case never gets copied, so it cannot reach a template (D39)."""
    tests = _stored_tests(assignment_id)
    if tests is None:
        return [], 0
    hidden = sum(1 for case in tests.cases if case.hidden)
    if isinstance(tests, HttpTestFile):
        max_chars = get_settings().submissions.result_output_max_chars
        return [
            VisibleTestView(case.name, "", "", web_example_view(case, max_chars))
            for case in tests.cases
            if not case.hidden
        ], hidden
    return [
        VisibleTestView(case.name, case.input, case.expected_output, None)
        for case in tests.cases
        if not case.hidden
    ], hidden


def _database_sql(assignment_id: int) -> str | None:
    """The database SQL of a web assignment (FR-76); None for a stdin one."""
    tests = _stored_tests(assignment_id)
    return tests.database if isinstance(tests, HttpTestFile) else None


def _task_context(assignment_id: int) -> dict[str, Any]:
    """What the task region of S-5 and S-6 draws (FR-91): the database of a web
    assignment (FR-76) or the example case (FR-31), never a hidden case."""
    database = _database_sql(assignment_id)
    return {
        "example": None if database is not None else _example_view(assignment_id),
        "database": database,
        "database_markup": code_html(database, "sql", line_ids=False)
        if database is not None
        else None,
        "web_example": _web_example(assignment_id),
    }


def _render_assignment(
    assignment: AssignmentPage,
    code: str | None = None,
    error: str | None = None,
    status: int = 200,
    from_attempt: int | None = None,
    wait_s: int = 0,
    language: str | None = None,
) -> ResponseReturnValue:
    """`code` is what the box shows: what was just sent after a refusal, otherwise
    (None) the student's latest submission, or nothing if there is none (FR-34).
    `from_attempt` names the attempt `code` was taken from, when the student came from
    "Popravi ovo rešenje" on the result page (FR-35). `language` is the one the code is
    in (just sent, or the attempt's); None means the latest submission's (FR-53).
    With `code` None, the student's draft wins when it is newer (FR-110)."""
    user = require_user()
    settings = get_settings()
    latest = get_latest_submission(get_conn(), user.id, assignment.id)
    draft = None
    # FR-110 "Popravi ovo rešenje" opens attempt N; a newer draft is only named, and
    # stays on the server until the student edits.
    other_draft = None
    # Only beside an editor: a closed assignment shows the code that was handed in.
    has_editor = assignment.open and bool(_class_languages(assignment))
    if has_editor and (code is None or from_attempt is not None):
        found = draft_to_show(
            get_code_draft(get_conn(), user.id, assignment.id), latest
        )
        if code is None:
            draft = found
        else:
            other_draft = found
    if draft is not None:
        code = draft.code
        language = draft.language
    elif code is None:
        code = latest.code if latest else ""
    allowed = _class_languages(assignment)
    if language is None and latest is not None:
        language = latest.language
    chosen = starting_language(allowed, language)
    latest_when = (
        when_text(latest.created_at, ZoneInfo(settings.llm.budget_timezone))
        if latest
        else None
    )
    max_code_chars = settings.submissions.max_code_chars
    attempts = get_attempts(get_conn(), user.id, assignment.id)
    visible_tests, hidden_tests = _visible_tests(assignment.id)
    return (
        render_template(
            "assignment.html",
            assignment=assignment,
            code=code,
            code_markup=code_html(code, chosen.highlight),
            languages=allowed,
            chosen_language=chosen,
            no_language=not allowed,
            # IDLE is named only where it is the students' editor: a Python class.
            python_only=[lang.name for lang in allowed] == ["python"],
            error=error,
            sent_length=thousands(len(code)),
            **_task_context(assignment.id),
            visible_tests=visible_tests,
            hidden_tests=hidden_tests,
            latest=latest,
            latest_when=latest_when,
            attempts=_attempt_views(attempts[:ATTEMPTS_ON_ASSIGNMENT_PAGE]),
            attempts_total=len(attempts),
            from_attempt=from_attempt,
            newer_draft_when=when_text(
                other_draft.updated_at, ZoneInfo(settings.llm.budget_timezone)
            )
            if other_draft is not None
            else None,
            wait_s=wait_s,
            max_code_chars=max_code_chars,
            max_code_chars_text=thousands(max_code_chars),
            **_draft_context(assignment.id, draft, latest, unsaved=error is not None),
        ),
        status,
    )


def draft_to_show(
    draft: CodeDraft | None, latest: LatestSubmission | None
) -> CodeDraft | None:
    """FR-110: the draft the editor opens with, or None for the latest submission's code
    (as before drafts). Only a draft saved after the latest submission counts, and one
    that is that submission again (a save that landed just after the submit) does not."""
    if draft is None or latest is None:
        return draft
    if draft.updated_at <= latest.created_at:
        return None
    if draft.code == latest.code and draft.language == latest.language:
        return None
    return draft


def _draft_context(
    assignment_id: int,
    draft: CodeDraft | None,
    latest: LatestSubmission | None,
    *,
    unsaved: bool,
) -> dict[str, Any]:
    """What the editor's draft saving needs (FR-110, static/draft.js). `draft_age_s`:
    seconds since the shown draft was saved, None when the editor shows something else.
    `draft_unsaved`: the editor shows code the server sent back after a refused submit,
    which may be newer than the draft, so the page saves it without waiting for a change.
    `draft_after`: the newest submission the page knows; saves name it (save_draft)."""
    age = None
    if draft is not None:
        age = max(0, int((datetime.now(UTC) - draft.updated_at).total_seconds()))
    web = get_settings().web
    return {
        "draft_url": url_for("student.save_draft", assignment_id=assignment_id),
        "draft_after": latest.id if latest is not None else 0,
        "draft_wait_ms": web.draft_leave_wait_s * 1000,
        "draft_age_s": age,
        "draft_when": when_text(
            draft.updated_at, ZoneInfo(get_settings().llm.budget_timezone)
        )
        if draft is not None
        else None,
        "draft_unsaved": unsaved,
        "draft_save_ms": web.draft_save_interval_s * 1000,
        "draft_pause_ms": int(web.draft_pause_s * 1000),
    }


@bp.get("/assignment/<int:assignment_id>")
@login_required("student")
def view_assignment(assignment_id: int) -> ResponseReturnValue:
    assignment = _assignment_or_404(assignment_id)
    source = _own_submission_to_fix(assignment.id)
    if source is None:
        return _render_assignment(assignment)
    return _render_assignment(
        assignment,
        code=source.code,
        from_attempt=source.attempt,
        language=source.language,
    )


@bp.get("/assignment/<int:assignment_id>/schema.sql")
@login_required("student")
def download_schema(assignment_id: int) -> ResponseReturnValue:
    """FR-76: the database SQL of a web assignment as a file, for students who can see
    the assignment. Any other assignment looks like a missing page."""
    assignment = _assignment_or_404(assignment_id)
    database = _database_sql(assignment.id)
    if database is None:
        abort(404)
    return Response(
        database,
        mimetype="text/plain",
        headers={"Content-Disposition": 'attachment; filename="schema.sql"'},
    )


@bp.get("/assignment/<int:assignment_id>/attempts")
@login_required("student")
def view_attempts(assignment_id: int) -> ResponseReturnValue:
    """S-7: the student's own submissions for one assignment, newest first (FR-36)."""
    assignment = _assignment_or_404(assignment_id)
    attempts = get_attempts(get_conn(), require_user().id, assignment.id)
    return render_template(
        "attempts.html",
        assignment=assignment,
        attempts=_attempt_views(attempts),
        show_attempt_language=shows_attempt_language(
            _class_languages(assignment), attempts
        ),
        attempts_text=attempts_label(len(attempts)),
        best=best_result(attempts),
    )


# Submission ids are 32-bit; a larger number cannot be one, and must not reach the query.
MAX_SUBMISSION_ID = 2**31 - 1


def _own_submission_to_fix(assignment_id: int) -> SubmissionSummary | None:
    """The submission named by ?from=, only if it is the student's own and belongs to
    this assignment (FR-35). Anything else, including junk, gives None: the page then
    behaves as without the parameter and never reveals whether the id exists."""
    return _own_submission(request.args.get("from", type=int), assignment_id)


def _own_submission(
    submission_id: int | None, assignment_id: int
) -> SubmissionSummary | None:
    """`submission_id` if it is the student's own and of this assignment, else None."""
    if submission_id is None or not 1 <= submission_id <= MAX_SUBMISSION_ID:
        return None
    summary = get_submission_summary(get_conn(), require_user().id, submission_id)
    if summary is None or summary.assignment_id != assignment_id:
        return None
    return summary


# PostgreSQL text cannot hold this character, so code with it cannot be stored.
NUL = "\0"


@dataclass(frozen=True)
class UploadRead:
    """An uploaded file read as text: its contents, or the reason it was refused."""

    text: str | None = None
    error: str | None = None


def read_upload(
    file: FileStorage, max_code_chars: int, suffixes: tuple[str, ...]
) -> UploadRead:
    """Read an uploaded code file for FR-32. The file name is only looked at for its
    ending (`suffixes`, those of the chosen language) and is never stored or logged.
    The text is returned exactly as written, apart from a UTF-8 BOM, which is a marker
    some editors add and not part of the program."""
    name = (file.filename or "").lower()
    if not name.endswith(suffixes):
        return UploadRead(error="file_type")
    raw = file.stream.read(max_code_chars * MAX_UTF8_BYTES_PER_CHAR + 1)
    if len(raw) > max_code_chars * MAX_UTF8_BYTES_PER_CHAR:
        return UploadRead(error="file_long")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return UploadRead(error="file_text")
    if NUL in text:  # a UTF-16 file without a BOM reads as UTF-8 with NULs
        return UploadRead(error="file_text")
    text = text.removeprefix(UTF8_BOM)
    if text.strip() == "":
        return UploadRead(error="file_empty")
    if len(text) > max_code_chars:
        return UploadRead(error="file_long")
    return UploadRead(text=text)


@bp.post("/assignment/<int:assignment_id>/submit")
@login_required("student")
def submit_code(assignment_id: int) -> ResponseReturnValue:
    assignment = _assignment_or_404(assignment_id)
    max_code_chars = get_settings().submissions.max_code_chars

    # Browsers send textarea line breaks as \r\n. Stored with \n so the code looks the
    # same everywhere it is shown or sent later. Nothing else is changed: no stripping.
    sent = request.form.get("code", "").replace("\r\n", "\n")
    # The box shows it without NULs after every refusal: nobody can find and delete a
    # character they cannot see.
    typed = sent.replace(NUL, "")

    user = require_user()
    # FR-72: the form on a result page names that page. It is trusted only when the
    # submission is the student's own and of this assignment; else the refusal is drawn
    # on the assignment page, as from S-5, and nothing says whether the id exists.
    posted_result = request.form.get("from_result", type=int)
    from_result = (
        posted_result
        if _own_submission(posted_result, assignment_id) is not None
        else None
    )

    def refuse(
        page_assignment: AssignmentPage,
        code: str,
        error: str,
        status: int,
        wait_s: int = 0,
        language: str | None = None,
    ) -> ResponseReturnValue:
        if from_result is not None:
            return _render_results(
                from_result,
                refused=Refusal(code, error, status, wait_s, language),
                assignment_open=page_assignment.open,
            )
        return _render_assignment(
            page_assignment, code, error, status, wait_s=wait_s, language=language
        )

    chosen = pick_submission_language(assignment, user.id, request.form.get("language"))
    if chosen is None:
        return refuse(assignment, typed, "language", 400)

    # A chosen file wins over the text box (the help text says so). FR-32: its text
    # is submitted exactly as if pasted, so it gets the same \r\n -> \n as the box.
    # Otherwise a Windows file from IDLE would carry \r into the code box, the result
    # page and the hint prompt.
    file = request.files.get("file")
    if file is not None and file.filename:
        upload = read_upload(file, max_code_chars, chosen.upload_suffixes)
        if upload.text is None:
            return refuse(
                assignment,
                typed,
                upload.error or "file_type",
                400,
                language=chosen.name,
            )
        code = upload.text.replace("\r\n", "\n")
    else:
        code = typed
        if NUL in sent:
            return refuse(assignment, code, "code_nul", 400, language=chosen.name)
        if code.strip() == "":
            return refuse(assignment, code, "empty_code", 400, language=chosen.name)
        if len(code) > max_code_chars:
            return refuse(assignment, code, "code_too_long", 400, language=chosen.name)

    wait_s = seconds_until_next_submission(
        get_conn(), user.id, get_settings().submissions.cooldown_s
    )
    if wait_s > 0:
        get_conn().rollback()  # releases the student row lock; nothing was stored
        log_event(
            logger,
            "submission_refused",
            reason="too_soon",
            assignment_id=assignment_id,
            student_id=user.id,
        )
        return refuse(
            assignment, typed, "too_soon", 429, wait_s=wait_s, language=chosen.name
        )
    queued = create_submission(get_conn(), assignment_id, user.id, code, chosen.name)
    if queued is None:
        # The assignment exists and the student is enrolled, so it must be closed. The
        # page is drawn as closed: the row we read earlier still says open.
        closed = replace(assignment, open=False)
        return refuse(closed, typed, "closed", 409, language=chosen.name)

    # FR-110: the submitted code is now the latest submission; a refused submit above
    # keeps the draft.
    delete_code_draft(get_conn(), user.id, assignment_id)
    get_conn().commit()
    # IDs only: never the code, never the file name, never the student's name or username.
    log_event(
        logger,
        "submission_queued",
        submission_id=queued.id,
        assignment_id=assignment_id,
        student_id=user.id,
        # FR-93, FR-96: the settings the submission recorded, as stored by the insert.
        editor_completion=queued.editor_completion,
        hints_enabled=queued.hints_enabled,
    )
    return redirect(url_for("student.view_results", submission_id=queued.id), 303)


def max_draft_body_bytes(max_code_chars: int) -> int:
    """The largest body a draft save may send: the code at the limit, plus slack."""
    return max_code_chars * MAX_UTF8_BYTES_PER_CHAR + SUBMIT_BODY_SLACK_BYTES


@bp.post("/assignment/<int:assignment_id>/draft")
@login_required("student")
def save_draft(assignment_id: int) -> ResponseReturnValue:
    """FR-110: static/draft.js saves what the student is typing as their draft. The
    student is the session's (D29). 404 for an assignment the student cannot see (as
    S-5, archived included), 409 when it is closed, 413 for code over the limit; nothing
    is stored then; also 409, with {"newer_submission": id}, when the student submitted
    after the newest submission the page knew (`after`): a slow save must not outlive
    the submit that deleted the draft.
    The code is never logged."""
    assignment = _assignment_or_404(assignment_id)
    if not assignment.open:
        return "", 409
    after = request.form.get("after", type=int)
    if after is None or not 0 <= after <= MAX_SUBMISSION_ID:
        return "", 400
    # As the submit route: \n line breaks, and no NUL, which PostgreSQL cannot store.
    code = request.form.get("code", "").replace("\r\n", "\n").replace(NUL, "")
    if len(code) > get_settings().submissions.max_code_chars:
        return "", 413
    chosen = submission_language(
        _class_languages(assignment), request.form.get("language"), None
    )
    if chosen is None:
        return "", 400
    user = require_user()
    result = save_code_draft(
        get_conn(), user.id, assignment.id, chosen.name, code, after
    )
    if not result.saved:
        get_conn().rollback()
        if result.newer_submission_id is not None:
            # A page drawn before the student's latest submit (Back, a second tab):
            # draft.js takes the newer id and saves again, once.
            return {"newer_submission": result.newer_submission_id}, 409
        return "", 409  # closed between the read above and the insert
    get_conn().commit()
    log_event(
        logger,
        "draft_saved",
        level=logging.DEBUG,
        assignment_id=assignment.id,
        student_id=user.id,
    )
    return "", 204


@bp.post("/results/<int:submission_id>/rating")
@login_required("student")
def rate_hint(submission_id: int) -> ResponseReturnValue:
    """Thumbs up or down on the hint of the student's own submission, once (FR-23)."""
    user = require_user()
    if get_submission_summary(get_conn(), user.id, submission_id) is None:
        abort(404)
    rating = request.form.get("rating", "")
    if rating not in HINT_RATINGS:
        abort(400)

    rating_id = insert_hint_rating(get_conn(), submission_id, user.id, rating)
    if rating_id is None and get_shown_hint(get_conn(), submission_id) is None:
        # No hint the student could have seen. A repeat rating is not an error: the
        # first one stays, and the page simply shows it.
        abort(404)
    get_conn().commit()
    if rating_id is not None:
        # Logging requirement: every hint rating, with internal ids only.
        log_event(
            logger,
            "hint_rated",
            rating_id=rating_id,
            submission_id=submission_id,
            student_id=user.id,
            rating=rating,
        )
    if request.headers.get("HX-Request") == "true":
        # htmx replaces only the rating box; no navigation (ticket 121).
        return render_template(
            "_hint_rating.html",
            submission_id=submission_id,
            hint=get_shown_hint(get_conn(), submission_id),
        )
    return redirect(url_for("student.view_results", submission_id=submission_id), 303)


@dataclass(frozen=True)
class ResultSnapshot:
    summary: SubmissionSummary
    status: SubmissionStatus
    hint: ShownHint | None
    hint_state: "HintView"
    page: "PageState"


def _hint_state_for(
    user_id: int,
    submission_id: int,
    summary: SubmissionSummary,
    has_failures: bool,
    hint: ShownHint | None,
) -> "HintView":
    return _hint_state(
        user_id,
        submission_id,
        language(get_settings(), summary.language),
        has_failures=has_failures,
        shown=hint is not None,
        assignment_hints_enabled=summary.assignment_hints_enabled,
    )


def _result_snapshot(user_id: int, submission_id: int) -> ResultSnapshot:
    """Access check plus everything the page and the poll route both decide on."""
    summary = get_submission_summary(get_conn(), user_id, submission_id)
    if summary is None:
        abort(404)
    status = get_submission_status(get_conn(), submission_id)
    if status is None:
        abort(404)
    results = status.test_results or []
    has_failures = status.status == "done" and any(
        r.outcome != "passed" for r in results
    )
    hint = get_shown_hint(get_conn(), submission_id)
    hint_state = _hint_state_for(user_id, submission_id, summary, has_failures, hint)
    if hint is None and hint_state.state == "unavailable":
        # The hint row may have been stored between the two reads above: the state then
        # reads "no hint will come" for a hint that has come, and the page would keep
        # saying so. Ask once more.
        hint = get_shown_hint(get_conn(), submission_id)
        if hint is not None:
            hint_state = _hint_state_for(
                user_id, submission_id, summary, has_failures, hint
            )
    age_seconds = (datetime.now(UTC) - summary.created_at).total_seconds()
    page = page_state(status.status, age_seconds, hint_state.state, hint is not None)
    return ResultSnapshot(summary, status, hint, hint_state, page)


@bp.get("/results/<int:submission_id>/poll")
@login_required("student")
def poll_results(submission_id: int) -> ResponseReturnValue:
    """Tells the waiting page what to do (ticket 022): nothing (204), swap the hint
    area when only the hint changed (121), swap the result in when the check moved on
    (122), else reload. No log line: thirty students poll
    every web.poll_interval_s."""
    snapshot = _result_snapshot(require_user().id, submission_id)
    shown = request.args.get("shown", "")
    if shown == snapshot.page.token:
        return "", 204
    if only_the_hint_changed(shown, snapshot.page.token):
        # The hint arrived (or will not): swap the hint box and the test rows, leave
        # the editor alone (ticket 121).
        context = _results_context(submission_id)
        return render_template("_result_live.html", **context)
    if was_waiting_for_the_check(shown):
        # The check moved on: still waiting (queued to running, slow, stopped) or
        # finished. Swap the status, the results and the code area (ticket 122).
        context = _results_context(submission_id)
        return render_template("_result_checked.html", **context)
    return "", 200, {"HX-Refresh": "true"}


def _case_rows(results: list[JudgeResult], assignment_id: int) -> list[CaseRow]:
    """The visible cases as the page shows them; visibility is testcases.visible_case.

    A case hidden since it ran still gets a row with its name and outcome, but no
    detail. Input and expected output come from the current tests; a case gone from
    them keeps only what the program printed.
    """
    assignment = get_assignment(get_conn(), assignment_id)
    current = cases_by_name(assignment.test_file) if assignment else {}
    max_chars = get_settings().submissions.result_output_max_chars
    # A web result's output is the harness's answer line: never shown as printed text.
    web_assignment = _kind(_stored_tests(assignment_id)) == "http"
    rows = []
    for r in results:
        if r.hidden:
            continue
        case = visible_case(r, current)
        output = r.output
        cut = output is not None and len(output) > max_chars
        if output is not None and cut:
            output = output[:max_chars]
        # A build that failed never ran the program, so there is no output to show.
        if r.outcome == "compile_error":
            output = None
        detail = None
        if isinstance(case, Case):
            diff = None
            if r.outcome == "failed" and r.output is not None:
                diff = first_difference(r.output, case.expected_output)
            detail = CaseDetail(
                case.input, case.expected_output, output, cut, False, first_diff=diff
            )
        elif isinstance(case, HttpCase):
            # The stored answer line is judged whole, not the page's cut copy of it.
            web = web_case_view(case, r.outcome, r.output, max_chars)
            detail = CaseDetail(None, None, None, False, False, web=web)
        elif r.name not in current and not web_assignment:
            detail = CaseDetail(None, None, output, cut, changed=True)
        rows.append(
            CaseRow(
                name=r.name,
                outcome=r.outcome,
                duration_ms=r.duration_ms,
                peak_memory_kb=r.peak_memory_kb,
                detail=detail,
            )
        )
    return rows


def _segments(results: list[JudgeResult]) -> list[str]:
    """One mark per test for the bar of the score: "pass", "fail" (wrong output) or
    "halt" (a crash or a broken limit). The visible tests come in their order, then the
    hidden ones, passed first, so the bar says how many hidden tests passed and never
    which one (D39)."""
    marks = {"passed": "pass", "failed": "fail"}
    visible = [marks.get(r.outcome, "halt") for r in results if not r.hidden]
    hidden = sorted(
        (marks.get(r.outcome, "halt") for r in results if r.hidden),
        key=lambda mark: mark != "pass",
    )
    return visible + hidden


def _seconds_ago(moment: datetime) -> tuple[str, int]:
    """("s", 10), ("min", 5), ("h", 3) or ("d", 2): the unit and amount for "pre ..."."""
    seconds = max(0, int((datetime.now(UTC) - moment).total_seconds()))
    if seconds < 60:
        return "s", seconds
    return ago_parts(seconds // 60)


def _next_task(student_id: int, assignment: AssignmentPage) -> CourseAssignment | None:
    """The next open assignment of the predmet this student has not solved: the Danas
    group first, then the older unsolved ones, as the predmet page lists them. None
    when there is none."""
    rows = get_course_assignments(get_conn(), student_id, assignment.class_id)
    groups = group_assignments(rows, school_today(get_settings()), _school_zone())
    for row in [*groups.today, *groups.earlier_unsolved]:
        if row.open and not row.solved and row.id != assignment.id:
            return row
    return None


def _hint_choices(cases: list[CaseRow], hidden_failed: bool) -> tuple[list[str], bool]:
    """What a student can pick for a hint (FR-87): the visible failing tests and
    whether "hidden tests" is one of them. Nothing when there is no choice to make,
    that is, fewer than two options besides "any test". A visible test named like the
    hidden-tests marker makes the server refuse both that test and "hidden tests", so
    both are left out."""
    # An empty name would post "", the value of "any test"; repeated names are one choice.
    names = list(
        dict.fromkeys(
            c.name
            for c in cases
            if c.outcome != "passed" and c.name not in ("", HINT_CHOICE_HIDDEN)
        )
    )
    hidden = hidden_failed and all(c.name != HINT_CHOICE_HIDDEN for c in cases)
    if len(names) + (1 if hidden else 0) < 2:
        return [], False
    return names, hidden


def _case_to_open(cases: list[CaseRow], hinted: str | None) -> int | None:
    """Which row starts open (FR-57): the test the shown hint names, else the first
    visible one that did not pass. Only rows with detail can fold open. One test, so
    the page does not open on a wall of text."""
    foldable = [i for i, case in enumerate(cases) if case.detail is not None]
    for i in foldable:
        if hinted is not None and cases[i].name == hinted:
            return i
    for i in foldable:
        if cases[i].outcome != "passed":
            return i
    return None


@bp.get("/results/<int:submission_id>")
@login_required("student")
def view_results(submission_id: int) -> ResponseReturnValue:
    return _render_results(submission_id)


@dataclass(frozen=True)
class Refusal:
    """A submit from this result page that was refused (FR-72): the code the editor
    shows again, the stable error code (as on S-5), the HTTP status, and the language
    the student had picked (None: the attempt's)."""

    code: str
    error: str
    status: int
    wait_s: int = 0
    language: str | None = None


def _render_results(
    submission_id: int,
    refused: Refusal | None = None,
    assignment_open: bool | None = None,
) -> ResponseReturnValue:
    """S-6. With `refused`, the same page again with the reason above the editor and
    the typed code in it. `assignment_open` False says the assignment closed meanwhile
    (the row read here may still say open)."""
    context = _results_context(submission_id, refused, assignment_open)
    response = render_template("results.html", **context)
    return response, refused.status if refused else 200


def _results_context(
    submission_id: int,
    refused: Refusal | None = None,
    assignment_open: bool | None = None,
) -> dict[str, Any]:
    """Everything the result page and its fragments are drawn from (one place, so the
    poll route's fragments can never differ from the page)."""
    user = require_user()
    snapshot = _result_snapshot(user.id, submission_id)
    summary = snapshot.summary
    status = snapshot.status
    hint = snapshot.hint
    hint_state = snapshot.hint_state
    page = snapshot.page
    submitted_in = language(get_settings(), summary.language)

    results = status.test_results or []
    cases = _case_rows(results, summary.assignment_id)
    hidden = [r for r in results if r.hidden]
    # D39: hidden cases reach the page only as aggregates. The largest values say how
    # heavy the hidden cases were without saying which one or what it was.
    measured_hidden = [r for r in hidden if r.peak_memory_kb is not None]
    hidden_max_ms = max((r.duration_ms for r in measured_hidden), default=None)
    hidden_max_kb = max(
        (r.peak_memory_kb for r in measured_hidden if r.peak_memory_kb is not None),
        default=None,
    )
    hidden_failed = any(r.outcome != "passed" for r in hidden)
    hint_choices, hint_choice_hidden = _hint_choices(cases, hidden_failed)
    assignment = get_assignment_for_student(get_conn(), summary.assignment_id, user.id)
    if assignment is None:
        abort(404)
    if assignment_open is False:
        assignment = replace(assignment, open=False)
    school_zone = ZoneInfo(get_settings().llm.budget_timezone)
    passed = sum(1 for r in results if r.outcome == "passed")
    all_passed = status.status == "done" and len(results) > 0 and passed == len(results)
    # FR-72: the code is an editor while there is something to fix and the assignment
    # takes submissions. Decided here once; the template only draws it.
    editable = (
        assignment.open
        and bool(_class_languages(assignment))
        and (status.status == "failed" or (status.status == "done" and not all_passed))
    )
    # FR-110: an editor opens with the student's newer draft, as S-5 does; the
    # read-only code is always the attempt's own.
    draft = None
    latest = None
    if editable:
        latest = get_latest_submission(get_conn(), user.id, summary.assignment_id)
    if editable and refused is None:
        draft = draft_to_show(
            get_code_draft(get_conn(), user.id, summary.assignment_id), latest
        )
    shown_code = summary.code
    shown_language = summary.language
    if refused is not None:
        shown_code = refused.code
        shown_language = refused.language or summary.language
    elif draft is not None:
        shown_code = draft.code
        shown_language = draft.language
    allowed = _class_languages(assignment)
    chosen = starting_language(allowed, shown_language)
    # The assignment may have closed since the form was sent: the code then stays
    # read-only whatever the reason was, and the page says why nothing was submitted.
    refusal_error = None
    if refused is not None:
        refusal_error = refused.error if assignment.open else "closed"
    max_code_chars = get_settings().submissions.max_code_chars
    # A refusal is the answer to a POST: a reload would send it again, so the page
    # does not reload itself then. draft.js saves the typed code as the draft (FR-110).
    polling = page.waiting and refused is None
    open_case = _case_to_open(cases, hint.target_test if hint else None)
    error_by_case, loose_errors = place_error_messages(
        visible_error_messages(status.test_results or []), cases, open_case
    )
    return dict(
        **_task_context(summary.assignment_id),
        submission_id=submission_id,
        segments=_segments(results),
        attempts_total=len(get_attempts(get_conn(), user.id, summary.assignment_id)),
        checked_ago=_seconds_ago(summary.created_at),
        next_task=_next_task(user.id, assignment) if all_passed else None,
        all_passed=all_passed,
        editable=editable,
        error=refusal_error,
        wait_s=refused.wait_s if refused else 0,
        code=shown_code,
        sent_length=thousands(len(shown_code)),
        languages=allowed,
        chosen_language=chosen,
        max_code_chars=max_code_chars,
        max_code_chars_text=thousands(max_code_chars),
        summary=summary,
        status=status.status,
        cases=cases,
        open_case=open_case,
        total=len(results),
        passed=passed,
        hidden_total=len(hidden),
        hidden_max_ms=hidden_max_ms,
        hidden_max_kb=hidden_max_kb,
        hidden_passed=sum(1 for r in hidden if r.outcome == "passed"),
        error_by_case=error_by_case,
        loose_errors=loose_errors,
        # The note under a crash names Python only for a language whose crash
        # messages Python prints.
        python_errors=submitted_in.error_style == "python",
        submitted_in=submitted_in,
        hint=hint,
        hint_choices=hint_choices,
        hint_choice_hidden=hint_choice_hidden,
        hint_choice_field=HINT_CHOICE_FIELD,
        hint_select_field=HINT_SELECT_FIELD,
        hint_choice_hidden_value=HINT_CHOICE_HIDDEN,
        hint_state=hint_state.state,
        hints_left=hint_state.left_today,
        solved_attempt=hint_state.solved_attempt,
        hints_daily_limit=get_settings().hints.daily_limit_per_student,
        refresh_seconds=refresh_seconds(get_settings()) if polling else None,
        poll_url=url_for(
            "student.poll_results", submission_id=submission_id, shown=page.token
        )
        if polling
        else None,
        assignment=assignment,
        attempt=summary.attempt,
        submitted_when=when_text(summary.created_at, school_zone),
        code_markup=code_html(
            shown_code,
            chosen.highlight if refused or draft else submitted_in.highlight,
        ),
        # The head line describes the attempt; a draft in the editor is not it.
        lines_text=lines_label(summary.code if draft else shown_code),
        wait_slow=page.slow,
        wait_stopped=page.stopped,
        wait_phase_ms=int(time.time() * 1000) % WAIT_DOTS_CYCLE_MS,
        **_draft_context(
            summary.assignment_id, draft, latest, unsaved=refusal_error is not None
        ),
    )


# --- hints on request (D47) -------------------------------------------------------------

HintState = Literal[
    "none",
    "available",
    "daily_limit",
    "pending",
    "unavailable",
    "already_solved",
    "hints_off",
]


@dataclass(frozen=True)
class HintView:
    state: HintState
    left_today: int
    solved_attempt: int | None = None


def _hints_enabled() -> bool:
    settings = get_settings()
    return bool(settings.llm.provider) and settings.hints.daily_limit_per_student > 0


def _hint_state(
    student_id: int,
    submission_id: int,
    submitted_in: Language,
    has_failures: bool,
    shown: bool,
    assignment_hints_enabled: bool,
) -> HintView:
    """What the results page offers about the hint, besides a hint already shown.

    none         nothing to offer: all passed, not checked yet, hints off for the whole
                 service (no LLM provider or a daily limit of 0), no hints
                 in the submission's language (no hint prompt yet), or shown
    available    the button, with how many are left today
    daily_limit  failures, not asked yet, but no hints left today
    pending      asked, the answer may still come: the page keeps refreshing
    unavailable  asked, but no hint will come (failed, rejected by the leak check,
                 cost cap, or the wait ran out). Students never see why.
    already_solved  another attempt passed everything (FR-37), so no hint comes, even
                 for a request made before the solve (the worker skips those too)
    hints_off    failures, not asked yet, and the teacher turned hints off for the
                 assignment (FR-96). A request made before that is still answered,
                 so pending and unavailable come first.
    """
    settings = get_settings()
    conn = get_conn()
    left = max(
        0,
        settings.hints.daily_limit_per_student
        - count_hint_requests_today(conn, student_id, settings.llm.budget_timezone),
    )
    if shown or not has_failures or not _hints_enabled() or not submitted_in.has_hints:
        return HintView("none", left)
    solved_attempt = solving_attempt(conn, student_id, submission_id)
    if solved_attempt is not None:
        return HintView("already_solved", left, solved_attempt)
    if has_hint_request(conn, submission_id):
        if is_hint_pending(conn, submission_id, settings.hints.pending_timeout_s):
            return HintView("pending", left)
        return HintView("unavailable", left)
    if not assignment_hints_enabled:
        return HintView("hints_off", left)
    if left == 0:
        return HintView("daily_limit", left)
    return HintView("available", left)


@bp.post("/results/<int:submission_id>/hint")
@login_required("student")
def request_hint(submission_id: int) -> ResponseReturnValue:
    """The student asks for a hint on one of their checked submissions (D47)."""
    user = require_user()
    if not _hints_enabled():
        abort(404)
    summary = get_submission_summary(get_conn(), user.id, submission_id)
    if summary is None:
        abort(404)
    if not language(get_settings(), summary.language).has_hints:
        # No prompt for this language yet: the Python one must never see its code.
        abort(404)

    settings = get_settings()
    choice = parse_hint_choice(
        request.form.get(HINT_CHOICE_FIELD) or request.form.get(HINT_SELECT_FIELD, "")
    )
    result: HintRequestResult = "not_allowed"
    if choice is not None:
        result = request_hint_for_submission(
            get_conn(),
            user.id,
            submission_id,
            settings.hints.daily_limit_per_student,
            settings.llm.budget_timezone,
            choice,
        )
        get_conn().commit()
    # Logging requirement: ids, a fixed reason and the kind of choice only. A test's
    # name can describe its input, so it stays in the database (FR-87).
    choice_kind = "invalid" if choice is None else choice.kind
    if result == "requested":
        log_event(
            logger,
            "hint_requested",
            submission_id=submission_id,
            student_id=user.id,
            choice=choice_kind,
        )
    else:
        log_event(
            logger,
            "hint_request_refused",
            submission_id=submission_id,
            student_id=user.id,
            reason=result,
            choice=choice_kind,
        )
    # Refusals need no message of their own: the results page shows the state.
    return redirect(url_for("student.view_results", submission_id=submission_id), 303)


# --- own password (D46) -------------------------------------------------------------------


@bp.route("/password", methods=["GET", "POST"])
@login_required("student")
def change_password() -> ResponseReturnValue:
    """The student replaces a password someone else chose. Forced after the first
    login and after every reset; also open at any other time."""
    if request.method == "GET":
        return render_template("change_password.html", problem=None)

    user = require_user()
    current = request.form.get("current_password", "")
    new = request.form.get("password", "")
    problem = password_form_problem(new, request.form.get("confirmation", ""))
    stored_hash = get_student_password_hash(get_conn(), user.id)
    if stored_hash is None or not verify_password(stored_hash, current):
        problem = "wrong_current_password"
    elif problem is None and new == current:
        problem = "same_as_current"
    if problem is not None:
        return render_template("change_password.html", problem=problem), 400

    change_own_student_password(get_conn(), user.id, hash_password(new))
    get_conn().commit()
    password_changed()
    log_event(logger, "student_password_changed", student_id=user.id)
    return redirect(url_for("student.dashboard"), 303)
