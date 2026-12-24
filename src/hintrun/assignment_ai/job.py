"""Running one claimed assignment AI run (FR-115, ticket 174): build the tools, call the
registered action once, store its result or failure.

Whatever the action raises ends the run `failed` with the exception's class name, and
so does a result the database cannot store. A spent budget ends it `failed` with reason
`budget`. A database error while the run writes, or a broken sandbox, is not the
action's doing: it goes to the job loop, and the run goes again after its lease. A
sandbox image of another runner, or a stop, hands the run back.
"""

import json
import logging
import threading
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import psycopg

from hintrun.assignment_ai.actions import ACTIONS
from hintrun.assignment_ai.budget import AiRunBudget, AiRunBudgetSpent
from hintrun.assignment_ai.queue import (
    AiRunLease,
    AiRunLost,
    ClaimedAiRun,
    EndedAiRun,
    RunRecorder,
    fail_ai_run,
    finish_ai_run,
    release_ai_run,
    storable_json,
)
from hintrun.assignment_ai.tools import (
    ActionTools,
    AiRunLLM,
    AiRunSandbox,
    AiRunSandboxMismatch,
)
from hintrun.config import Settings, draft_llm_config
from hintrun.drafts.budget import drafts_are_off
from hintrun.drafts.tools import DraftSandbox
from hintrun.llm import LLMProvider
from hintrun.sandbox import SandboxError
from hintrun.structured_logging import log_event

logger = logging.getLogger(__name__)

# The leases of the runs this process is running, by run id, so a stop can hand them
# back. One at a time today (worker.AI_RUN_SLOT), but the stop does not rely on it.
_LEASES: dict[int, AiRunLease] = {}
_RUNNING_LOCK = threading.Lock()
# Set by the first hand-back: a run claimed after it is handed back by its own run.
_STOPPING = threading.Event()
# Held by the one hand-back in progress; a second one returns at once.
_RELEASING = threading.Lock()
# How long a stop waits for a run's own write before leaving it to its lease.
RELEASE_WAIT_S = 5.0

# Why a run ends failed without its action running, or stops.
DRAFTS_OFF_REASON = "drafts_off"
UNKNOWN_ACTION_REASON = "unknown_action"
BUDGET_REASON = "budget"
# Why a run was handed back (the `reason` of `ai_run_released`).
WORKER_STOPPING = "worker_stopping"
SANDBOX_IMAGE_MISMATCH = "sandbox_image_mismatch"

# Errors storing a result that no rerun can fix.
_UNSTORABLE = (psycopg.DataError, UnicodeError)


def run_ai_run(
    conn: psycopg.Connection,
    settings: Settings,
    run: ClaimedAiRun,
    sandbox_for: Callable[[str], DraftSandbox],
    provider: LLMProvider | None,
) -> None:
    """Run the action a claimed run names and store its result or failure.

    `sandbox_for` gives the worker's sandbox path for a language, `provider` is the
    drafts' LLM (None: no provider, drafts and AI runs are off).
    """
    lease = AiRunLease.of(run)
    # Registered and checked under one lock with the stop's snapshot: either the stop
    # sees this run, or this run sees the stop and hands itself back.
    with _RUNNING_LOCK:
        _LEASES[run.id] = lease
        stopping = _STOPPING.is_set()
    try:
        log_event(
            logger,
            "ai_run_claimed",
            run_id=run.id,
            assignment_id=run.assignment_id,
            teacher_id=run.teacher_id,
            action=run.action,
            attempts=run.attempts,
            queue_wait_ms=run.queue_wait_ms,
        )
        if stopping:
            _release_one(conn, lease, WORKER_STOPPING)
            return
        _run(conn, settings, run, lease, sandbox_for, provider)
    finally:
        with _RUNNING_LOCK:
            if _LEASES.get(run.id) is lease:
                del _LEASES[run.id]


def _run(
    conn: psycopg.Connection,
    settings: Settings,
    run: ClaimedAiRun,
    lease: AiRunLease,
    sandbox_for: Callable[[str], DraftSandbox],
    provider: LLMProvider | None,
) -> None:
    started = time.monotonic()
    recorder = RunRecorder(conn, lease, settings.assignment_ai.lease_s)
    action = ACTIONS.get(run.action)
    prompt_version = None if action is None else action.prompt_version
    ending = _Ending(conn, settings, run, lease, recorder, started)
    if provider is None or drafts_are_off(settings):
        ending.fail(DRAFTS_OFF_REASON, prompt_version)
        return
    if action is None:
        ending.fail(UNKNOWN_ACTION_REASON, None)
        return
    budget = AiRunBudget(conn, settings, run.id, run.assignment_id)
    tools = ActionTools(
        llm=AiRunLLM(provider, recorder, budget, draft_llm_config(settings)),
        sandbox=AiRunSandbox(settings, sandbox_for, recorder),
        progress=recorder.write_progress,
        settings=settings,
    )
    try:
        result = action.run(run.request, tools)
        if not isinstance(result, dict):
            raise TypeError("the action did not return a JSON object")
        stored = storable_json(result)
        # Here, not at the write: a value JSON cannot hold fails the action, not the
        # job loop, where the run would go again after its lease.
        json.dumps(stored, allow_nan=False)
    except AiRunSandboxMismatch:
        # Not the run's fault and not a real attempt: back to the queue for the
        # restarted worker, as a submission is (NFR-13).
        conn.rollback()
        _release_one(conn, lease, SANDBOX_IMAGE_MISMATCH)
        return
    except AiRunLost:
        conn.rollback()
        ending.log_discarded()
        return
    except AiRunBudgetSpent:
        ending.fail(BUDGET_REASON, prompt_version)
        return
    except (psycopg.Error, SandboxError):
        # A write failed, or the sandbox itself did: not the action's fault. To the
        # job loop (`job_error`); the run goes again after its lease.
        conn.rollback()
        raise
    except Exception as e:  # noqa: BLE001 - an action's failure ends its run only
        ending.fail(type(e).__name__, prompt_version)
        return

    try:
        with lease.lock:
            ended = finish_ai_run(conn, lease, stored, action.prompt_version)
            conn.commit()
    except _UNSTORABLE as e:
        # A rerun would write the same result again and spend the budget twice.
        ending.fail(type(e).__name__, prompt_version)
        return
    ending.log(ended, None)


class _Ending:
    """How one run ends: failed or discarded, and its log line."""

    def __init__(
        self,
        conn: psycopg.Connection,
        settings: Settings,
        run: ClaimedAiRun,
        lease: AiRunLease,
        recorder: RunRecorder,
        started: float,
    ) -> None:
        self._conn = conn
        self._settings = settings
        self._run = run
        self._lease = lease
        self._recorder = recorder
        self._started = started

    def fail(self, reason: str, prompt_version: str | None) -> None:
        """End the run failed. `reason` is fixed or a class name: a message may quote
        the assignment's text."""
        conn = self._conn
        conn.rollback()  # a failed statement may have aborted the transaction
        with self._lease.lock:
            ended = fail_ai_run(conn, self._lease, reason, prompt_version)
            conn.commit()
        self.log(ended, reason)

    def log(self, ended: EndedAiRun | None, reason: str | None) -> None:
        """`ai_run_finished` with the row's totals over every attempt, or
        `ai_run_discarded` when the run no longer owned the row."""
        if ended is None:
            self.log_discarded()
            return
        run = self._run
        # Ids, counts and money only: never the request, prompts, code or results.
        fields: dict[str, Any] = {
            "run_id": run.id,
            "assignment_id": run.assignment_id,
            "teacher_id": run.teacher_id,
            "action": run.action,
            "status": "done" if reason is None else "failed",
            "reason": reason,
            "attempts": run.attempts,
            **_usage(self._settings, ended),
            "duration_ms": _elapsed_ms(self._started),
        }
        level = logging.INFO if reason is None else logging.WARNING
        log_event(logger, "ai_run_finished", level=level, **fields)

    def log_discarded(self) -> None:
        """The run lost its row (lease ran out or handed back on a stop): nothing of
        its result is stored. Its cost is this claim's calls, which were paid."""
        run = self._run
        log_event(
            logger,
            "ai_run_discarded",
            level=logging.WARNING,
            run_id=run.id,
            assignment_id=run.assignment_id,
            teacher_id=run.teacher_id,
            action=run.action,
            attempts=run.attempts,
            **_usage(self._settings, self._recorder.spent),
            duration_ms=_elapsed_ms(self._started),
            reason="lease_lost",
        )


def usage_fields(
    currency: str, input_tokens: int, output_tokens: int, cost: Decimal
) -> dict[str, Any]:
    """Tokens and cost as every AI run log line carries them."""
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost": f"{cost:f}",
        "currency": currency,
    }


def _usage(settings: Settings, spent: EndedAiRun) -> dict[str, Any]:
    return usage_fields(
        settings.llm.cost_currency,
        spent.input_tokens,
        spent.output_tokens,
        spent.cost,
    )


def release_running_ai_runs(connect: Callable[[], psycopg.Connection]) -> int:
    """Hand every run this process is running back to the queue, uncharged, as
    drafts.job.release_running_drafts does for drafts: their runs end with the process.
    A run that cannot be handed back is logged `ai_run_release_failed` and left to its
    lease; the others are still tried. Returns how many were handed back."""
    if not _RELEASING.acquire(blocking=False):
        return 0  # a hand-back is already running, maybe in this very thread
    try:
        with _RUNNING_LOCK:
            _STOPPING.set()
            leases = list(_LEASES.values())
        if not leases:
            return 0
        conn = connect()
        try:
            return sum(_release_one(conn, lease, WORKER_STOPPING) for lease in leases)
        finally:
            conn.close()
    finally:
        _RELEASING.release()


def _release_one(conn: psycopg.Connection, lease: AiRunLease, why: str) -> bool:
    """Hand one run back and log what happened. Never raises an Exception."""
    if not lease.lock.acquire(timeout=RELEASE_WAIT_S):
        _log_release_failed(lease, "busy")
        return False
    try:
        handed_back = release_ai_run(conn, lease)
        conn.commit()
    except Exception as e:  # noqa: BLE001 - the other runs are still tried
        _rollback_quietly(conn)
        _log_release_failed(lease, type(e).__name__)
        return False
    finally:
        lease.lock.release()
    log_event(
        logger,
        "ai_run_released" if handed_back else "ai_run_not_released",
        level=logging.WARNING,
        run_id=lease.run_id,
        attempts=lease.attempts,
        # Not handed back: its run had just ended it, or lost it to another run.
        reason=why if handed_back else "not_owned",
    )
    return handed_back


def _log_release_failed(lease: AiRunLease, reason: str) -> None:
    log_event(
        logger,
        "ai_run_release_failed",
        level=logging.ERROR,
        run_id=lease.run_id,
        attempts=lease.attempts,
        reason=reason,
    )


def _rollback_quietly(conn: psycopg.Connection) -> None:
    try:
        conn.rollback()
    except psycopg.Error:
        pass  # a broken connection: the next statement fails and is logged too


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
