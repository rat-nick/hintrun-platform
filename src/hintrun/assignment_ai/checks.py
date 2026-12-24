"""The two checks on the assignment form: what the pages show and how an addition goes
into the text (FR-117, ticket 180).

The "clarity" action (`clarity_action`) leaves entries in a run's result, the "own_check"
action (`own_check_action`) leaves a comparison. This module reads the assignment's
newest unclosed run of each into a view for the template, builds the requests a new run
needs, and inserts an accepted addition into the text. No Flask: the routes pass in what
they read. An entry's own state ("added", "ignored") lives in the run's result, so
resolving one entry does not close the others.
"""

import datetime
from dataclasses import dataclass, field
from typing import Any, Literal

import psycopg

from hintrun.assignment_ai.budget import assignment_ai_spending
from hintrun.assignment_ai.clarity_action import paragraph_end
from hintrun.assignment_ai.queue import StoredAiRun, ai_run_refusal, latest_open_run
from hintrun.config import Settings
from hintrun.tests_review import Blocked, money_text, solution_gate

Mode = Literal["button", "waiting", "failed", "result"]
CheckBlocked = Blocked | Literal["no_text", "not_stdin"]


def clarity_request(
    *, title: str, description: str, kind: str, language: str | None
) -> dict[str, Any]:
    """The "clarity" run's request: the assignment's title and text, how it is tested,
    and the language the students write (stdin only). Never a solution or a test."""
    return {
        "title": title,
        "description": description,
        "kind": kind,
        "language": language,
    }


def own_check_request(
    *,
    title: str,
    description: str,
    language: str,
    time_limit_ms: int,
    memory_limit_mb: int,
    reference_solution: str,
) -> dict[str, Any]:
    """The "own_check" run's request, copied from the assignment."""
    return {
        "title": title,
        "description": description,
        "language": language,
        "time_limit_ms": time_limit_ms,
        "memory_limit_mb": memory_limit_mb,
        "reference_solution": reference_solution,
    }


def seconds_since(moment: datetime.datetime | None) -> int:
    if moment is None:
        return 0
    return max(int((datetime.datetime.now(datetime.UTC) - moment).total_seconds()), 0)


# --- "Proveri jasnoću teksta" ----------------------------------------------------------


@dataclass(frozen=True)
class EntryView:
    index: int
    title: str
    why: str
    field: str
    addition: str
    # "kraj teksta" when it goes at the end, else the words it goes after.
    after: str | None


@dataclass(frozen=True)
class ClarityPanel:
    """Step 1's check. `mode`: "button" (nothing to show), "waiting", "failed" or
    "result" (the newest run's entries that are not resolved yet)."""

    mode: Mode
    blocked: CheckBlocked | None
    remaining: str
    currency: str
    estimate: str
    run_id: int | None = None
    entries: list[EntryView] = field(default_factory=list)
    # Entries the run found, resolved ones included.
    found: int = 0
    seconds_ago: int = 0
    cost: str = ""
    failure: str | None = None

    @property
    def waiting(self) -> bool:
        return self.mode == "waiting"


def clarity_panel(
    conn: psycopg.Connection,
    settings: Settings,
    assignment_id: int,
    *,
    has_text: bool,
) -> ClarityPanel:
    spending = assignment_ai_spending(
        conn, assignment_id, settings.assignment_ai.max_cost
    )
    run = latest_open_run(conn, assignment_id, "clarity")
    blocked: CheckBlocked | None = None
    if not has_text:
        blocked = "no_text"
    else:
        refusal = ai_run_refusal(conn, settings, assignment_id, "clarity")
        if refusal is not None and refusal != "busy":
            blocked = refusal
    base: dict[str, Any] = {
        "blocked": blocked,
        "remaining": money_text(spending.remaining),
        "currency": settings.llm.cost_currency,
        "estimate": money_text(settings.assignment_ai.clarity_estimate_cost),
    }
    if run is None:
        return ClarityPanel("button", **base)
    if run.status in ("queued", "running"):
        return ClarityPanel("waiting", run_id=run.id, **base)
    if run.status == "failed" or not run.result:
        return ClarityPanel(
            "failed", run_id=run.id, failure=run.reason or "failed", **base
        )
    items = run.result.get("entries", [])
    pending = [
        EntryView(
            index=index,
            title=str(item["title"]),
            why=str(item["why"]),
            field=str(item["field"]),
            addition=str(item["addition"]),
            after=item.get("after") if item.get("insert_at") is not None else None,
        )
        for index, item in enumerate(items)
        if not item.get("state")
    ]
    return ClarityPanel(
        "result",
        run_id=run.id,
        entries=pending,
        found=len(items),
        seconds_ago=seconds_since(run.finished_at),
        cost=money_text(run.cost),
        **base,
    )


# --- "Proveri moje rešenje" ------------------------------------------------------------


@dataclass(frozen=True)
class CaseView:
    input: str
    teacher_output: str
    teacher_reason: str | None
    second_output: str


@dataclass(frozen=True)
class OwnCheckPanel:
    """Step 2's check. `mode`: "button", "waiting", "failed", "agrees" or "differs"."""

    mode: Literal["button", "waiting", "failed", "agrees", "differs", "nothing"]
    blocked: CheckBlocked | None
    remaining: str
    currency: str
    estimate: str
    inputs: int = 10
    run_id: int | None = None
    failure: str | None = None
    compared: int = 0
    differing: int = 0
    cases: list[CaseView] = field(default_factory=list)
    cause: str | None = None
    line: int | None = None
    addition: str | None = None
    addition_label: str | None = None
    cost: str = ""
    seconds_ago: int = 0

    @property
    def waiting(self) -> bool:
        return self.mode == "waiting"

    @property
    def more(self) -> int:
        """Differing inputs the table does not show."""
        return max(self.differing - len(self.cases), 0)


def own_check_panel(
    conn: psycopg.Connection,
    settings: Settings,
    assignment_id: int,
    *,
    has_solution: bool,
    example_state: str,
) -> OwnCheckPanel:
    config = settings.assignment_ai
    spending = assignment_ai_spending(conn, assignment_id, config.max_cost)
    run = latest_open_run(conn, assignment_id, "own_check")
    blocked: CheckBlocked | None = solution_gate(has_solution, example_state)
    if blocked is None:
        refusal = ai_run_refusal(conn, settings, assignment_id, "own_check")
        if refusal is not None and refusal != "busy":
            blocked = refusal
    base: dict[str, Any] = {
        "blocked": blocked,
        "remaining": money_text(spending.remaining),
        "currency": settings.llm.cost_currency,
        "estimate": money_text(config.own_check_estimate_cost),
        "inputs": config.own_check_inputs,
    }
    if run is None:
        return OwnCheckPanel("button", **base)
    if run.status in ("queued", "running"):
        return OwnCheckPanel("waiting", run_id=run.id, **base)
    if run.status == "failed" or not run.result:
        return OwnCheckPanel(
            "failed", run_id=run.id, failure=run.reason or "failed", **base
        )
    return _own_check_result(run, base)


def _own_check_result(run: StoredAiRun, base: dict[str, Any]) -> OwnCheckPanel:
    result = run.result or {}
    compared = int(result.get("compared", 0))
    differing = int(result.get("differing", 0))
    shared: dict[str, Any] = {
        "run_id": run.id,
        "compared": compared,
        "differing": differing,
        "cost": money_text(run.cost),
        "seconds_ago": seconds_since(run.finished_at),
    }
    if compared == 0:
        return OwnCheckPanel("nothing", **shared, **base)
    if differing == 0:
        return OwnCheckPanel("agrees", **shared, **base)
    cases = [
        CaseView(
            input=str(case["input"]),
            teacher_output=str(case["teacher_output"]),
            teacher_reason=case.get("teacher_reason"),
            second_output=str(case["second_output"]),
        )
        for case in result.get("cases", [])
    ]
    return OwnCheckPanel(
        "differs",
        cases=cases,
        cause=result.get("cause"),
        line=result.get("line"),
        addition=result.get("addition"),
        addition_label=result.get("addition_label"),
        **shared,
        **base,
    )


# --- putting an addition into the text -------------------------------------------------


def insert_addition(
    description: str,
    addition: str,
    *,
    insert_at: int | None,
    after: str | None,
    checked_text: str,
) -> str:
    """The text with `addition` as a paragraph of its own, nothing else changed.

    `insert_at` is an offset into the text the run was made from (`checked_text`), the
    end of the paragraph holding `after`. When the text is no longer that text the
    offset means nothing, so the paragraph is found again from `after`; where that
    fails too, the addition goes at the end."""
    at = insert_at if description == checked_text else None
    if at is None and after is not None:
        at = paragraph_end(after, description)
    if at is None or at > len(description):
        return _at_end(description, addition)
    return f"{description[:at]}\n\n{addition}{description[at:]}"


def _at_end(description: str, addition: str) -> str:
    if not description.strip():
        return addition
    if description.endswith("\n\n"):
        return description + addition
    if description.endswith("\n"):
        return f"{description}\n{addition}"
    return f"{description}\n\n{addition}"
