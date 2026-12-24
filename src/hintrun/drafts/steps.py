"""The step log of a draft (FR-90): one `draft_steps` row per LLM call or tool call.

The LLM and the tools the job hands the agent write here, never the agent (D67). Each
step is committed at once, so the teacher's page can show a running draft's progress,
and adds its cost to the draft's `total_cost` in the same transaction: the total is
always the sum of the steps, also for a draft that fails later.

A step is stored even when the run has lost its draft, because the call was made and
paid for; only then does the run stop (`DraftLost`).
"""

import datetime
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

import psycopg

from hintrun.drafts.contract import DraftLost
from hintrun.drafts.queue import DraftLease, storable_text

# The schema refuses a longer summary (draft_steps.summary); it is cut to this first.
SUMMARY_MAX_CHARS = 200
# And a longer name (draft_steps.name).
NAME_MAX_CHARS = 64

# The end of an answer longer than drafts.step_answer_max_chars, inside the cap: without
# it an answer exactly the cap's length could be whole or cut.
ANSWER_CUT_MARK = "\n[cut]"

StepKind = Literal["llm", "tool"]


@dataclass(frozen=True)
class DraftStep:
    """One call, as it is stored. An LLM step has model, tokens and cost, and the
    model's answer when the call returned one; a tool step has a summary and none of
    those (the schema checks it)."""

    kind: StepKind
    name: str
    started_at: datetime.datetime
    duration_ms: int
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost: Decimal | None = None
    summary: str | None = None
    # Kept so a run can be read afterwards (ticket 113); never logged, and left out of
    # the repr, so a traceback or a failing assertion that prints a step does not dump it.
    answer: str | None = field(default=None, repr=False)


# Locks the draft's row, so two runs of one draft (one of them past its lease) number
# their steps one after the other.
_LOCK_DRAFT = """
    SELECT attempts, status, locked_until FROM assignment_drafts
    WHERE id = %s FOR UPDATE
"""
# The cost is added whoever owns the draft: it was spent. Only the owner renews the
# lease, so a run that keeps making steps is never taken over, and the lease only has
# to outlast the longest single step (or the time from the claim to the first one).
_ADD_COST = """
    UPDATE assignment_drafts
    SET total_cost = total_cost + coalesce(%(cost)s::numeric, 0),
        locked_until = CASE WHEN %(owned)s
            THEN NOW() + make_interval(secs => %(lease_s)s)
            ELSE locked_until END
    WHERE id = %(draft_id)s
    RETURNING locked_until
"""
_INSERT_STEP = """
    INSERT INTO draft_steps (
        draft_id, step_no, kind, name, started_at, duration_ms, model, input_tokens,
        output_tokens, cost, summary, answer
    )
    SELECT %(draft_id)s,
           coalesce(
               (SELECT max(step_no) FROM draft_steps WHERE draft_id = %(draft_id)s), 0
           ) + 1,
           %(kind)s, %(name)s, %(started_at)s, %(duration_ms)s, %(model)s,
           %(input_tokens)s, %(output_tokens)s, %(cost)s, %(summary)s, %(answer)s
"""


class StepLog:
    """Writes one draft run's steps, in the order they are recorded.

    Uses the job thread's connection and commits each step. Steps of an earlier attempt
    stay and the numbering goes on from them: their cost was spent. An LLM step's
    answer is cut to `answer_max_chars` (drafts.step_answer_max_chars).
    """

    def __init__(
        self,
        conn: psycopg.Connection,
        lease: DraftLease,
        lease_s: int,
        answer_max_chars: int,
    ) -> None:
        self._conn = conn
        self._lease = lease
        self._lease_s = lease_s
        self._answer_max_chars = answer_max_chars

    def record(self, step: DraftStep) -> None:
        """Store the step and commit, then raise DraftLost if the run lost its draft.

        A database error is rolled back and raised as it is: the job loop logs it and
        the draft runs again once its lease runs out (it costs an attempt).
        """
        # Built before the row is locked: a bad value raises with nothing held.
        params = self._params(step)
        with self._lease.lock:
            try:
                renewed = self._store(params)
                self._conn.commit()
            except BaseException:
                # Never leave the row locked in an open transaction: a stop's
                # hand-back would wait on it.
                self._conn.rollback()
                raise
            if renewed is not None:
                # Only once committed: the next write compares against it.
                self._lease.token = renewed
        if renewed is None:
            raise DraftLost()

    def _store(self, params: dict[str, Any]) -> datetime.datetime | None:
        """The renewed lease end, or None when the run no longer owned the draft (then
        the step is stored all the same, unless the draft is gone)."""
        lease = self._lease
        row = self._conn.execute(_LOCK_DRAFT, (lease.draft_id,)).fetchone()
        if row is None:
            return None
        owned = lease.owns(*row)
        params = {**params, "owned": owned}
        updated = self._conn.execute(_ADD_COST, params).fetchone()
        self._conn.execute(_INSERT_STEP, params)
        if not owned or updated is None:
            return None
        renewed: datetime.datetime = updated[0]
        return renewed

    def _params(self, step: DraftStep) -> dict[str, Any]:
        summary = step.summary
        if summary is not None:
            summary = storable_text(summary[:SUMMARY_MAX_CHARS])
        model = step.model
        if model is not None:
            model = storable_text(model)
        answer = step.answer
        if answer is not None:
            answer = storable_text(_cut_answer(answer, self._answer_max_chars))
        return {
            "draft_id": self._lease.draft_id,
            "lease_s": self._lease_s,
            "kind": step.kind,
            "name": storable_text(step.name[:NAME_MAX_CHARS]),
            "started_at": step.started_at,
            "duration_ms": step.duration_ms,
            "model": model,
            "input_tokens": step.input_tokens,
            "output_tokens": step.output_tokens,
            "cost": step.cost,
            "summary": summary,
            "answer": answer,
        }


def _cut_answer(answer: str, max_chars: int) -> str:
    """The answer, or its start ending in ANSWER_CUT_MARK, at most max_chars long."""
    if len(answer) <= max_chars:
        return answer
    keep = max(max_chars - len(ANSWER_CUT_MARK), 0)
    return (answer[:keep] + ANSWER_CUT_MARK)[:max_chars]
