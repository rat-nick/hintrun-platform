"""Teacher pages for assignment drafts (FR-90, D67, ticket 099): ask for one, follow it,
open it in the assignment form.

A draft is never an assignment: its page only links to the new-assignment form filled
with it, and nothing is saved until the teacher saves that form. Access follows D40:
another teacher's draft looks like a missing one. Logs carry internal IDs only, never
the topic (the teacher's words may name a student).
"""

import logging
from dataclasses import dataclass
from decimal import Decimal

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from markupsafe import Markup
from pydantic import ValidationError

from hintrun.code_view import code_html
from hintrun.drafts.bans import uses_from_outcome
from hintrun.drafts.contract import Draft, DraftBudgetExceeded
from hintrun.drafts.pages import (
    StepRow,
    drafts_off_reason,
    has_waiting_draft,
    list_steps,
    lock_teacher,
    visible_draft,
)
from hintrun.drafts.queue import (
    ForbiddenProblem,
    StoredDraft,
    forbidden_names,
    forbidden_problem,
    queue_draft,
    topic_problem,
)
from hintrun.languages import Language, allowed_languages, language, names_of_kind
from hintrun.page_state import PageState, page_state, refresh_seconds
from hintrun.request_context import (
    current_staff,
    get_conn,
    get_settings,
    staff_guard,
)
from hintrun.structured_logging import log_event
from hintrun.teacher_db import TeacherClass, get_class
from hintrun.testcases import (
    HttpTestFile,
    TestKind,
    parse_stdin_test_file,
    parse_test_file,
)
from hintrun.web_result import WebCaseView, web_example_view

bp = Blueprint("draft", __name__, url_prefix="/teacher")
logger = logging.getLogger(__name__)


@bp.before_request
def teachers_only() -> ResponseReturnValue | None:
    return staff_guard()


def _class_or_404(class_id: int) -> TeacherClass:
    staff = current_staff()
    found = get_class(get_conn(), class_id, staff.id, staff.is_admin)
    if found is None:
        abort(404)
    return found


def _optional_class(raw: str | None) -> TeacherClass | None:
    """The class a draft page was opened from (`?kurs=`), if it is one the viewer sees.
    Drafts belong to the teacher, not to a class, so the page needs it only to know
    which class's form "Napravi zadatak iz nacrta" opens."""
    if raw is None or not raw.isdecimal() or len(raw) > 18:
        return None
    staff = current_staff()
    return get_class(get_conn(), int(raw), staff.id, staff.is_admin)


def _language_groups(found: TeacherClass) -> list[tuple[str, list[Language]]]:
    """The class's allowed languages by kind, stdin first (FR-75): a web profile is
    offered only when the school has one. The class's list applies within a kind; a
    class that allows none of that kind gets all of it (FR-75's fallback)."""
    settings = get_settings()
    groups: list[tuple[TestKind, list[Language]]] = [
        (kind, allowed_languages(settings, found.languages, kind))
        for kind in ("stdin", "http")
        if names_of_kind(settings, kind)
    ]
    return [(kind, langs) for kind, langs in groups if langs]


@dataclass(frozen=True)
class DraftForm:
    """What the request form holds: empty, or as posted, so a refused post keeps it."""

    topic: str = ""
    chosen: str | None = None
    story: bool = False
    forbidden_text: str = ""


def _render_new(
    found: TeacherClass,
    form: DraftForm,
    *,
    problem: str | None = None,
    forbidden: ForbiddenProblem | None = None,
    status: int = 200,
) -> ResponseReturnValue:
    settings = get_settings()
    groups = _language_groups(found)
    languages = [lang for _kind, group in groups for lang in group]
    return (
        render_template(
            "teacher_draft_new.html",
            cls=found,
            topic=form.topic,
            problem=problem,
            max_chars=settings.drafts.topic_max_chars,
            languages=languages,
            groups=groups,
            chosen=form.chosen or languages[0].name,
            story=form.story,
            forbidden_text=form.forbidden_text,
            forbidden_problem=forbidden,
            max_names=settings.drafts.forbidden_max_names,
            off=drafts_off_reason(get_conn(), settings),
            waiting=has_waiting_draft(get_conn(), current_staff().id),
        ),
        status,
    )


@bp.get("/class/<int:class_id>/drafts/new")
def new_draft_form(class_id: int) -> ResponseReturnValue:
    return _render_new(_class_or_404(class_id), DraftForm())


@bp.post("/class/<int:class_id>/drafts/new")
def queue_new_draft(class_id: int) -> ResponseReturnValue:
    found = _class_or_404(class_id)
    settings = get_settings()
    allowed = [lang.name for _kind, group in _language_groups(found) for lang in group]
    form = DraftForm(
        topic=request.form.get("topic", "").replace("\r\n", "\n"),
        chosen=request.form.get("language", allowed[0]),
        # FR-98: anything but the story option is the default, no story.
        story=request.form.get("story") == "1",
        forbidden_text=request.form.get("forbidden", "").replace("\r\n", "\n"),
    )
    staff = current_staff()
    conn = get_conn()
    lock_teacher(conn, staff.id)
    # Refused before anything is queued: the form says why and keeps what was typed.
    if drafts_off_reason(conn, settings) is not None:
        conn.rollback()
        return _render_new(found, form, problem="off", status=409)
    if has_waiting_draft(conn, staff.id):
        conn.rollback()
        return _render_new(found, form, problem="waiting", status=409)
    names = forbidden_names(form.forbidden_text)
    banned = forbidden_problem(names, settings.drafts.forbidden_max_names)
    if form.chosen not in allowed:
        conn.rollback()
        unchosen = DraftForm(form.topic, None, form.story, form.forbidden_text)
        return _render_new(
            found, unchosen, problem="language", forbidden=banned, status=400
        )
    problem = topic_problem(form.topic, settings.drafts.topic_max_chars)
    if problem is not None or banned is not None:
        conn.rollback()
        return _render_new(found, form, problem=problem, forbidden=banned, status=400)
    draft_id = queue_draft(
        conn,
        staff.id,
        form.topic,
        language=form.chosen,
        ui_language=found.ui_language,
        topic_max_chars=settings.drafts.topic_max_chars,
        story=form.story,
        forbidden=names,
    )
    conn.commit()
    log_event(logger, "draft_requested", draft_id=draft_id, actor_id=staff.id)
    return redirect(url_for("draft.view_draft", draft_id=draft_id, kurs=found.id), 303)


@dataclass(frozen=True)
class CaseShown:
    name: str
    hidden: bool
    input: str
    expected_output: str
    # A web case: its requests and what they expect, instead of input and output.
    web: WebCaseView | None = None


@dataclass(frozen=True)
class DraftView:
    """A stored draft as the page shows it."""

    stored: StoredDraft
    page: PageState
    draft: Draft | None
    note: str
    cases: list[CaseShown] | None
    code_markup: Markup
    language_label: str
    # Web draft: the database SQL, highlighted (None for a stdin draft or no draft).
    database_markup: Markup | None
    steps: list[StepRow]
    cost: Decimal
    # "budget", "abandoned" or "other": the words are the template's.
    failure: str | None
    # An unverified draft whose reference uses banned names (FR-98, ticket 125): each
    # name with its lines, the reason the final check gave. Empty otherwise.
    banned_uses: list[tuple[str, list[int]]]


def _banned_uses(
    stored: StoredDraft, draft: Draft | None
) -> list[tuple[str, list[int]]]:
    """Why the final check refused an unverified draft's reference, if for banned
    names: what the job stored with the outcome. The page parses no code."""
    if draft is None or stored.verified or stored.outcome is None:
        return []
    return uses_from_outcome(stored.outcome)


def _parsed_web(draft: Draft) -> HttpTestFile | None:
    try:
        parsed = parse_test_file(draft.cases_yaml)
    except (ValueError, RecursionError):  # YAML nested too deeply
        return None
    return parsed if isinstance(parsed, HttpTestFile) else None


def _shown_web_cases(draft: Draft) -> list[CaseShown] | None:
    parsed = _parsed_web(draft)
    if parsed is None:
        return None
    max_chars = get_settings().submissions.result_output_max_chars
    return [
        CaseShown(c.name, c.hidden, "", "", web_example_view(c, max_chars))
        for c in parsed.cases
    ]


def _shown_cases(draft: Draft, web: bool) -> list[CaseShown] | None:
    """The draft's cases, or None when the file does not parse: an unverified draft
    can hold a broken one, and the page then shows the raw text."""
    if web:
        return _shown_web_cases(draft)
    try:
        parsed = parse_stdin_test_file(draft.cases_yaml)
    except (ValueError, RecursionError):  # YAML nested too deeply
        return None
    return [
        CaseShown(c.name, c.hidden, c.input, c.expected_output) for c in parsed.cases
    ]


def _failure_kind(reason: str | None) -> str | None:
    if reason is None:
        return None
    # Not budget_spent: that is an agent calling again after a refusal, a bug, and a
    # narrower topic would not help.
    if reason == DraftBudgetExceeded.__name__:
        return "budget"
    return "abandoned" if reason == "abandoned" else "other"


def _draft_view(stored: StoredDraft) -> DraftView:
    draft = None
    note = ""
    if stored.outcome is not None:
        note = str(stored.outcome.get("note", ""))
        raw = stored.outcome.get("draft")
        if raw is not None:
            try:
                draft = Draft.model_validate(raw)
            except ValidationError:
                draft = None  # stored by an older contract: shown as "no draft"
    # Age 0: a draft takes minutes and waits behind students, so the submission page's
    # "slow" (30 s) and "stop refreshing" (120 s) limits do not fit. The lease and the
    # attempt limit end a stuck draft (failed), which ends the polling.
    age = 0.0
    web = stored.language in names_of_kind(get_settings(), "http")
    parsed_web = _parsed_web(draft) if draft and web else None
    return DraftView(
        stored=stored,
        page=page_state(stored.status, age, "none", hint_shown=False),
        draft=draft,
        note=note,
        cases=_shown_cases(draft, web) if draft else None,
        code_markup=(
            code_html(
                draft.reference_solution,
                language(get_settings(), stored.language).highlight,
            )
            if draft
            else Markup("")
        ),
        language_label=language(get_settings(), stored.language).label,
        database_markup=(
            code_html(parsed_web.database, "sql", line_ids=False)
            if parsed_web
            else None
        ),
        steps=list_steps(get_conn(), stored.id),
        cost=stored.total_cost,
        failure=_failure_kind(stored.error_reason),
        banned_uses=_banned_uses(stored, draft),
    )


def _visible_or_404(draft_id: int) -> StoredDraft:
    staff = current_staff()
    found = visible_draft(get_conn(), draft_id, staff.id, staff.is_admin)
    if found is None:
        abort(404)
    return found


def _panel_token(view: DraftView) -> str:
    """What the panel shows: status, slow/stopped, number of steps (the page token
    alone does not change when the agent takes a step)."""
    return f"{view.page.token}.steps-{len(view.steps)}"


def _panel_context(view: DraftView) -> dict[str, object]:
    draft_id = view.stored.id
    from_class = _optional_class(request.args.get("kurs"))
    kurs = from_class.id if from_class else None  # None: url_for leaves it out
    return {
        "d": view,
        "from_class": from_class,
        "poll_url": url_for(
            "draft.draft_panel",
            draft_id=draft_id,
            kurs=kurs,
            shown=_panel_token(view),
        ),
        "currency": get_settings().llm.cost_currency,
    }


@bp.get("/draft/<int:draft_id>")
def view_draft(draft_id: int) -> ResponseReturnValue:
    view = _draft_view(_visible_or_404(draft_id))
    return render_template(
        "teacher_draft.html",
        refresh_seconds=refresh_seconds(get_settings()) if view.page.waiting else None,
        **_panel_context(view),
    )


@bp.get("/draft/<int:draft_id>/panel")
def draft_panel(draft_id: int) -> ResponseReturnValue:
    """The panel alone, which a waiting one swaps itself for every few seconds. A
    finished panel carries no hx- attribute, so the polling stops by itself. Nothing
    changed since the page's last answer: 204, and the page keeps its DOM."""
    view = _draft_view(_visible_or_404(draft_id))
    if request.args.get("shown") == _panel_token(view):
        return "", 204
    return render_template("_draft.html", **_panel_context(view))
