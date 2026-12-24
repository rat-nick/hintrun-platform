"""What the form's story and solution buttons show (FR-119, FR-120, ticket 190).

The "restory" action (`restory_action`) leaves a new opening and the whole new text in a
run's result, the "solve" action (`solve_action`) a program and how it did on the
example. This module reads the assignment's newest unclosed run of each into a view for
the template and builds the requests a new run needs. No Flask: the routes pass in what
they read. Nothing in the assignment changes until the teacher accepts (the routes).
"""

from dataclasses import dataclass, field
from typing import Any, Literal

import psycopg

from hintrun.assignment_ai.budget import assignment_ai_spending
from hintrun.assignment_ai.checks import CheckBlocked, seconds_since
from hintrun.assignment_ai.queue import ai_run_refusal, latest_open_run
from hintrun.assignment_ai.restory_action import paragraphs, story_ceiling
from hintrun.assignment_ai.restory_prompt import RestoryRequest
from hintrun.config import Settings
from hintrun.tests_review import money_text

# The `action` of the change kept when the teacher accepts a story or a solution (FR-118).
RESTORY_ACCEPTED = "restory_accepted"
SOLVE_ACCEPTED = "solve_accepted"

# Ideas the theme field offers; the teacher may type anything.
THEME_IDEAS = ("sport", "muzika", "igrice", "putovanja")

Mode = Literal["button", "waiting", "failed", "result"]


def restory_request(
    *, title: str, description: str, kind: str, theme: str | None
) -> dict[str, Any]:
    """The "restory" run's request, copied from the stored assignment: never a
    solution, a test or student data."""
    return RestoryRequest.model_validate(
        {"title": title, "description": description, "kind": kind, "theme": theme}
    ).model_dump()


def has_story(description: str) -> bool:
    """Whether the text opens with paragraphs a story may replace: the button then says
    "Promeni priču". Only a guess about what the run will find; the preview shows what
    goes."""
    return story_ceiling(paragraphs(description)) > 0


def _newlines(text: str) -> str:
    return text.replace("\r\n", "\n")


def same_text(first: str, second: str) -> bool:
    """Whether two texts are the same but for the browser's line breaks."""
    return _newlines(first) == _newlines(second)


def _base(
    conn: psycopg.Connection,
    settings: Settings,
    assignment_id: int,
    action: Literal["restory", "solve"],
    *,
    has_text: bool,
    estimate: Any,
) -> dict[str, Any]:
    spending = assignment_ai_spending(
        conn, assignment_id, settings.assignment_ai.max_cost
    )
    blocked: CheckBlocked | None = None
    if not has_text:
        blocked = "no_text"
    else:
        refusal = ai_run_refusal(conn, settings, assignment_id, action)
        if refusal is not None and refusal != "busy":
            blocked = refusal
    return {
        "blocked": blocked,
        "remaining": money_text(spending.remaining),
        "currency": settings.llm.cost_currency,
        "estimate": money_text(estimate),
    }


# --- "Pretvori u priču" / "Promeni priču" ----------------------------------------------


@dataclass(frozen=True)
class StoryPanel:
    """Step 1's story button. `mode`: "button", "waiting", "failed" or "result"."""

    mode: Mode
    blocked: CheckBlocked | None
    remaining: str
    currency: str
    estimate: str
    # The button's label: the text already opens with a story.
    changes_story: bool
    # What the theme field holds: the newest run's theme, so "Druga priča" asks again
    # for the same one.
    theme: str = ""
    run_id: int | None = None
    failure: str | None = None
    opening: str = ""
    # The paragraphs the opening replaces, shown struck through.
    replaced: list[str] = field(default_factory=list)
    # The text from the first locked paragraph on.
    locked: str = ""
    # The stored text is no longer the one the run was made from.
    stale: bool = False
    seconds_ago: int = 0
    cost: str = ""

    @property
    def waiting(self) -> bool:
        return self.mode == "waiting"


def story_panel(
    conn: psycopg.Connection,
    settings: Settings,
    assignment_id: int,
    *,
    description: str,
) -> StoryPanel:
    base = _base(
        conn,
        settings,
        assignment_id,
        "restory",
        has_text=description.strip() != "",
        estimate=settings.assignment_ai.restory_estimate_cost,
    )
    changes_story = has_story(description)
    run = latest_open_run(conn, assignment_id, "restory")
    if run is None:
        return StoryPanel("button", changes_story=changes_story, **base)
    theme = str(run.request.get("theme") or "")
    shared: dict[str, Any] = {
        "changes_story": changes_story,
        "theme": theme,
        "run_id": run.id,
        **base,
    }
    if run.status in ("queued", "running"):
        return StoryPanel("waiting", **shared)
    if run.status == "failed" or not run.result:
        return StoryPanel("failed", failure=run.reason or "failed", **shared)
    result = run.result
    asked = str(run.request.get("description", ""))
    locked_at = int(result["locked_at"])
    replaced = [p.text for p in paragraphs(asked)[: int(result["replaced"])]]
    return StoryPanel(
        "result",
        opening=str(result["opening"]),
        replaced=replaced,
        locked=asked[locked_at:],
        stale=not same_text(description, asked),
        seconds_ago=seconds_since(run.finished_at),
        cost=money_text(run.cost),
        **shared,
    )


# --- "Generiši rešenje" ----------------------------------------------------------------


@dataclass(frozen=True)
class SolvePanel:
    """Step 2's solution button. `mode`: "button", "waiting", "failed" or "result"."""

    mode: Mode
    blocked: CheckBlocked | None
    remaining: str
    currency: str
    estimate: str
    run_id: int | None = None
    failure: str | None = None
    code: str = ""
    language: str = ""
    # `passed`, `wrong`, `crash`, `timeout`, `memory`, `output_limit`, `compile_error`
    # or `no_example` (solve_action).
    outcome: str = ""
    input: str | None = None
    expected: str | None = None
    output: str | None = None
    detail: str | None = None
    seconds_ago: int = 0
    cost: str = ""

    @property
    def waiting(self) -> bool:
        return self.mode == "waiting"


def solve_panel(
    conn: psycopg.Connection,
    settings: Settings,
    assignment_id: int,
    *,
    has_text: bool,
) -> SolvePanel:
    base = _base(
        conn,
        settings,
        assignment_id,
        "solve",
        has_text=has_text,
        estimate=settings.assignment_ai.solve_estimate_cost,
    )
    run = latest_open_run(conn, assignment_id, "solve")
    if run is None:
        return SolvePanel("button", **base)
    if run.status in ("queued", "running"):
        return SolvePanel("waiting", run_id=run.id, **base)
    if run.status == "failed" or not run.result:
        return SolvePanel(
            "failed", run_id=run.id, failure=run.reason or "failed", **base
        )
    result = run.result
    return SolvePanel(
        "result",
        run_id=run.id,
        code=str(result["code"]),
        language=str(run.request.get("language", "")),
        outcome=str(result["outcome"]),
        input=result.get("input"),
        expected=result.get("expected"),
        output=result.get("output"),
        detail=result.get("detail"),
        seconds_ago=seconds_since(run.finished_at),
        cost=money_text(run.cost),
        **base,
    )
