"""Step 2's generated tests: what the page shows and how chosen proposals become tests
(FR-116, ticket 176).

The "tests" action (`assignment_ai.tests_action`) leaves proposals in a run's result.
This module reads the assignment's newest unclosed run into a `TestsPanel` for the
template, builds the request a new run needs, and turns the teacher's choices into a
test file. No request and no Flask: the routes pass in what they read.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

import psycopg

from hintrun.assignment_ai.budget import assignment_ai_spending
from hintrun.assignment_ai.check_state import own_check_disagrees
from hintrun.assignment_ai.queue import StoredAiRun, ai_run_refusal, latest_open_run
from hintrun.assignment_ai.tests_prompt import ExistingTest, TestsRequest
from hintrun.config import Settings
from hintrun.test_case_form import (
    CaseRow,
    find_problems,
    rows_from_test_file,
    to_test_file,
)
from hintrun.testcases import (
    MAX_CASES_PER_TEST_FILE,
    Case,
    is_empty_test_file,
    stored_cases,
)

Mode = Literal["card", "generating", "failed", "review"]
# Why "Generiši testove" is disabled; the page words each one.
Blocked = Literal[
    "no_solution",
    "example_waiting",
    "no_example",
    "example_fails",
    "drafts_off",
    "assignment_budget",
    "monthly_budget",
    "own_check_disagrees",
]
AddProblem = Literal["nothing_picked", "failed_proposal", "invalid", "stale"]


def money_text(value: Decimal) -> str:
    """An amount as the boards write it: three decimals, a comma."""
    return f"{value:.3f}".replace(".", ",")


@dataclass(frozen=True)
class GenerateCard:
    """The "Generiši testove" card: its choices and whether it can be used."""

    counts: list[int]
    visibles: list[int]
    count: int
    visible: int
    edge_cases: bool
    blocked: Blocked | None
    remaining: str
    currency: str


@dataclass(frozen=True)
class ProposalView:
    """One row of the review table, as the run stored it."""

    index: int
    name: str
    why: str
    input: str
    expected_output: str
    ok: bool
    hidden: bool
    reason: str | None
    detail: str | None


@dataclass(frozen=True)
class TestsPanel:
    """What step 2 shows for generated tests. `mode`: "card" (nothing running or to
    review), "generating" (queued or running), "failed" (the newest run failed; the card
    is shown too) or "review" (proposals wait)."""

    __test__ = False  # a view, not a pytest test class

    mode: Mode
    card: GenerateCard
    run_id: int | None = None
    # generating
    stage: str = "inputs"
    current: int = 0
    total: int = 0
    percent: int = 0
    # failed
    failure: str | None = None
    # review
    proposals: list[ProposalView] = field(default_factory=list)
    cost: str = ""
    # The run's own choices, sent again by "Predloži još" and "Pokušaj ponovo".
    request_count: int = 0
    request_visible: int = 0
    request_edge_cases: bool = True

    @property
    def waiting(self) -> bool:
        return self.mode == "generating"

    @property
    def proposed(self) -> int:
        return len(self.proposals)


def solution_gate(has_solution: bool, example_state: str) -> Blocked | None:
    """Why no AI button that runs the teacher's solution may be used yet: it must exist
    and pass the example from the text (shared by the tests card and the solution
    check)."""
    if not has_solution:
        return "no_solution"
    if example_state == "waiting":
        return "example_waiting"
    if example_state == "none":
        return "no_example"
    if example_state != "passes":
        return "example_fails"
    return None


def generate_card(
    conn: psycopg.Connection,
    settings: Settings,
    assignment_id: int,
    *,
    has_solution: bool,
    example_state: str,
    choice: tuple[int, int, bool] | None = None,
) -> GenerateCard:
    """The card's choices (the middle of each list is the default) and what blocks it."""
    config = settings.assignment_ai
    count, visible, edge = choice or (
        config.test_counts[len(config.test_counts) // 2],
        config.visible_counts[len(config.visible_counts) // 2],
        True,
    )
    spending = assignment_ai_spending(conn, assignment_id, config.max_cost)
    blocked = solution_gate(has_solution, example_state)
    if blocked is None:
        refusal = ai_run_refusal(conn, settings, assignment_id, "tests")
        if refusal is not None and refusal != "busy":
            blocked = refusal
        elif own_check_disagrees(conn, assignment_id):
            # FR-117: until a re-run agrees or the text was clarified.
            blocked = "own_check_disagrees"
    return GenerateCard(
        counts=list(config.test_counts),
        visibles=list(config.visible_counts),
        count=count,
        visible=visible,
        edge_cases=edge,
        blocked=blocked,
        remaining=money_text(spending.remaining),
        currency=settings.llm.cost_currency,
    )


def tests_panel(
    conn: psycopg.Connection,
    settings: Settings,
    assignment_id: int,
    *,
    has_solution: bool,
    example_state: str,
) -> TestsPanel:
    run = latest_open_run(conn, assignment_id, "tests")
    choice = _choice_of(run, settings)
    card = generate_card(
        conn,
        settings,
        assignment_id,
        has_solution=has_solution,
        example_state=example_state,
        choice=choice,
    )
    if run is None:
        return TestsPanel("card", card)
    own: dict[str, Any] = {
        "run_id": run.id,
        "request_count": card.count,
        "request_visible": card.visible,
        "request_edge_cases": card.edge_cases,
    }
    if run.status in ("queued", "running"):
        return _generating(card, run, own)
    if run.status == "failed" or not run.result:
        return TestsPanel("failed", card, failure=run.reason or "failed", **own)
    return TestsPanel(
        "review", card, proposals=proposals_of(run), cost=money_text(run.cost), **own
    )


def _choice_of(
    run: StoredAiRun | None, settings: Settings
) -> tuple[int, int, bool] | None:
    """The choices the run was queued with, when config still offers them."""
    if run is None:
        return None
    config = settings.assignment_ai
    count, visible = run.request.get("count"), run.request.get("visible")
    if count not in config.test_counts or visible not in config.visible_counts:
        return None
    return int(count), int(visible), bool(run.request.get("edge_cases", True))


def _generating(
    card: GenerateCard, run: StoredAiRun, own: dict[str, Any]
) -> TestsPanel:
    progress = run.progress or {}
    stage = str(progress.get("stage", "inputs"))
    current = int(progress.get("current", 0))
    total = int(progress.get("total", 0))
    percent = 0
    if stage == "running" and total:
        percent = round(100 * max(current - 1, 0) / total)
    return TestsPanel(
        "generating",
        card,
        stage=stage,
        current=current,
        total=total,
        percent=percent,
        **own,
    )


def proposals_of(run: StoredAiRun) -> list[ProposalView]:
    items = (run.result or {}).get("proposals", [])
    return [
        ProposalView(
            index=index,
            name=str(item["name"]),
            why=str(item["why"]),
            input=str(item["input"]).removesuffix("\n"),
            expected_output=str(item["expected_output"] or "").removesuffix("\n"),
            ok=item["status"] == "ok",
            hidden=bool(item["hidden"]),
            reason=item["reason"],
            detail=item["detail"],
        )
        for index, item in enumerate(items)
    ]


# --- the request a new run is queued with ----------------------------------------------


def tests_request(
    *,
    title: str,
    description: str,
    language: str,
    time_limit_ms: int,
    memory_limit_mb: int,
    reference_solution: str,
    test_file: str,
    count: int,
    visible: int,
    edge_cases: bool,
) -> dict[str, Any]:
    """The run's request, copied from the assignment: its text, solution, limits and
    the tests it has (so the LLM does not repeat them). Never student data."""
    existing = [
        ExistingTest(name=case.name, input=case.input)
        for case in stored_cases(test_file)
        if isinstance(case, Case)
    ]
    request = TestsRequest(
        title=title,
        description=description,
        language=language,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        reference_solution=reference_solution,
        count=count,
        visible=visible,
        edge_cases=edge_cases,
        existing=existing,
    )
    return request.model_dump()


# --- adding the chosen proposals ---------------------------------------------------------


@dataclass(frozen=True)
class Pick:
    """One chosen proposal, with what the teacher left in its fields."""

    index: int
    input: str
    expected_output: str
    hidden: bool


@dataclass(frozen=True)
class Added:
    test_file: str | None = None
    problem: AddProblem | None = None


def add_picked(stored_file: str, run: StoredAiRun, picks: list[Pick]) -> Added:
    """The stored tests with the picked proposals appended, through the same checks as
    a save by hand (FR-5a). A failed proposal, an index the run does not have, or a
    file that does not validate is a problem, and nothing is added."""
    if not picks:
        return Added(problem="nothing_picked")
    proposals = (run.result or {}).get("proposals", [])
    rows = [] if is_empty_test_file(stored_file) else rows_from_test_file(stored_file)
    for pick in picks:
        if not 0 <= pick.index < len(proposals):
            return Added(problem="stale")
        proposal = proposals[pick.index]
        if proposal["status"] != "ok":
            return Added(problem="failed_proposal")
        rows.append(
            CaseRow(
                name=proposal["name"],
                hidden=pick.hidden,
                input=pick.input,
                expected_output=pick.expected_output,
            )
        )
    if len(rows) > MAX_CASES_PER_TEST_FILE or find_problems(rows):
        return Added(problem="invalid")
    return Added(test_file=to_test_file(rows))


# --- edit mode: the tests of an assignment with submissions ------------------------------


@dataclass(frozen=True)
class ExistingChoice:
    """One current test in edit mode: kept or switched off, shown or hidden."""

    name: str
    keep: bool
    hidden: bool


def apply_choices(stored_file: str, choices: list[ExistingChoice]) -> str | None:
    """The stored tests with the choices applied: a test switched off leaves the file,
    the others get their new visibility. None when the choices do not match the stored
    tests (they changed in another tab) or nothing would be left."""
    rows = rows_from_test_file(stored_file)
    if [row.name for row in rows] != [choice.name for choice in choices]:
        return None
    kept = [
        CaseRow(row.name, choice.hidden, row.input, row.expected_output)
        for row, choice in zip(rows, choices, strict=True)
        if choice.keep
    ]
    if not kept or find_problems(kept):
        return None
    return to_test_file(kept)
