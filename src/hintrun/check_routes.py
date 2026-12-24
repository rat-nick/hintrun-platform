"""Teacher routes of the assignment form's two AI checks (FR-117, ticket 180):
"Proveri jasnoću teksta" on step 1 and "Proveri moje rešenje" on step 2.

A run is queued from what is stored (`checks.clarity_request`, `checks.own_check_request`)
and works in the worker. Nothing in the assignment changes until the teacher adds an
addition ("Dodaj u tekst", "Izmeni pa dodaj", "Dopuni tekst"): then it goes into the
text, is saved and is kept as a version of the step (FR-118). Another blueprint on the
teacher's url prefix, like `draft_routes`, so `teacher_routes` does not grow further.
"""

import logging
from typing import Any

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from psycopg.types.json import Jsonb

from hintrun import assignment_steps
from hintrun.assignment_ai.answer import exactly_storable
from hintrun.assignment_ai.changes import TEXT_STEP, record_ai_change, step_fields
from hintrun.assignment_ai.check_state import CLARITY_ADDED, OWN_CHECK_ADDED
from hintrun.assignment_ai.checks import (
    ClarityPanel,
    OwnCheckPanel,
    clarity_panel,
    clarity_request,
    insert_addition,
    own_check_panel,
    own_check_request,
)
from hintrun.assignment_ai.queue import (
    AiRunRefused,
    StoredAiRun,
    close_open_runs,
    close_run,
    get_ai_run,
    queue_ai_run,
)
from hintrun.request_context import current_staff, get_conn, get_settings, staff_guard
from hintrun.structured_logging import log_event
from hintrun.teacher_db import TeacherAssignment, get_assignment
from hintrun.teacher_routes import MAX_DESCRIPTION_CHARS, _reference_example_view
from hintrun.testcases import stored_kind

bp = Blueprint("checks", __name__, url_prefix="/teacher")
logger = logging.getLogger(__name__)


@bp.before_request
def teachers_only() -> ResponseReturnValue | None:
    return staff_guard()


def _assignment_or_404(assignment_id: int) -> TeacherAssignment:
    staff = current_staff()
    found = get_assignment(get_conn(), assignment_id, staff.id, staff.is_admin)
    if found is None:
        abort(404)
    return found


def _stdin_assignment_or_404(assignment_id: int) -> TeacherAssignment:
    found = _assignment_or_404(assignment_id)
    if stored_kind(found.test_file) == "http":
        abort(404)
    return found


def _back(
    assignment_id: int, step: str, notice: str | None = None
) -> ResponseReturnValue:
    url = url_for("teacher.edit_step", assignment_id=assignment_id, step=step)
    return redirect(f"{url}?ai={notice}" if notice else url, 303)


def clarity_panel_of(found: TeacherAssignment) -> ClarityPanel:
    return clarity_panel(
        get_conn(),
        get_settings(),
        found.id,
        has_text=found.description.strip() != "",
    )


def own_check_panel_of(found: TeacherAssignment) -> OwnCheckPanel:
    return own_check_panel(
        get_conn(),
        get_settings(),
        found.id,
        has_solution=(found.reference_solution or "").strip() != "",
        example_state=_reference_example_view(found).state,
    )


def _waiting_fragment(kind: str, poll_url: str) -> ResponseReturnValue:
    return (
        render_template("_check_waiting.html", kind=kind, poll_url=poll_url),
        200,
        {"Cache-Control": "no-store"},
    )


# --- "Proveri jasnoću teksta" ----------------------------------------------------------


@bp.post("/assignment/<int:assignment_id>/clarity/run")
def run_clarity(assignment_id: int) -> ResponseReturnValue:
    """Queue a run of the "clarity" action on the stored title and text. A new run
    closes the entries of the earlier ones."""
    found = _assignment_or_404(assignment_id)
    settings = get_settings()
    panel = clarity_panel_of(found)
    if panel.blocked is not None:
        return _back(found.id, assignment_steps.TEXT, f"check-blocked-{panel.blocked}")
    kind = stored_kind(found.test_file) or "stdin"
    try:
        queue_ai_run(
            get_conn(),
            found.id,
            current_staff().id,
            "clarity",
            clarity_request(
                title=found.title,
                description=found.description,
                kind=kind,
                language=found.reference_language if kind == "stdin" else None,
            ),
            settings=settings,
        )
    except AiRunRefused as refused:
        get_conn().rollback()
        return _back(found.id, assignment_steps.TEXT, f"check-blocked-{refused.reason}")
    close_open_runs(get_conn(), found.id, "clarity")
    get_conn().commit()
    return _back(found.id, assignment_steps.TEXT)


@bp.get("/assignment/<int:assignment_id>/clarity/panel")
def clarity_poll(assignment_id: int) -> ResponseReturnValue:
    """The waiting line alone; when the run has ended, the page is loaded again."""
    found = _assignment_or_404(assignment_id)
    if not clarity_panel_of(found).waiting:
        return "", 200, {"HX-Refresh": "true"}
    return _waiting_fragment(
        "clarity", url_for("checks.clarity_poll", assignment_id=found.id)
    )


def _open_run(found: TeacherAssignment, run_id: int, action: str) -> StoredAiRun:
    """The finished, unclosed run of `action` on this assignment, else 404."""
    run = get_ai_run(get_conn(), run_id)
    if (
        run is None
        or run.assignment_id != found.id
        or run.action != action
        or run.closed_at is not None
        or run.status != "done"
        or not run.result
    ):
        abort(404)
    return run


def _entry_of(run: StoredAiRun, index: int) -> dict[str, Any]:
    entries = (run.result or {}).get("entries", [])
    if index >= len(entries) or entries[index].get("state"):
        abort(404)
    entry: dict[str, Any] = entries[index]
    return entry


def _mark_entry(run_id: int, index: int, state: str) -> None:
    get_conn().execute(
        "UPDATE assignment_ai_runs SET result = jsonb_set(result, %s::text[], %s) "
        "WHERE id = %s",
        (["entries", str(index), "state"], Jsonb(state), run_id),
    )


def _added_text(index: int, stored: str) -> str:
    """The addition as the teacher left it in the entry's own box, else as proposed."""
    posted = request.form.get(f"addition-{index}", "").replace("\r\n", "\n").strip()
    return posted or stored


def _add_to_text(
    found: TeacherAssignment,
    run: StoredAiRun,
    *,
    addition: str,
    insert_at: int | None,
    after: str | None,
    action: str,
) -> int | None:
    """Put the addition into the text, save it and keep the change (FR-118). The text is
    the one on the page when it was posted (what the teacher sees, saved or not), else
    the stored one. Returns the change's id, or None when the result would be longer
    than a text may be. The caller owns the transaction."""
    conn = get_conn()
    conn.execute("SELECT 1 FROM assignments WHERE id = %s FOR UPDATE", (found.id,))
    before = step_fields(conn, found.id, TEXT_STEP)
    current = request.form.get("description")
    base = before["description"] if current is None else current.replace("\r\n", "\n")
    text = insert_addition(
        base,
        addition,
        insert_at=insert_at,
        after=after,
        checked_text=str(run.request.get("description", "")),
    )
    if len(text) > MAX_DESCRIPTION_CHARS:
        return None
    conn.execute(
        "UPDATE assignments SET description = %s WHERE id = %s", (text, found.id)
    )
    return record_ai_change(
        conn,
        assignment_id=found.id,
        run_id=run.id,
        step=TEXT_STEP,
        action=action,
        # The text as the teacher saw it: Poništi must not also drop their unsaved typing.
        before={**before, "description": base},
        after={**before, "description": text},
        teacher_id=current_staff().id,
    )


@bp.post("/assignment/<int:assignment_id>/clarity/<int:run_id>/<int:index>/add")
def add_clarity_entry(
    assignment_id: int, run_id: int, index: int
) -> ResponseReturnValue:
    """ "Dodaj u tekst" and "Izmeni pa dodaj": the entry's addition (as edited, when the
    teacher edited it) goes into the text after its paragraph, else at the end."""
    found = _assignment_or_404(assignment_id)
    run = _open_run(found, run_id, "clarity")
    entry = _entry_of(run, index)
    addition = _added_text(index, str(entry["addition"]))
    config = get_settings().assignment_ai
    if len(addition) > config.clarity_addition_max_chars or not exactly_storable(
        addition
    ):
        return _back(found.id, assignment_steps.TEXT, "check-addition_invalid")
    change_id = _add_to_text(
        found,
        run,
        addition=addition,
        insert_at=entry.get("insert_at"),
        after=entry.get("after"),
        action=CLARITY_ADDED,
    )
    if change_id is None:
        get_conn().rollback()
        return _back(found.id, assignment_steps.TEXT, "check-too_long")
    _mark_entry(run.id, index, "added")
    get_conn().commit()
    log_event(
        logger,
        "ai_clarity_added",
        assignment_id=found.id,
        actor_id=current_staff().id,
        run_id=run.id,
        edited=addition != entry["addition"],
    )
    return _back(found.id, assignment_steps.TEXT, f"check-added-{change_id}")


@bp.post("/assignment/<int:assignment_id>/clarity/<int:run_id>/<int:index>/ignore")
def ignore_clarity_entry(
    assignment_id: int, run_id: int, index: int
) -> ResponseReturnValue:
    """ "Zanemari": the entry goes away; nothing in the text changes."""
    found = _assignment_or_404(assignment_id)
    run = _open_run(found, run_id, "clarity")
    _entry_of(run, index)
    _mark_entry(run.id, index, "ignored")
    get_conn().commit()
    log_event(
        logger,
        "ai_clarity_ignored",
        assignment_id=found.id,
        actor_id=current_staff().id,
        run_id=run.id,
    )
    return _back(found.id, assignment_steps.TEXT)


# --- "Proveri moje rešenje" ------------------------------------------------------------


@bp.post("/assignment/<int:assignment_id>/own-check/run")
def run_own_check(assignment_id: int) -> ResponseReturnValue:
    """Queue a run of the "own_check" action from the stored assignment: allowed once
    the solution passes the example from the text, as for generating tests."""
    found = _stdin_assignment_or_404(assignment_id)
    panel = own_check_panel_of(found)
    if panel.blocked is not None:
        return _back(
            found.id, assignment_steps.SOLUTION, f"check-blocked-{panel.blocked}"
        )
    try:
        queue_ai_run(
            get_conn(),
            found.id,
            current_staff().id,
            "own_check",
            own_check_request(
                title=found.title,
                description=found.description,
                language=found.reference_language,
                time_limit_ms=found.time_limit_ms,
                memory_limit_mb=found.memory_limit_mb,
                reference_solution=found.reference_solution or "",
            ),
            settings=get_settings(),
        )
    except AiRunRefused as refused:
        get_conn().rollback()
        return _back(
            found.id, assignment_steps.SOLUTION, f"check-blocked-{refused.reason}"
        )
    close_open_runs(get_conn(), found.id, "own_check")
    get_conn().commit()
    return _back(found.id, assignment_steps.SOLUTION)


@bp.get("/assignment/<int:assignment_id>/own-check/panel")
def own_check_poll(assignment_id: int) -> ResponseReturnValue:
    found = _stdin_assignment_or_404(assignment_id)
    if not own_check_panel_of(found).waiting:
        return "", 200, {"HX-Refresh": "true"}
    return _waiting_fragment(
        "own_check", url_for("checks.own_check_poll", assignment_id=found.id)
    )


@bp.post("/assignment/<int:assignment_id>/own-check/<int:run_id>/add")
def add_own_check_addition(assignment_id: int, run_id: int) -> ResponseReturnValue:
    """ "Dopuni tekst: ...": the addition the cause suggests goes into the text. The
    disagreement stops blocking tests (`check_state.own_check_disagrees`); the run is
    closed, so its result leaves the page."""
    found = _stdin_assignment_or_404(assignment_id)
    run = _open_run(found, run_id, "own_check")
    result = run.result or {}
    addition = result.get("addition")
    if not result.get("differing") or not addition:
        abort(404)
    change_id = _add_to_text(
        found,
        run,
        addition=str(addition),
        insert_at=result.get("insert_at"),
        after=result.get("after"),
        action=OWN_CHECK_ADDED,
    )
    if change_id is None:
        get_conn().rollback()
        return _back(found.id, assignment_steps.SOLUTION, "check-too_long")
    close_run(get_conn(), run.id)
    get_conn().commit()
    log_event(
        logger,
        "ai_own_check_added",
        assignment_id=found.id,
        actor_id=current_staff().id,
        run_id=run.id,
    )
    return _back(found.id, assignment_steps.SOLUTION, f"check-added-{change_id}")
