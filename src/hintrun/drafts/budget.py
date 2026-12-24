"""A draft's budget (FR-90, ticket 098): the limits live here, outside the agent.

The LLM and the tools the job hands the agent ask the budget before every call and get
`DraftBudgetExceeded` once a limit is reached, so no agent can loop or spend past it.
Calls are counted for this run; money is read from the database every time, so it
covers the draft's earlier attempts and the other drafts of the month.

Draft spending is the sum of `draft_steps.cost` plus `assignment_ai_runs.cost` (FR-115:
the AI actions of the assignment form share the drafts' monthly budget) and never counts
against hints' `llm.monthly_cost_cap` (that sums `hints.cost`), nor hints against drafts'.
"""

import logging
from decimal import Decimal

import psycopg

from hintrun.config import DraftsConfig, Settings
from hintrun.db_hints import MONTH_START
from hintrun.drafts.contract import DraftBudgetExceeded, DraftLost
from hintrun.structured_logging import log_event

logger = logging.getLogger(__name__)

# Which limit a refused call reached: the log's `reason` and the exception's message.
LLM_CALLS = "max_llm_calls"
TOOL_CALLS = "max_tool_calls"
DRAFT_COST = "max_cost"
MONTHLY_CAP = "monthly_cost_cap"
# Why a draft fails whose agent called the LLM or a tool again after a refusal
# (DraftBudgetSpent): an agent bug, so the teacher's page shows its generic error.
BUDGET_SPENT_REASON = "budget_spent"

# The month's spending of drafts and of assignment AI runs (FR-115), which share the
# budget. A run counts in the month it ended, and while it has not ended, in this one:
# one running over midnight on the 1st counts in the new month, whose cap it spends.
MONTH_SPENDING = f"""
    (SELECT coalesce(sum(cost), 0) FROM draft_steps WHERE started_at >= {MONTH_START})
    + (SELECT coalesce(sum(cost), 0) FROM assignment_ai_runs
       WHERE coalesce(finished_at, NOW()) >= {MONTH_START})
"""  # noqa: S608 - constants only; values are bound parameters

_SPENT = f"""
    SELECT d.total_cost, {MONTH_SPENDING}
    FROM assignment_drafts d
    WHERE d.id = %(id)s
"""  # noqa: S608 - constants only; values are bound parameters

_MONTH = f"SELECT {MONTH_SPENDING}"


def drafts_are_off(settings: Settings) -> bool:
    """Drafts are switched off: drafts.monthly_cost_cap is 0, or llm.provider is empty
    (no provider to call). The job fails a claimed draft `drafts_off` and the teacher's
    page offers none (drafts.pages.drafts_off_reason)."""
    return settings.drafts.monthly_cost_cap <= 0 or not settings.llm.provider


def draft_spending_this_month(conn: psycopg.Connection, timezone: str) -> Decimal:
    """What drafts and assignment AI runs (FR-115) have cost this calendar month in
    `timezone` (the school's), every step of every stored draft and every run, failed
    and discarded ones too: the provider billed them. Steps go with their draft and
    runs with their assignment (cascade), so deleting a teacher mid-month lowers it; no
    page deletes a draft or a run."""
    row = conn.execute(_MONTH, {"tz": timezone}).fetchone()
    if row is None:  # unreachable: an aggregate query always returns one row
        raise RuntimeError("draft spending query returned no row")
    return Decimal(row[0])


class DraftBudget:
    """The budget of one draft run. Uses the job thread's connection and ends each read
    with a commit, so no transaction stays open during a call.

    Several drafts running at once can each pass the monthly check before the other's
    call is stored, so the month can go over its cap by one call per running draft
    (drafts.max_running), as hints may by one per thread. Accepted.
    """

    def __init__(
        self,
        conn: psycopg.Connection,
        draft_id: int,
        limits: DraftsConfig,
        timezone: str,
    ) -> None:
        self._conn = conn
        self._draft_id = draft_id
        self._limits = limits
        self._timezone = timezone
        self.llm_calls = 0
        self.tool_calls = 0
        # Set by the first refusal: from then on every call ends the run.
        self._refused = False

    def take_llm_call(self) -> None:
        """Count one LLM call, or raise DraftBudgetExceeded if it would pass a limit:
        the run's calls, the draft's cost, or the month's draft spending. After a
        refusal, raise DraftBudgetSpent instead."""
        self._end_if_refused_before()
        if self.llm_calls >= self._limits.max_llm_calls:
            self._refuse(LLM_CALLS)
        # Counted before the database read: an agent that swallows a database error
        # here (against the contract) and asks again still reaches max_llm_calls.
        self.llm_calls += 1
        draft_cost, month = self._spent()
        if draft_cost >= self._limits.max_cost:
            self._refuse(DRAFT_COST)
        if month >= self._limits.monthly_cost_cap:
            self._refuse(MONTHLY_CAP)

    def take_tool_call(self) -> None:
        """Count one tool call, or raise DraftBudgetExceeded past max_tool_calls. After
        a refusal (of either kind), raise DraftBudgetSpent instead.

        Money alone does not refuse a tool, which costs none; but once the LLM was
        refused, the agent's turn is over (it should return its best draft).
        """
        self._end_if_refused_before()
        if self.tool_calls >= self._limits.max_tool_calls:
            self._refuse(TOOL_CALLS)
        self.tool_calls += 1

    def end_if_refused_before(self) -> None:
        """For a call that takes nothing from the budget (a tool refusing without
        work, ticket 125): after a refusal it still ends the run, DraftBudgetSpent."""
        self._end_if_refused_before()

    def _spent(self) -> tuple[Decimal, Decimal]:
        """The draft's total cost and the month's draft spending."""
        try:
            row = self._conn.execute(
                _SPENT, {"id": self._draft_id, "tz": self._timezone}
            ).fetchone()
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        if row is None:
            raise DraftLost()  # the draft is gone: nothing this run does can be stored
        return Decimal(row[0]), Decimal(row[1])

    def _end_if_refused_before(self) -> None:
        # A refused call writes no step, so it never meets DraftLost: an agent that
        # caught the refusal and asks again would spin here for ever, holding the
        # draft slot. The second ask ends the run.
        if self._refused:
            raise DraftBudgetSpent()

    def _refuse(self, limit: str) -> None:
        self._refused = True
        log_event(
            logger,
            "draft_budget_spent",
            level=logging.WARNING,
            draft_id=self._draft_id,
            reason=limit,
            llm_calls=self.llm_calls,
            tool_calls=self.tool_calls,
        )
        raise DraftBudgetExceeded(limit)


class DraftBudgetSpent(BaseException):
    """Raised by the LLM or a tool when the agent calls again after DraftBudgetExceeded.

    The first refusal is the agent's chance to return its best draft; a call after it
    ends the run. A BaseException, like DraftLost, so an agent's `except Exception`
    cannot swallow it. The job fails the draft with reason `budget_spent`.
    """
