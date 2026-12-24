"""What AI on an assignment may spend (FR-115): `assignment_ai.max_cost` per assignment
over its lifetime, every run and attempt included, and the drafts' monthly budget
(`drafts.monthly_cost_cap`, FR-90), which AI runs share with drafts.

The queue refuses a run once either is spent (`queue.ai_run_refusal`), and the LLM a
run's action gets asks `AiRunBudget` before every call, so a run stops as soon as
either is reached. Money is read from the database every time.
"""

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import psycopg

from hintrun.config import Settings
from hintrun.drafts.budget import draft_spending_this_month
from hintrun.structured_logging import log_event

logger = logging.getLogger(__name__)

SpentLimit = Literal["assignment_budget", "monthly_budget"]
# A run's own cap, assignment_ai.max_llm_calls: only a running action meets it.
StopReason = SpentLimit | Literal["max_llm_calls"]
LLM_CALLS: Literal["max_llm_calls"] = "max_llm_calls"


@dataclass(frozen=True)
class AiSpending:
    """One assignment's AI spending, for the form's buttons (ticket 176)."""

    spent: Decimal
    remaining: Decimal

    @property
    def exhausted(self) -> bool:
        return self.remaining <= 0


def assignment_ai_spending(
    conn: psycopg.Connection, assignment_id: int, max_cost: Decimal
) -> AiSpending:
    """What the assignment's AI runs have cost so far, every run and attempt, and what
    is left of `max_cost` (assignment_ai.max_cost), never below 0."""
    row = conn.execute(
        "SELECT coalesce(sum(cost), 0) FROM assignment_ai_runs "
        "WHERE assignment_id = %s",
        (assignment_id,),
    ).fetchone()
    if row is None:  # unreachable: an aggregate query always returns one row
        raise RuntimeError("AI spending query returned no row")
    spent = Decimal(row[0])
    return AiSpending(spent=spent, remaining=max(max_cost - spent, Decimal(0)))


def spent_limit(
    conn: psycopg.Connection, settings: Settings, assignment_id: int
) -> SpentLimit | None:
    """Which budget is spent for this assignment now, or None when neither is: the one
    rule the queue and a running action's LLM both apply."""
    max_cost = settings.assignment_ai.max_cost
    if assignment_ai_spending(conn, assignment_id, max_cost).exhausted:
        return "assignment_budget"
    month = draft_spending_this_month(conn, settings.llm.budget_timezone)
    if month >= settings.drafts.monthly_cost_cap:
        return "monthly_budget"
    return None


class AiRunBudgetSpent(BaseException):
    """Raised by the action's LLM before a call when a budget is spent. The run ends
    `failed` with reason `budget`. A BaseException, so an action's `except Exception`
    cannot swallow it and call again."""

    def __init__(self, limit: StopReason) -> None:
        super().__init__(limit)
        self.limit = limit


class AiRunBudget:
    """Asked before every LLM call of one run. Uses the job thread's connection and
    ends each read with a commit, so no transaction stays open during a call.

    Only one run is in flight per worker process (worker.AI_RUN_SLOT), so an
    assignment can go past max_cost by at most the one call that crossed it; the month
    by one call per draft or run in flight, as drafts already may.
    """

    def __init__(
        self,
        conn: psycopg.Connection,
        settings: Settings,
        run_id: int,
        assignment_id: int,
    ) -> None:
        self._conn = conn
        self._settings = settings
        self._run_id = run_id
        self._assignment_id = assignment_id
        self.llm_calls = 0

    def check(self) -> None:
        """Count one LLM call, or raise AiRunBudgetSpent when the run has made
        assignment_ai.max_llm_calls calls or either budget is spent."""
        limit: StopReason | None = None
        if self.llm_calls >= self._settings.assignment_ai.max_llm_calls:
            limit = LLM_CALLS
        else:
            self.llm_calls += 1
            try:
                limit = spent_limit(self._conn, self._settings, self._assignment_id)
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
        if limit is None:
            return
        log_event(
            logger,
            "ai_run_budget_spent",
            level=logging.WARNING,
            run_id=self._run_id,
            assignment_id=self._assignment_id,
            reason=limit,
        )
        raise AiRunBudgetSpent(limit)
