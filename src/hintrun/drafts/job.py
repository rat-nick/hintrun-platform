"""Running one claimed draft (FR-90, D67): build what the agent is given, call it once,
check what it returns in the sandbox (`tools.final_check`, which alone sets
`verified`), store it.

The agent gets the request, the tools and the LLM, nothing else: no connection, no
settings, nothing about the teacher. Whatever it raises ends the draft `failed` with the
exception's class name, and so does an outcome the database cannot store; the job
thread goes on with the next job. A database error while a step is recorded, or a
broken sandbox, is not the agent's doing: it goes to the job loop, and the draft runs
again after its lease. A sandbox image of another runner hands the draft back.
"""

import logging
import threading
import time
from collections.abc import Callable

import psycopg

from hintrun.config import LanguageProfile, Settings, draft_llm_config
from hintrun.drafts.agents import agent_by_name
from hintrun.drafts.bans import (
    BANNED_KEY,
    ReferenceBans,
    checked_names,
    stored_uses,
)
from hintrun.drafts.budget import (
    BUDGET_SPENT_REASON,
    DraftBudget,
    DraftBudgetSpent,
    drafts_are_off,
)
from hintrun.drafts.check_note import check_sentence, with_check_sentence
from hintrun.drafts.contract import (
    Draft,
    DraftLost,
    DraftOutcome,
    DraftRequest,
    DraftTools,
)
from hintrun.drafts.draft_llm import DraftLLM
from hintrun.drafts.prompts import LANGUAGE_NOTES
from hintrun.drafts.queue import (
    ClaimedDraft,
    DraftLease,
    EndedDraft,
    fail_draft,
    finish_draft,
    outcome_as_json,
    release_draft,
)
from hintrun.drafts.steps import StepLog
from hintrun.drafts.tools import (
    CaseRunner,
    DraftSandbox,
    SandboxImageMismatch,
    SandboxTools,
    final_check,
)
from hintrun.limits import default_limits
from hintrun.llm import LLMProvider
from hintrun.sandbox import SandboxError
from hintrun.structured_logging import log_event

logger = logging.getLogger(__name__)

# The leases of the drafts this process is running, by draft id, so a stop can hand
# them back.
_LEASES: dict[int, DraftLease] = {}
_RUNNING_LOCK = threading.Lock()
# Set by the first hand-back: the process is stopping, so a draft claimed just now is
# handed back by its own run instead of being started.
_STOPPING = threading.Event()
# Held by the one hand-back in progress. A second one (a SIGTERM's handler on the main
# thread while main itself is handing back) returns at once instead of waiting on
# locks its own thread holds.
_RELEASING = threading.Lock()
# How long a stop waits for a run to finish a write of its own (a step, the outcome)
# before it leaves that draft to its lease: a stop must not hang on a stuck database.
RELEASE_WAIT_S = 5.0

# Why a draft was handed back (the `reason` of `draft_released`).
WORKER_STOPPING = "worker_stopping"
SANDBOX_IMAGE_MISMATCH = "sandbox_image_mismatch"

# Errors storing an outcome that no rerun can fix: the text itself cannot be stored.
_UNSTORABLE = (psycopg.DataError, UnicodeError)


# Why a draft fails at once: drafts.monthly_cost_cap is 0 or llm.provider is empty.
DRAFTS_OFF_REASON = "drafts_off"
# Why a draft fails at once: its language has no profile (any more), or one the job
# does not draft (`draftable`).
UNKNOWN_LANGUAGE_REASON = "unknown_language"


def draftable(name: str) -> bool:
    """Whether the job drafts in this configured profile, of either kind: only with
    its prompt notes (`drafts.prompts.LANGUAGE_NOTES`), since drafted without them it
    would come back in another language, or the agent would fail on the missing
    entry. The tools run both kinds (Flask: ticket 116), and the prompts write both
    (Flask: ticket 117)."""
    return name in LANGUAGE_NOTES


def tools_and_llm(
    settings: Settings,
    profile: LanguageProfile,
    runner: CaseRunner,
    budget: DraftBudget,
    provider: LLMProvider,
    steps: StepLog,
    banned: tuple[str, ...],
) -> tuple[DraftTools, LLMProvider]:
    """The tools and the LLM a draft's agent uses: each asks `budget` before a call
    and records the call in `steps`. The tools run code with the language's defaults
    for a new assignment unless the agent gives a draft's own, and refuse a reference
    solution that uses a `banned` name (`bans.ReferenceBans`: the LLM tells them which
    code is one)."""
    time_limit_ms, memory_limit_mb = default_limits(settings.sandbox, profile)
    bans = ReferenceBans(banned)
    tools = SandboxTools(
        runner,
        budget,
        settings.sandbox,
        bans,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
    )
    llm = DraftLLM(
        provider, steps, budget, draft_llm_config(settings), bans.note_answer
    )
    return tools, llm


def run_draft(
    conn: psycopg.Connection,
    settings: Settings,
    draft: ClaimedDraft,
    sandbox: DraftSandbox,
    provider: LLMProvider | None,
) -> None:
    """Run the configured agent on a claimed draft, check what it returns, and store
    its outcome or failure.

    `sandbox` is the worker's submission path, `provider` the draft LLM (None: no
    provider configured, drafts are off). Database errors other than an unstorable
    outcome propagate to the job loop, which logs them; the draft's lease then runs
    out and it is claimed again (at most drafts.max_attempts).
    """
    lease = DraftLease.of(draft)
    # Registered and checked under one lock with the stop's snapshot: either the stop
    # sees this draft, or this run sees the stop and hands its draft back itself.
    with _RUNNING_LOCK:
        _LEASES[draft.id] = lease
        stopping = _STOPPING.is_set()
    try:
        log_event(
            logger,
            "draft_claimed",
            draft_id=draft.id,
            teacher_id=draft.teacher_id,
            attempts=draft.attempts,
            queue_wait_ms=draft.queue_wait_ms,
        )
        if stopping:
            _release_one(conn, lease, WORKER_STOPPING)
            return
        _run(conn, settings, draft, lease, sandbox, provider)
    finally:
        with _RUNNING_LOCK:
            if _LEASES.get(draft.id) is lease:
                del _LEASES[draft.id]


def _run(
    conn: psycopg.Connection,
    settings: Settings,
    draft: ClaimedDraft,
    lease: DraftLease,
    sandbox: DraftSandbox,
    provider: LLMProvider | None,
) -> None:
    started = time.monotonic()
    if provider is None or drafts_are_off(settings):
        _fail(conn, settings, draft, lease, started, DRAFTS_OFF_REASON)
        return
    profile = settings.languages.get(draft.language)
    if profile is None or not draftable(draft.language):
        _fail(conn, settings, draft, lease, started, UNKNOWN_LANGUAGE_REASON)
        return
    agent = agent_by_name(settings.drafts.agent)  # checked when the worker started
    steps = StepLog(
        conn, lease, settings.drafts.lease_s, settings.drafts.step_answer_max_chars
    )
    budget = DraftBudget(conn, draft.id, settings.drafts, settings.llm.budget_timezone)
    runner = CaseRunner(
        sandbox, steps, settings.drafts.output_max_chars, profile.test_kind
    )
    # The names the prompts list (choices.banned_names), where the language is checked.
    banned = checked_names(profile, draft.forbidden)
    tools, llm = tools_and_llm(
        settings, profile, runner, budget, provider, steps, banned
    )
    time_limit_ms, memory_limit_mb = default_limits(settings.sandbox, profile)
    request = DraftRequest(
        topic=draft.topic,
        language=draft.language,
        language_label=profile.label,
        test_kind=profile.test_kind,
        ui_language=draft.ui_language,
        max_rounds=settings.drafts.max_rounds,
        default_time_limit_ms=time_limit_ms,
        default_memory_limit_mb=memory_limit_mb,
        story=draft.story,
        forbidden=tuple(draft.forbidden),
    )
    try:
        outcome = agent(request, tools, llm)
        if not isinstance(outcome, DraftOutcome):
            raise TypeError("the agent did not return a DraftOutcome")
        # In the try: an outcome whose fields have the wrong types fails here, not
        # later in the job loop, where the draft would run again after its lease.
        stored = outcome_as_json(outcome)
        # The job's own check, never the agent's word: only it makes a draft verified.
        # On the text as stored, so `verified` is about what the teacher will open.
        verified = False
        if stored["draft"] is not None:
            checked = final_check(
                Draft.model_validate(stored["draft"]),
                runner,
                settings.sandbox,
                settings.submissions.max_code_chars,
                banned,
            )
            verified = checked.verified
            if checked.banned:
                # What the page says the check refused: kept with the outcome, so it
                # is what the check decided, not what today's config would.
                stored[BANNED_KEY] = stored_uses(checked.banned)
            # The note says what the check found, so it never contradicts the page.
            sentence = check_sentence(
                draft.ui_language, verified, banned=bool(checked.banned)
            )
            stored["note"] = with_check_sentence(stored["note"], sentence)
    except SandboxImageMismatch:
        # Not the draft's fault and not a real attempt: back to the queue for the
        # restarted worker, as a submission is (NFR-13).
        conn.rollback()
        _release_one(conn, lease, SANDBOX_IMAGE_MISMATCH)
        return
    except DraftBudgetSpent:
        # The agent asked again after its budget was refused: it returned nothing.
        _fail(conn, settings, draft, lease, started, BUDGET_SPENT_REASON)
        return
    except DraftLost:
        conn.rollback()
        _log_discarded(draft, started)
        return
    except (psycopg.Error, SandboxError):
        # Recording a step failed, or the sandbox itself did (Docker, the runner):
        # not the agent's fault. To the job loop (`job_error`), and the draft runs
        # again after its lease, as a submission does; its cost budget spans attempts.
        conn.rollback()
        raise
    except Exception as e:  # noqa: BLE001 - an agent's failure ends its draft only
        _fail(conn, settings, draft, lease, started, type(e).__name__)
        return

    try:
        with lease.lock:
            ended = finish_draft(conn, lease, stored, verified=verified)
            conn.commit()
    except _UNSTORABLE as e:
        # A rerun would write the same text again and spend the budget twice.
        _fail(conn, settings, draft, lease, started, type(e).__name__)
        return
    _log_ended(settings, draft, ended, started, verified=verified)


def _fail(
    conn: psycopg.Connection,
    settings: Settings,
    draft: ClaimedDraft,
    lease: DraftLease,
    started: float,
    reason: str,
) -> None:
    """End the draft failed. `reason` is a class name only: a message may quote the
    topic or generated text."""
    conn.rollback()  # a failed statement may have aborted the transaction
    with lease.lock:
        ended = fail_draft(conn, lease, reason)
        conn.commit()
    _log_ended(settings, draft, ended, started, verified=False, reason=reason)


def release_running_drafts(connect: Callable[[], psycopg.Connection]) -> int:
    """Hand every draft this process is running back to the queue, uncharged.

    For a stop (SIGTERM on a deploy, a runner mismatch): their runs end with the
    process, and the drafts run again from the start on the next claim instead of
    waiting out their lease and losing an attempt. Their runs can no longer write as
    owner: their next step stops them (DraftLost) and their outcome is discarded.
    Connects only when there is a draft to hand back; `connect` should bound its
    waits (the worker's sets connect, statement and lock timeouts). A draft that
    cannot be handed back is logged `draft_release_failed` and left to its lease; the
    others are still tried. Returns how many were handed back.
    """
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


def _release_one(conn: psycopg.Connection, lease: DraftLease, why: str) -> bool:
    """Hand one draft back and log what happened, with `why` as the reason. Never
    raises an Exception."""
    if not lease.lock.acquire(timeout=RELEASE_WAIT_S):
        _log_release_failed(lease, "busy")
        return False
    try:
        handed_back = release_draft(conn, lease)
        conn.commit()
    except Exception as e:  # noqa: BLE001 - the other drafts are still tried
        _rollback_quietly(conn)
        _log_release_failed(lease, type(e).__name__)
        return False
    finally:
        lease.lock.release()
    log_event(
        logger,
        "draft_released" if handed_back else "draft_not_released",
        level=logging.WARNING,
        draft_id=lease.draft_id,
        attempts=lease.attempts,
        # Not handed back: its run had just ended it, or lost it to another run.
        reason=why if handed_back else "not_owned",
    )
    return handed_back


def _log_release_failed(lease: DraftLease, reason: str) -> None:
    log_event(
        logger,
        "draft_release_failed",
        level=logging.ERROR,
        draft_id=lease.draft_id,
        attempts=lease.attempts,
        reason=reason,
    )


def _rollback_quietly(conn: psycopg.Connection) -> None:
    try:
        conn.rollback()
    except psycopg.Error:
        pass  # a broken connection: the next statement fails and is logged too


def _log_ended(
    settings: Settings,
    draft: ClaimedDraft,
    ended: EndedDraft | None,
    started: float,
    *,
    verified: bool,
    reason: str | None = None,
) -> None:
    if ended is None:
        _log_discarded(draft, started)
        return
    failed = {} if reason is None else {"reason": reason}
    # Ids, counts and money only: never the topic, generated code or text.
    log_event(
        logger,
        "draft_finished",
        level=logging.INFO if reason is None else logging.WARNING,
        draft_id=draft.id,
        teacher_id=draft.teacher_id,
        status="done" if reason is None else "failed",
        attempts=draft.attempts,
        steps=ended.steps,
        cost=f"{ended.total_cost:f}",
        currency=settings.llm.cost_currency,
        duration_ms=_elapsed_ms(started),
        verified=verified,
        **failed,
    )


def _log_discarded(draft: ClaimedDraft, started: float) -> None:
    """The run lost its draft (lease ran out or handed back on a stop): nothing of its
    outcome is stored."""
    log_event(
        logger,
        "draft_discarded",
        level=logging.WARNING,
        draft_id=draft.id,
        teacher_id=draft.teacher_id,
        attempts=draft.attempts,
        duration_ms=_elapsed_ms(started),
        reason="lease_lost",
    )


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
