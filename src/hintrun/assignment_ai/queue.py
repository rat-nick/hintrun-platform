"""The queue of assignment AI runs (FR-115, ticket 174): a teacher's AI button on the
assignment form queues a run in `assignment_ai_runs`; a job thread with no submission
and no reference check to run claims it.

It works as the draft queue does (claim with SKIP LOCKED, a lease, at most
`assignment_ai.max_attempts` claims, D25's ownership check on every write). Ownership
is the claim's `attempts` and its lease end together (`AiRunLease`): a run handed back
on a stop goes back to its old `attempts`, but never gets the same `locked_until`.
"""

import datetime
import logging
import math
import threading
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

import psycopg
import psycopg.rows
from psycopg.types.json import Jsonb

from hintrun.assignment_ai.budget import spent_limit
from hintrun.config import Settings
from hintrun.drafts.budget import drafts_are_off
from hintrun.drafts.queue import storable_text
from hintrun.structured_logging import log_event
from hintrun.wakeup import notify_worker

logger = logging.getLogger(__name__)

ActionName = Literal["tests", "clarity", "own_check", "restory", "solve"]
# The schema's own list (assignment_ai_runs.action).
ACTION_NAMES: tuple[ActionName, ...] = (
    "tests",
    "clarity",
    "own_check",
    "restory",
    "solve",
)

# Why a run cannot be queued now, for the page to say: drafts are off (no provider or
# drafts.monthly_cost_cap 0), a run of the same action is queued or running, the
# assignment's AI budget is spent, or the month's draft budget is.
RefusalReason = Literal["drafts_off", "busy", "assignment_budget", "monthly_budget"]

# Why a run whose last allowed claim lost its lease is failed.
ABANDONED_REASON = "abandoned"


class AiRunRefused(Exception):
    """queue_ai_run refused the run; `reason` says why."""

    def __init__(self, reason: RefusalReason) -> None:
        super().__init__(reason)
        self.reason: RefusalReason = reason


class AiRunLost(BaseException):
    """Raised by a run's LLM, sandbox or progress writer when the run no longer owns its
    row: its lease ran out and another run took it, the worker is stopping and handed it
    back, or the row is gone. Nothing the run does can be stored any more. A
    BaseException, so an action's `except Exception` cannot swallow it."""


def storable_json(value: Any) -> Any:
    """A JSON value as jsonb can store it: every string, keys too, through
    `storable_text` (no NUL, no lone surrogate). Raises ValueError for a float jsonb
    cannot hold (NaN, infinity), before anything reaches the database: an action's
    failure, not a database error that would run it again."""
    if isinstance(value, str):
        return storable_text(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("not a finite number")
    if isinstance(value, dict):
        return {storable_text(str(k)): storable_json(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [storable_json(item) for item in value]
    return value


def run_in_flight(
    conn: psycopg.Connection, assignment_id: int, action: ActionName
) -> bool:
    """Whether a run of `action` is queued or running for the assignment."""
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM assignment_ai_runs WHERE assignment_id = %s "
        "AND action = %s AND status IN ('queued', 'running'))",
        (assignment_id, action),
    ).fetchone()
    return bool(row and row[0])


def ai_run_refusal(
    conn: psycopg.Connection,
    settings: Settings,
    assignment_id: int,
    action: ActionName,
) -> RefusalReason | None:
    """Why a run of `action` cannot be queued for the assignment now, or None when it
    can. What queue_ai_run applies, so a page that disables a button agrees with it."""
    if drafts_are_off(settings):
        return "drafts_off"
    if run_in_flight(conn, assignment_id, action):
        return "busy"
    return spent_limit(conn, settings, assignment_id)


def queue_ai_run(
    conn: psycopg.Connection,
    assignment_id: int,
    teacher_id: int,
    action: ActionName,
    request: dict[str, Any],
    *,
    settings: Settings,
) -> int:
    """Queue a run of `action` on the assignment and return its id.

    `request` is what the action needs, copied now from the assignment's own fields:
    never student data. Raises AiRunRefused when `ai_run_refusal` says no, ValueError
    for an action the schema does not know or a request jsonb cannot hold (a NaN or
    infinite float, `storable_json`; both caller bugs), and LookupError for a missing
    assignment.
    Two requests for one assignment are serialised by a lock on its row, so both
    cannot pass the check. The caller owns the transaction (roll back after a
    refusal); its commit wakes the worker (NFR-17).
    """
    if action not in ACTION_NAMES:
        raise ValueError("unknown AI action")
    _lock_assignment(conn, assignment_id)
    reason = ai_run_refusal(conn, settings, assignment_id, action)
    if reason is not None:
        log_event(
            logger,
            "ai_run_refused",
            assignment_id=assignment_id,
            teacher_id=teacher_id,
            action=action,
            reason=reason,
        )
        raise AiRunRefused(reason)
    row = conn.execute(
        """
        INSERT INTO assignment_ai_runs (assignment_id, teacher_id, action, request)
        VALUES (%s, %s, %s, %s)
        RETURNING id
        """,
        (assignment_id, teacher_id, action, Jsonb(storable_json(request))),
    ).fetchone()
    if row is None:  # INSERT ... RETURNING always returns the row
        raise RuntimeError("the AI run was not inserted")
    run_id = int(row[0])
    notify_worker(conn, "ai_run")
    log_event(
        logger,
        "ai_run_queued",
        run_id=run_id,
        assignment_id=assignment_id,
        teacher_id=teacher_id,
        action=action,
    )
    return run_id


def _lock_assignment(conn: psycopg.Connection, assignment_id: int) -> None:
    # NO KEY UPDATE: serialises two queue calls without blocking a student's
    # submission, whose foreign key only takes KEY SHARE on the row.
    row = conn.execute(
        "SELECT id FROM assignments WHERE id = %s FOR NO KEY UPDATE", (assignment_id,)
    ).fetchone()
    if row is None:
        raise LookupError("no such assignment")


@dataclass(frozen=True)
class ClaimedAiRun:
    """A run the worker owns until its lease runs out."""

    id: int
    assignment_id: int
    teacher_id: int
    action: str
    request: dict[str, Any]
    attempts: int
    locked_until: datetime.datetime
    queue_wait_ms: int


@dataclass
class AiRunLease:
    """What makes a run the owner of its row: the claim's attempts and the lease's
    current end (`token`), which every write renews.

    `lock` serialises the run's writes with a stop that hands the run back
    (`job.release_running_ai_runs`), so neither compares a stale token.
    """

    run_id: int
    attempts: int
    token: datetime.datetime
    lock: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def of(cls, run: ClaimedAiRun) -> "AiRunLease":
        return cls(run.id, run.attempts, run.locked_until)

    def params(self) -> dict[str, Any]:
        return {"id": self.run_id, "attempts": self.attempts, "token": self.token}

    def owns(self, attempts: int, status: str, locked_until: object) -> bool:
        """Whether a row read as (attempts, status, locked_until) is still this run's."""
        return (
            attempts == self.attempts
            and status == "running"
            and locked_until == self.token
        )


_CLAIM = """
    UPDATE assignment_ai_runs
    SET status = 'running',
        locked_until = NOW() + make_interval(secs => %s),
        attempts = attempts + 1,
        started_at = coalesce(started_at, NOW()),
        -- A new attempt starts from the beginning: a lost one's progress is not its.
        progress = NULL
    WHERE id = (
        SELECT id FROM assignment_ai_runs
        WHERE status = 'queued'
           OR (status = 'running' AND locked_until < NOW() AND attempts < %s)
        ORDER BY created_at ASC
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, assignment_id, teacher_id, action, request, attempts, locked_until,
        -- From queueing to the first claim, as for submissions.
        (EXTRACT(EPOCH FROM (started_at - created_at)) * 1000)::bigint AS queue_wait_ms
"""


def claim_ai_run(
    conn: psycopg.Connection, lease_s: int, max_attempts: int
) -> ClaimedAiRun | None:
    """Claim the oldest waiting run, or a running one whose lease ran out. The caller
    commits the claim so other job threads skip it."""
    with conn.cursor(row_factory=psycopg.rows.class_row(ClaimedAiRun)) as cur:
        cur.execute(_CLAIM, (lease_s, max_attempts))
        return cur.fetchone()


@dataclass(frozen=True)
class AbandonedAiRun:
    id: int
    assignment_id: int
    teacher_id: int
    action: str
    attempts: int
    # Over every attempt, as ai_run_finished reports them.
    input_tokens: int
    output_tokens: int
    cost: Decimal


_ABANDON = """
    UPDATE assignment_ai_runs
    SET status = 'failed', reason = %s, finished_at = NOW()
    WHERE status = 'running' AND locked_until < NOW() AND attempts >= %s
    RETURNING id, assignment_id, teacher_id, action, attempts, input_tokens,
        output_tokens, cost
"""


def abandon_exhausted_ai_runs(
    conn: psycopg.Connection, max_attempts: int
) -> list[AbandonedAiRun]:
    """Fail the runs whose last allowed claim lost its lease (reason `abandoned`)."""
    with conn.cursor(row_factory=psycopg.rows.class_row(AbandonedAiRun)) as cur:
        cur.execute(_ABANDON, (ABANDONED_REASON, max_attempts))
        return cur.fetchall()


@dataclass(frozen=True)
class EndedAiRun:
    """A run as its end left it: what the log line reports, over every attempt."""

    input_tokens: int
    output_tokens: int
    cost: Decimal


# D25: only the run that still owns the row writes: same attempts, still running, and
# the lease end it last set. Written out in each statement, so no SQL is built.
_FINISH = """
    UPDATE assignment_ai_runs
    SET status = 'done', result = %(result)s, prompt_version = %(prompt_version)s,
        finished_at = NOW()
    WHERE id = %(id)s AND attempts = %(attempts)s AND status = 'running'
        AND locked_until = %(token)s
    RETURNING input_tokens, output_tokens, cost
"""
_FAIL = """
    UPDATE assignment_ai_runs
    SET status = 'failed', reason = %(reason)s, prompt_version = %(prompt_version)s,
        finished_at = NOW()
    WHERE id = %(id)s AND attempts = %(attempts)s AND status = 'running'
        AND locked_until = %(token)s
    RETURNING input_tokens, output_tokens, cost
"""
# Hands the run back unclaimed, as release_draft does. The next claim sets a new
# locked_until, so this run's lease never matches again.
_RELEASE = """
    UPDATE assignment_ai_runs
    SET status = 'queued', attempts = attempts - 1, locked_until = NULL,
        progress = NULL
    WHERE id = %(id)s AND attempts = %(attempts)s AND status = 'running'
        AND locked_until = %(token)s
"""


def finish_ai_run(
    conn: psycopg.Connection,
    lease: AiRunLease,
    result: dict[str, Any],
    prompt_version: str,
) -> EndedAiRun | None:
    """Store the action's result (already `storable_json`) and mark the run done.
    Returns None, and stores nothing, if the run no longer owns the row. The caller
    owns the transaction and holds `lease.lock`."""
    params = {
        **lease.params(),
        "result": Jsonb(result),
        "prompt_version": prompt_version,
    }
    return _ended(conn.execute(_FINISH, params).fetchone())


def fail_ai_run(
    conn: psycopg.Connection,
    lease: AiRunLease,
    reason: str,
    prompt_version: str | None,
) -> EndedAiRun | None:
    """End the run failed with a fixed reason or an exception's class name (never its
    message: it may quote the assignment's text). Otherwise as finish_ai_run."""
    params = {**lease.params(), "reason": reason, "prompt_version": prompt_version}
    return _ended(conn.execute(_FAIL, params).fetchone())


def release_ai_run(conn: psycopg.Connection, lease: AiRunLease) -> bool:
    """Give a running run back to the queue without charging the attempt. False when
    the run no longer owned it. The caller owns the transaction and holds the lock."""
    return conn.execute(_RELEASE, lease.params()).rowcount == 1


def _ended(row: tuple[Any, ...] | None) -> EndedAiRun | None:
    if row is None:
        return None
    return EndedAiRun(input_tokens=int(row[0]), output_tokens=int(row[1]), cost=row[2])


# Locks the row, so a stop's hand-back and this write never interleave.
_LOCK_RUN = """
    SELECT attempts, status, locked_until FROM assignment_ai_runs
    WHERE id = %s FOR UPDATE
"""
# Usage is added whoever owns the run: it was spent. Only the owner writes progress
# and renews the lease, so a run that keeps working is never taken over, and the lease
# only has to outlast the longest single call (or the time from the claim to the first).
_RECORD = """
    UPDATE assignment_ai_runs
    SET input_tokens = input_tokens + %(input_tokens)s,
        output_tokens = output_tokens + %(output_tokens)s,
        cost = cost + %(cost)s,
        model = coalesce(%(model)s, model),
        progress = CASE WHEN %(owned)s AND %(set_progress)s
            THEN %(progress)s::jsonb ELSE progress END,
        locked_until = CASE WHEN %(owned)s
            THEN NOW() + make_interval(secs => %(lease_s)s)
            ELSE locked_until END
    WHERE id = %(id)s
    RETURNING locked_until
"""


class RunRecorder:
    """Writes one run's LLM usage and progress, and renews its lease with each write.

    Uses the job thread's connection and commits each write at once, so the form's
    page sees progress and spending while the run goes on.
    """

    def __init__(
        self, conn: psycopg.Connection, lease: AiRunLease, lease_s: int
    ) -> None:
        self._conn = conn
        self._lease = lease
        self._lease_s = lease_s
        # What this claim's calls cost, also those added after it lost the row: what a
        # discarded run's log line reports (the row's totals then belong to another).
        self.spent = EndedAiRun(input_tokens=0, output_tokens=0, cost=Decimal(0))

    def add_call(
        self, model: str | None, input_tokens: int, output_tokens: int, cost: Decimal
    ) -> None:
        """Add one LLM call's tokens and cost (a failed call: zeros, no model)."""
        self._write(
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost=cost,
        )

    def write_progress(self, progress: dict[str, Any]) -> None:
        """Replace the run's progress, as the form's page shows it."""
        self._write(progress=Jsonb(storable_json(progress)), set_progress=True)

    def renew(self) -> None:
        """Renew the lease after work that writes nothing (a sandbox run)."""
        self._write()

    def _write(
        self,
        *,
        model: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost: Decimal = Decimal(0),
        progress: Jsonb | None = None,
        set_progress: bool = False,
    ) -> None:
        """Write and commit, then raise AiRunLost if the run lost its row. A database
        error is rolled back and raised as it is: the job loop logs it and the run
        goes again once its lease runs out."""
        params = {
            **self._lease.params(),
            "lease_s": self._lease_s,
            "model": None if model is None else storable_text(model),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost": cost,
            "progress": progress,
            "set_progress": set_progress,
        }
        with self._lease.lock:
            try:
                renewed = self._store(params)
                self._conn.commit()
            except BaseException:
                # Never leave the row locked in an open transaction: a stop's
                # hand-back would wait on it.
                self._conn.rollback()
                raise
            self.spent = EndedAiRun(
                input_tokens=self.spent.input_tokens + input_tokens,
                output_tokens=self.spent.output_tokens + output_tokens,
                cost=self.spent.cost + cost,
            )
            if renewed is not None:
                # Only once committed: the next write compares against it.
                self._lease.token = renewed
        if renewed is None:
            raise AiRunLost()

    def _store(self, params: dict[str, Any]) -> datetime.datetime | None:
        row = self._conn.execute(_LOCK_RUN, (self._lease.run_id,)).fetchone()
        if row is None:
            return None
        owned = self._lease.owns(*row)
        updated = self._conn.execute(_RECORD, {**params, "owned": owned}).fetchone()
        if not owned or updated is None:
            return None
        renewed: datetime.datetime = updated[0]
        return renewed


@dataclass(frozen=True)
class StoredAiRun:
    """A run as stored, for the form's pages (tickets 176, 180) and tests."""

    id: int
    assignment_id: int
    teacher_id: int
    action: str
    status: str
    attempts: int
    request: dict[str, Any]
    progress: dict[str, Any] | None
    result: dict[str, Any] | None
    reason: str | None
    prompt_version: str | None
    model: str | None
    input_tokens: int
    output_tokens: int
    cost: Decimal
    created_at: datetime.datetime
    started_at: datetime.datetime | None
    finished_at: datetime.datetime | None
    closed_at: datetime.datetime | None


def get_ai_run(conn: psycopg.Connection, run_id: int) -> StoredAiRun | None:
    """The run by id, whoever asked for it: the caller checks access."""
    with conn.cursor(row_factory=psycopg.rows.class_row(StoredAiRun)) as cur:
        cur.execute(
            """
            SELECT id, assignment_id, teacher_id, action, status, attempts, request,
                   progress, result, reason, prompt_version, model, input_tokens,
                   output_tokens, cost, created_at, started_at, finished_at, closed_at
            FROM assignment_ai_runs
            WHERE id = %s
            """,
            (run_id,),
        )
        return cur.fetchone()


_RUN_COLUMNS = """id, assignment_id, teacher_id, action, status, attempts, request,
       progress, result, reason, prompt_version, model, input_tokens,
       output_tokens, cost, created_at, started_at, finished_at, closed_at"""


def latest_open_run(
    conn: psycopg.Connection, assignment_id: int, action: ActionName
) -> StoredAiRun | None:
    """The assignment's newest run of `action` whose proposals the teacher has not
    closed (accepted or discarded): what the form still shows (FR-116)."""
    with conn.cursor(row_factory=psycopg.rows.class_row(StoredAiRun)) as cur:
        cur.execute(
            f"SELECT {_RUN_COLUMNS} FROM assignment_ai_runs "  # noqa: S608 - constants
            "WHERE assignment_id = %s AND action = %s AND closed_at IS NULL "
            "ORDER BY id DESC LIMIT 1",
            (assignment_id, action),
        )
        return cur.fetchone()


def close_open_runs(
    conn: psycopg.Connection, assignment_id: int, action: ActionName
) -> None:
    """Close every unclosed run of `action` that has ended (a new run replaces their
    proposals). A queued or running one is left: it is `busy`, not replaceable."""
    conn.execute(
        "UPDATE assignment_ai_runs SET closed_at = NOW() "
        "WHERE assignment_id = %s AND action = %s AND closed_at IS NULL "
        "AND status IN ('done', 'failed')",
        (assignment_id, action),
    )


def close_run(conn: psycopg.Connection, run_id: int) -> bool:
    """Close one ended run. False when it was already closed or has not ended."""
    row = conn.execute(
        "UPDATE assignment_ai_runs SET closed_at = NOW() "
        "WHERE id = %s AND closed_at IS NULL AND status IN ('done', 'failed') "
        "RETURNING id",
        (run_id,),
    ).fetchone()
    return row is not None
