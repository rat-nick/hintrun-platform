"""Teacher routes of the assignment form's story and solution buttons (FR-119, FR-120,
ticket 190): "Pretvori u priču" / "Promeni priču" on step 1 and "Generiši rešenje" on
step 2.

A run is queued from what is stored and works in the worker. Nothing in the assignment
changes until the teacher accepts the result: then it is saved and kept as a version of
the step (FR-118). Built like `check_routes`, whose helpers it uses.
"""

import logging

from flask import Blueprint, render_template, request, url_for
from flask.typing import ResponseReturnValue

from hintrun import assignment_steps
from hintrun.assignment_ai.answer import exactly_storable, one_line
from hintrun.assignment_ai.changes import (
    SOLUTION_STEP,
    TEXT_STEP,
    record_ai_change,
    step_fields,
)
from hintrun.assignment_ai.own_check_action import NoLanguageNotesError
from hintrun.assignment_ai.proposals import (
    RESTORY_ACCEPTED,
    SOLVE_ACCEPTED,
    SolvePanel,
    StoryPanel,
    restory_request,
    same_text,
    solve_panel,
    story_panel,
)
from hintrun.assignment_ai.queue import (
    AiRunRefused,
    close_open_runs,
    close_run,
    queue_ai_run,
)
from hintrun.assignment_ai.solve_action import SolveRequestRefusedError, solve_request
from hintrun.assignment_ai.tests_action import NotStdinError
from hintrun.assignment_ai.tools import UnknownLanguageError
from hintrun.check_routes import (
    _assignment_or_404,
    _back,
    _open_run,
    _stdin_assignment_or_404,
    _waiting_fragment,
)
from hintrun.reference_checks import queue_reference_check
from hintrun.request_context import (
    current_staff,
    get_conn,
    get_settings,
    is_confirmed,
    staff_guard,
)
from hintrun.structured_logging import log_event
from hintrun.teacher_db import TeacherAssignment
from hintrun.teacher_routes import MAX_DESCRIPTION_CHARS, _first_visible_case
from hintrun.testcases import TestKind, stored_kind

bp = Blueprint("proposals", __name__, url_prefix="/teacher")
logger = logging.getLogger(__name__)


@bp.before_request
def teachers_only() -> ResponseReturnValue | None:
    return staff_guard()


def story_panel_of(found: TeacherAssignment) -> StoryPanel:
    return story_panel(
        get_conn(), get_settings(), found.id, description=found.description
    )


def solve_panel_of(found: TeacherAssignment) -> SolvePanel:
    return solve_panel(
        get_conn(),
        get_settings(),
        found.id,
        has_text=found.description.strip() != "",
    )


# --- "Pretvori u priču" / "Promeni priču" ----------------------------------------------


def _posted_theme() -> str | None:
    """The theme as typed: one line, cut at the configured length; None when blank or
    not storable as typed."""
    theme = one_line(
        request.form.get("story_theme", ""),
        get_settings().assignment_ai.restory_theme_max_chars,
    )
    if not theme or not exactly_storable(theme):
        return None
    return theme


@bp.post("/assignment/<int:assignment_id>/restory/run")
def run_restory(assignment_id: int) -> ResponseReturnValue:
    """Queue a run of the "restory" action on the stored title and text. A new run
    closes the result of the earlier ones."""
    found = _assignment_or_404(assignment_id)
    panel = story_panel_of(found)
    if panel.blocked is not None:
        return _back(found.id, assignment_steps.TEXT, f"check-blocked-{panel.blocked}")
    kind: TestKind = stored_kind(found.test_file) or "stdin"
    try:
        queue_ai_run(
            get_conn(),
            found.id,
            current_staff().id,
            "restory",
            restory_request(
                title=found.title,
                description=found.description,
                kind=kind,
                theme=_posted_theme(),
            ),
            settings=get_settings(),
        )
    except AiRunRefused as refused:
        get_conn().rollback()
        return _back(found.id, assignment_steps.TEXT, f"check-blocked-{refused.reason}")
    close_open_runs(get_conn(), found.id, "restory")
    get_conn().commit()
    return _back(found.id, assignment_steps.TEXT)


@bp.get("/assignment/<int:assignment_id>/restory/panel")
def restory_poll(assignment_id: int) -> ResponseReturnValue:
    """The waiting line alone; when the run has ended, the page is loaded again."""
    found = _assignment_or_404(assignment_id)
    if not story_panel_of(found).waiting:
        return "", 200, {"HX-Refresh": "true"}
    return _waiting_fragment(
        "restory", url_for("proposals.restory_poll", assignment_id=found.id)
    )


@bp.post("/assignment/<int:assignment_id>/restory/<int:run_id>/accept")
def accept_restory(assignment_id: int, run_id: int) -> ResponseReturnValue:
    """ "Prihvati priču": the run's text becomes the text, only while the stored text is
    still the one the run was made from (and the one on the page, when it was posted:
    typing not yet saved is not overwritten). The change is kept (FR-118)."""
    found = _assignment_or_404(assignment_id)
    run = _open_run(found, run_id, "restory")
    conn = get_conn()
    conn.execute("SELECT 1 FROM assignments WHERE id = %s FOR UPDATE", (found.id,))
    before = step_fields(conn, found.id, TEXT_STEP)
    asked = str(run.request.get("description", ""))
    posted = request.form.get("description")
    if not same_text(before["description"], asked) or (
        posted is not None and not same_text(posted, asked)
    ):
        conn.rollback()
        return _back(found.id, assignment_steps.TEXT, "story-stale")
    text = str((run.result or {})["text"])
    if len(text) > MAX_DESCRIPTION_CHARS:
        conn.rollback()
        return _back(found.id, assignment_steps.TEXT, "check-too_long")
    conn.execute(
        "UPDATE assignments SET description = %s WHERE id = %s", (text, found.id)
    )
    change_id = record_ai_change(
        conn,
        assignment_id=found.id,
        run_id=run.id,
        step=TEXT_STEP,
        action=RESTORY_ACCEPTED,
        before=before,
        after={**before, "description": text},
        teacher_id=current_staff().id,
    )
    close_run(conn, run.id)
    conn.commit()
    log_event(
        logger,
        "ai_restory_accepted",
        assignment_id=found.id,
        actor_id=current_staff().id,
        run_id=run.id,
    )
    return _back(found.id, assignment_steps.TEXT, f"story-accepted-{change_id}")


@bp.post("/assignment/<int:assignment_id>/restory/<int:run_id>/ignore")
def ignore_restory(assignment_id: int, run_id: int) -> ResponseReturnValue:
    """ "Zanemari": the result goes away; nothing in the text changes."""
    found = _assignment_or_404(assignment_id)
    run = _open_run(found, run_id, "restory")
    close_run(get_conn(), run.id)
    get_conn().commit()
    log_event(
        logger,
        "ai_restory_ignored",
        assignment_id=found.id,
        actor_id=current_staff().id,
        run_id=run.id,
    )
    return _back(found.id, assignment_steps.TEXT)


# --- "Generiši rešenje" ----------------------------------------------------------------


@bp.post("/assignment/<int:assignment_id>/solve/run")
def run_solve(assignment_id: int) -> ResponseReturnValue:
    """Queue a run of the "solve" action from the stored title, text, language, limits
    and the first visible test. A new run closes the result of the earlier ones."""
    found = _stdin_assignment_or_404(assignment_id)
    panel = solve_panel_of(found)
    if panel.blocked is not None:
        return _back(
            found.id, assignment_steps.SOLUTION, f"check-blocked-{panel.blocked}"
        )
    case = _first_visible_case(found)
    try:
        run_request = solve_request(
            get_settings(),
            title=found.title,
            description=found.description,
            language=found.reference_language,
            time_limit_ms=found.time_limit_ms,
            memory_limit_mb=found.memory_limit_mb,
            example=None if case is None else (case.input, case.expected_output),
        )
        queue_ai_run(
            get_conn(),
            found.id,
            current_staff().id,
            "solve",
            run_request,
            settings=get_settings(),
        )
    except (
        NotStdinError,
        UnknownLanguageError,
        NoLanguageNotesError,
        SolveRequestRefusedError,
    ):
        get_conn().rollback()
        return _back(found.id, assignment_steps.SOLUTION, "check-blocked-solve_refused")
    except AiRunRefused as refused:
        get_conn().rollback()
        return _back(
            found.id, assignment_steps.SOLUTION, f"check-blocked-{refused.reason}"
        )
    close_open_runs(get_conn(), found.id, "solve")
    get_conn().commit()
    return _back(found.id, assignment_steps.SOLUTION)


@bp.get("/assignment/<int:assignment_id>/solve/panel")
def solve_poll(assignment_id: int) -> ResponseReturnValue:
    found = _stdin_assignment_or_404(assignment_id)
    if not solve_panel_of(found).waiting:
        return "", 200, {"HX-Refresh": "true"}
    return _waiting_fragment(
        "solve", url_for("proposals.solve_poll", assignment_id=found.id)
    )


@bp.post("/assignment/<int:assignment_id>/solve/<int:run_id>/accept")
def accept_solve(assignment_id: int, run_id: int) -> ResponseReturnValue:
    """ "Prihvati rešenje": the run's program and language replace the solution as one
    change (FR-118); the solution is checked on every test again (FR-82). A solution
    already there is replaced only after the teacher confirmed."""
    found = _stdin_assignment_or_404(assignment_id)
    run = _open_run(found, run_id, "solve")
    back_url = url_for(
        "teacher.edit_step", assignment_id=found.id, step=assignment_steps.SOLUTION
    )
    if (found.reference_solution or "").strip() and not is_confirmed():
        return render_template(
            "confirm.html",
            action="accept_solution",
            assignment=found,
            plan=None,
            post_url=url_for(
                "proposals.accept_solve", assignment_id=found.id, run_id=run.id
            ),
            fields={},
            back_url=back_url,
        )
    conn = get_conn()
    conn.execute("SELECT 1 FROM assignments WHERE id = %s FOR UPDATE", (found.id,))
    before = step_fields(conn, found.id, SOLUTION_STEP)
    after = {
        **before,
        "reference_solution": str((run.result or {})["code"]),
        "reference_language": str(run.request["language"]),
    }
    conn.execute(
        "UPDATE assignments SET reference_solution = %s, reference_language = %s "
        "WHERE id = %s",
        (after["reference_solution"], after["reference_language"], found.id),
    )
    change_id = record_ai_change(
        conn,
        assignment_id=found.id,
        run_id=run.id,
        step=SOLUTION_STEP,
        action=SOLVE_ACCEPTED,
        before=before,
        after=after,
        teacher_id=current_staff().id,
    )
    queue_reference_check(conn, found.id)
    close_run(conn, run.id)
    conn.commit()
    log_event(
        logger,
        "ai_solve_accepted",
        assignment_id=found.id,
        actor_id=current_staff().id,
        run_id=run.id,
        replaced=bool((before["reference_solution"] or "").strip()),
    )
    return _back(found.id, assignment_steps.SOLUTION, f"solution-accepted-{change_id}")


@bp.post("/assignment/<int:assignment_id>/solve/<int:run_id>/ignore")
def ignore_solve(assignment_id: int, run_id: int) -> ResponseReturnValue:
    """ "Zanemari": the result goes away; nothing in the assignment changes."""
    found = _stdin_assignment_or_404(assignment_id)
    run = _open_run(found, run_id, "solve")
    close_run(get_conn(), run.id)
    get_conn().commit()
    log_event(
        logger,
        "ai_solve_ignored",
        assignment_id=found.id,
        actor_id=current_staff().id,
        run_id=run.id,
    )
    return _back(found.id, assignment_steps.SOLUTION)
