import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal

import psycopg
from psycopg.conninfo import make_conninfo

from hintrun.assignment_ai.job import (
    release_running_ai_runs,
    run_ai_run,
    usage_fields,
)
from hintrun.assignment_ai.queue import (
    ClaimedAiRun,
    abandon_exhausted_ai_runs,
    claim_ai_run,
)
from hintrun.config import LanguageProfile, Settings, load_settings, sandbox_images
from hintrun.db import connect
from hintrun.db_assignments import get_assignment
from hintrun.db_hints import get_current_monthly_spending, get_hint_context, insert_hint
from hintrun.db_queue import (
    INVALID_TEST_FILE,
    ClaimedHintRequest,
    ClaimedJob,
    abandon_exhausted_jobs,
    claim_hint_request,
    claim_job,
    fail_job,
    finish_job,
    release_job,
)
from hintrun.drafts.agents import agent_by_name
from hintrun.drafts.budget import drafts_are_off
from hintrun.drafts.job import release_running_drafts, run_draft
from hintrun.drafts.queue import ClaimedDraft, abandon_exhausted_drafts, claim_draft
from hintrun.drafts.tools import DraftSandbox
from hintrun.flask_harness import EXIT_DATABASE_SQL_FAILED
from hintrun.hint_choice import HintChoice
from hintrun.hint_pipeline import (
    HintOutcome,
    HintSuccess,
    generate_hint,
    in_reference_arm,
)
from hintrun.judging import Verdict, http_verdict, outputs_match
from hintrun.llm import LLMProvider
from hintrun.prompt_builder import (
    FailingTest,
    PromptTooLargeError,
    build_prompt,
    database_sql,
    failing_tests_from_results,
    hint_on_choice,
    load_templates,
    prompt_choice,
    shown_failing_tests,
)
from hintrun.providers import build_draft_provider, build_provider
from hintrun.reference_checks import (
    ClaimedReferenceCheck,
    abandon_exhausted_reference_checks,
    claim_reference_check,
    fail_reference_check,
    finish_reference_check,
    release_reference_check,
)
from hintrun.results import JudgeResult, Outcome
from hintrun.roster_previews import ExpiredPreviewSweeper
from hintrun.runner import CaseInput, KillReason, RunRequest, RunResult
from hintrun.sandbox import (
    ReadyContainers,
    RunnerMismatch,
    SandboxError,
    check_runner_version,
    remove_leftover_containers,
    remove_ready_containers,
    run_submission,
    runner_sha256,
)
from hintrun.structured_logging import configure_logging, log_event
from hintrun.testcases import (
    SQL_RECHECK_TIMEOUT_S,
    AnyTestFile,
    HttpCase,
    HttpTestFile,
    SqlCheckUnconfirmedError,
    cases_by_name,
    check_database_sql,
    file_kind,
    harness_request,
    parse_test_file,
)
from hintrun.tracebacks import (
    NO_ANSWER_MESSAGE,
    CrashNotes,
    build_stopped_message,
    exit_message,
)
from hintrun.wakeup import Wakeup, listen_for_jobs

logger = logging.getLogger(__name__)

KILL_OUTCOMES: dict[KillReason, Outcome] = {
    "time": "tle",
    # Only the container's flat memory limit kills (D49); the assignment's limit is
    # judged below, from the measured peak.
    "memory": "mle",
    "output": "ole",
}
KB_PER_MB = 1024
# Exit code when the sandbox image was built from another runner.py (NFR-13). Any
# non-zero code makes systemd restart the worker (Restart=always), from the checkout
# as it is now.
EXIT_RUNNER_MISMATCH = 3
# Shown in the log line: the command that rebuilds the image from the checkout. A log
# value cannot contain spaces (structured_logging), hence the underscore.
REBUILD_HINT = "make_sandbox-image"
# Why a submission whose language has no profile any more is failed (fixed text, it can
# be shown to the student): resubmitting in another language is the only way out.
UNKNOWN_LANGUAGE_REASON = "unknown language"
# Why a submission in a language of the other kind (a web app for a stdin assignment, or
# a program for a web one, FR-75) is failed. Fixed text, like the one above.
TEST_KIND_MISMATCH_REASON = "language does not fit the assignment"
# Why a job (a submission or a reference check) whose last allowed run lost its lease
# is failed.
MAX_ATTEMPTS_REASON = "max attempts reached"
# At most one reference check runs in this worker process at a time (FR-82: students
# first). A job thread that cannot take it does not claim checks.
CHECK_SLOT = threading.Semaphore(1)
# At most one assignment AI run in this worker process at a time (FR-115), for its whole
# run, as for checks.
AI_RUN_SLOT = threading.Semaphore(1)


class Slots:
    """At most `limit` holders at a time, the limit given at each take, so it follows
    the settings the round runs with (drafts.max_running)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._taken = 0

    def try_take(self, limit: int) -> bool:
        with self._lock:
            if self._taken >= limit:
                return False
            self._taken += 1
            return True

    def give_back(self) -> None:
        with self._lock:
            self._taken -= 1


# Drafts running in this worker process (FR-90): at most drafts.max_running, each for
# its whole run. A job thread that cannot take a slot does not claim drafts.
DRAFT_SLOTS = Slots()
# Idle threads sleep on these until the listener passes on a NOTIFY of their kind, or
# for at most worker.poll_interval_s (NFR-17). Job threads take submissions, checks
# and drafts.
JOB_WAKEUP = Wakeup()
HINT_WAKEUP = Wakeup()
# Set by a stop signal (remove_ready_containers_on_stop) and before main exits: job
# threads claim nothing more while the ready containers are removed, so no job is
# claimed only to be cut off a moment later. Jobs already running are still cut off
# when the process ends, as before (their lease runs out and they run again). Not the
# guard's event, which main reads as a runner mismatch.
STOPPING = threading.Event()
WAKEUPS = {
    "submission": JOB_WAKEUP,
    "reference_check": JOB_WAKEUP,
    "draft": JOB_WAKEUP,
    "ai_run": JOB_WAKEUP,
    "hint": HINT_WAKEUP,
}


class RunnerGuard:
    """Knows which runner.py this process loaded, and stops the worker once if a
    sandbox image (one per language, D55) carries another one (NFR-13).

    Shared by the job threads: the first one to confirm a mismatch logs it and sets
    `stopped`; the others see the flag and stop without logging again.
    """

    def __init__(self, images: Sequence[str], expected_sha256: str) -> None:
        self.images = list(images)
        self.expected_sha256 = expected_sha256
        self.stopped = threading.Event()
        self._lock = threading.Lock()

    def check(self) -> RunnerMismatch | None:
        """A mismatch of any configured image, None when every one matches.

        Every image is inspected. A real mismatch (label differs or missing) wins over
        an image Docker cannot show, because only a real one stops a running worker
        (confirm_mismatch): a busy daemon on one image must not hide a stale other.
        """
        mismatches = []
        for image in self.images:
            mismatch = check_runner_version(image, self.expected_sha256)
            if mismatch is not None:
                mismatches.append(replace(mismatch, image=image))
        for mismatch in mismatches:
            if mismatch.reason != "image_unreadable":
                return mismatch
        return mismatches[0] if mismatches else None

    def confirm_mismatch(self) -> bool:
        """After a sandbox failure: was the image built from another runner.py?

        Any SandboxError, not one error message: a changed result field, exit code or
        error text must not fail jobs one by one either. One `docker image inspect`,
        only on this rare path. An image Docker cannot show right now (timeout, busy
        daemon) proves nothing, so the job takes the ordinary retry path.
        """
        if self.stopped.is_set():
            return True
        mismatch = self.check()
        if mismatch is None or mismatch.reason == "image_unreadable":
            return False
        self.stop(mismatch)
        return True

    def stop(self, mismatch: RunnerMismatch) -> None:
        """Log the mismatch, once for the whole process, and tell the threads to end."""
        with self._lock:
            if self.stopped.is_set():
                return
            image_runner = mismatch.image_runner_sha256
            log_event(
                logger,
                "sandbox_image_mismatch",
                level=logging.ERROR,
                reason=mismatch.reason,
                image=mismatch.image,
                # 12 characters are enough to compare with
                # `cat runner.py flask_harness.py | sha256sum` (sandbox.runner_sha256).
                worker_runner=self.expected_sha256[:12],
                image_runner=image_runner[:12] if image_runner else None,
                fix=REBUILD_HINT,
            )
            self.stopped.set()


def main() -> None:
    settings = load_settings()
    configure_logging(settings.logging)
    # Hashed once, now: a `git pull` can change the file under a running worker, but
    # the requests are built by the code already in memory.
    guard = RunnerGuard(sandbox_images(settings), runner_sha256())
    # A worker that crashed mid-job leaves its container running; it holds memory and
    # a process slot until somebody removes it. This must run before the job threads
    # start, or it would remove the containers they are using. Also before the version
    # check, so a restart loop on a wrong image still cleans up.
    log_event(
        logger,
        "sandbox_cleanup",
        removed=remove_leftover_containers(settings.sandbox.owner_label),
    )
    exit_if_image_differs(guard)
    # A name nobody registered raises here, before any draft is claimed (FR-90).
    agent_by_name(settings.drafts.agent)
    remove_ready_containers_on_stop()
    provider = build_provider(settings.llm)
    if provider is None:
        log_event(logger, "hints_disabled", level=logging.WARNING, reason="no_provider")
    # Drafts (FR-90) have their own model, prices and budget; off, a claimed draft
    # fails at once with reason drafts_off.
    draft_llm = build_draft_provider(settings)
    log_if_drafts_off(settings)

    # Wakes job and hint threads alike when a job is committed (NFR-17).
    start_listener(settings, guard.stopped)
    # Hints have their own threads so that a slow LLM call never holds up the next
    # student's test run (D45). Without a provider there is nothing for them to do.
    hint_threads: list[threading.Thread] = []
    if provider is not None:
        hint_threads = start_threads(
            "hint",
            settings.worker.hint_threads,
            lambda: hint_loop(settings, provider),
        )
    job_threads = start_threads(
        "job",
        settings.worker.concurrency,
        lambda: job_loop(settings, guard, draft_llm),
    )
    log_event(
        logger,
        "worker_started",
        concurrency=len(job_threads),
        hint_threads=len(hint_threads),
    )
    # Expired roster previews hold password hashes and names of minors (FR-112).
    sweeper = ExpiredPreviewSweeper(settings.worker.preview_sweep_interval_s, connect)
    dead = wait_until_one_dies(
        job_threads + hint_threads, settings.worker.poll_interval_s, sweeper.tick
    )
    if guard.stopped.is_set():
        # Already logged by the thread that found it. The other job threads hand their
        # jobs back too (each one's run fails the same way, within seconds), so wait
        # for them, but never longer than one job may take.
        wait_for_threads(job_threads, settings.worker.job_timeout_s)
        # Each thread removed its own; this catches one still busy after the wait.
        stop_job_threads()
        sys.exit(EXIT_RUNNER_MISMATCH)
    # A dead thread silently lowers capacity, so the whole process exits instead and
    # systemd restarts it. In-flight jobs and hint requests of the other threads are
    # taken again once their lease runs out, the same as after a crash.
    log_event(logger, "worker_thread_died", level=logging.ERROR, thread=dead.name)
    stop_job_threads()
    sys.exit(1)


def log_if_drafts_off(settings: Settings) -> None:
    """At startup: say when drafts are off, by the rule the job and the teacher's page
    apply (drafts.budget.drafts_are_off)."""
    if not drafts_are_off(settings):
        return
    reason = "no_provider" if not settings.llm.provider else "monthly_cost_cap_zero"
    log_event(logger, "drafts_disabled", level=logging.WARNING, reason=reason)


def exit_if_image_differs(guard: RunnerGuard) -> None:
    """Refuse to start when the image was built from another runner.py (NFR-13).

    Before any job is claimed: otherwise every job fails one by one, each charged an
    attempt, until somebody notices. systemd restarts the worker every few seconds,
    so it starts by itself once the image is rebuilt.
    """
    mismatch = guard.check()
    if mismatch is not None:
        guard.stop(mismatch)
        sys.exit(EXIT_RUNNER_MISMATCH)


# What systemd (SIGTERM) and Ctrl-C (SIGINT) send.
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)


def remove_ready_containers_on_stop() -> None:
    """On SIGTERM (systemd) or SIGINT (Ctrl-C), remove the threads' ready containers
    and start no more, then die of the signal as before.

    They would otherwise idle until the next start, or for good after `systemctl stop`
    (NFR-18). Only this process's ready ones: a running job's container ends with the
    process and the next start's cleanup removes it, as before, and a dev worker's
    Ctrl-C leaves other checkouts' test containers alone.
    """

    def stop(signum: int, frame: object) -> None:
        # First, for both signals: a second one (either) stops the process at once
        # instead of entering this handler again while it holds the registry's lock,
        # and the one sent below makes systemd see a stop by signal, not an exit code.
        for each in STOP_SIGNALS:
            signal.signal(each, signal.SIG_DFL)
        log_event(
            logger,
            "worker_stopping",
            signal=signal.Signals(signum).name,
            removed=stop_job_threads(),
        )
        os.kill(os.getpid(), signum)

    for signum in STOP_SIGNALS:
        signal.signal(signum, stop)


def stop_job_threads() -> int:
    """Before the process ends: no job thread claims another job or starts another
    container, and the waiting ones are removed. Returns how many were removed.

    The drafts this process runs are handed back to the queue too (FR-90): a draft
    runs for minutes, so it would otherwise wait out its lease and lose an attempt to
    every deploy. So are its assignment AI runs (FR-115).
    """
    STOPPING.set()
    removed = remove_ready_containers()
    hand_back_running_drafts()
    hand_back_running_ai_runs()
    return removed


def hand_back_running_drafts() -> None:
    """Never raises: a stop must go on even when the database cannot be reached (the
    drafts then wait out their lease, as before)."""
    try:
        release_running_drafts(_hand_back_connect)
    except Exception as e:  # noqa: BLE001 - the stop must not fail on it
        log_event(
            logger,
            "draft_release_failed",
            level=logging.ERROR,
            reason=type(e).__name__,
        )


def hand_back_running_ai_runs() -> None:
    """As hand_back_running_drafts, for assignment AI runs."""
    try:
        release_running_ai_runs(_hand_back_connect)
    except Exception as e:  # noqa: BLE001 - the stop must not fail on it
        log_event(
            logger,
            "ai_run_release_failed",
            level=logging.ERROR,
            reason=type(e).__name__,
        )


# The hand-back runs in a stop, even in the signal handler: every wait is bounded, so a
# vanished database or a locked row cannot hang it. Plumbing, not a tunable.
HAND_BACK_SESSION_OPTIONS = "-c statement_timeout=5000 -c lock_timeout=2000"


def _hand_back_connect() -> psycopg.Connection:
    url = make_conninfo(
        os.environ["DATABASE_URL"],
        **LISTENER_CONNECT_OPTIONS,
        options=HAND_BACK_SESSION_OPTIONS,
    )
    return psycopg.connect(url)


def wait_for_threads(threads: list[threading.Thread], timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    for thread in threads:
        thread.join(timeout=max(0.0, deadline - time.monotonic()))


def start_threads(
    prefix: str, count: int, target: Callable[[], None]
) -> list[threading.Thread]:
    # Threads, not processes: a job mostly waits on `docker run` and a hint on the
    # LLM's HTTP answer, and waiting releases the GIL. One process also keeps the
    # startup cleanup above correct, which would remove a sibling process's
    # containers (D45).
    # daemon=True: when the process exits, the threads go with it instead of keeping
    # it alive.
    threads = [
        threading.Thread(target=target, name=f"{prefix}-{i}", daemon=True)
        for i in range(count)
    ]
    for thread in threads:
        thread.start()
    return threads


# The listener idles for hours, so a database that vanished without a word must show up
# as an error quickly (worker_listen_lost), not after TCP's ~15 min of retransmissions.
# Connection plumbing, not a tunable: jobs never depend on it (polling is the fallback).
LISTENER_CONNECT_OPTIONS: dict[str, int] = {
    "connect_timeout": 10,
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
    "tcp_user_timeout": 30_000,
}


def _listener_connect() -> psycopg.Connection:
    url = make_conninfo(os.environ["DATABASE_URL"], **LISTENER_CONNECT_OPTIONS)
    return psycopg.connect(url)


def start_listener(settings: Settings, stop: threading.Event) -> threading.Thread:
    """The one connection that LISTENs for new jobs and wakes the idle threads.

    Not watched by wait_until_one_dies: it never raises, and without it the threads
    still find every job by polling.
    """
    thread = threading.Thread(
        target=listen_for_jobs,
        args=(_listener_connect, WAKEUPS, settings.worker.poll_interval_s, stop),
        name="listener",
        daemon=True,
    )
    thread.start()
    return thread


def wait_until_one_dies(
    threads: list[threading.Thread],
    poll_interval_s: float,
    on_tick: Callable[[], None] | None = None,
) -> threading.Thread:
    """Block until any thread has stopped and return it.

    Hint loops never return. A job loop returns only after the RunnerGuard stopped
    the worker; otherwise a stopped thread means it died. `on_tick` runs once per
    poll on the main thread (housekeeping that must not raise).
    """
    while True:
        for thread in threads:
            if not thread.is_alive():
                return thread
        if on_tick is not None:
            on_tick()
        time.sleep(poll_interval_s)


def hint_lease_s(settings: Settings) -> int:
    """How long a hint thread owns a request: every attempt may run to the timeout."""
    return (
        settings.hints.max_attempts * settings.llm.timeout_s
        + settings.worker.lease_margin_s
    )


def hint_loop(settings: Settings, provider: LLMProvider) -> None:
    """Answer hint requests forever (D47). One per thread, with its own connection.

    Requests live in the database, not in memory, so a crash loses none: the lease
    runs out and another thread takes the request, as long as the student's page is
    still waiting for it.
    """
    conn = connect()
    while True:
        # Read before the claim, so a request committed after it still wakes us.
        seen = HINT_WAKEUP.generation
        request = claim_hint_request(
            conn, hint_lease_s(settings), settings.hints.pending_timeout_s
        )
        conn.commit()  # commit the claim so other hint threads skip it
        if request is None:
            HINT_WAKEUP.wait(seen, settings.worker.poll_interval_s)
            continue
        request_hint_safely(conn, settings, provider, request)


def job_loop(
    settings: Settings, guard: RunnerGuard, draft_llm: LLMProvider | None = None
) -> None:
    """Claim and run jobs until the guard stops the worker. One per thread, with its
    own connection. `draft_llm` is the drafts' provider (None: drafts are off).

    psycopg connections must not be shared between threads that run transactions at
    the same time, so each loop opens its own. SKIP LOCKED in claim_job keeps two
    loops from taking the same job.
    """
    conn = connect()
    # This thread's next container, started before its job arrives (NFR-18).
    ready = ReadyContainers(settings.sandbox)
    try:
        while not guard.stopped.is_set() and not STOPPING.is_set():
            claim_and_run_one(conn, settings, guard, ready, draft_llm=draft_llm)
    finally:
        # Also after a runner mismatch: a container of the stale image must not stay.
        ready.close()


def claim_and_run_one(
    conn: psycopg.Connection,
    settings: Settings,
    guard: RunnerGuard,
    ready: ReadyContainers | None = None,
    *,
    draft_llm: LLMProvider | None = None,
) -> None:
    """One round of the job loop: claim a submission, or else a reference check (FR-82),
    or else an assignment AI run (FR-115), or else a draft (FR-90), run it, store it,
    then have the thread's next container started (`ready`, NFR-18; without it each
    run starts its own). A draft and an AI run use `draft_llm`; without one they fail
    at once (drafts_off)."""
    # Reset every round so a log line never names the previous job.
    job: ClaimedJob | None = None
    check: ClaimedReferenceCheck | None = None
    ai_run: ClaimedAiRun | None = None
    draft: ClaimedDraft | None = None
    holds_check_slot = False
    holds_ai_run_slot = False
    holds_draft_slot = False
    idle = False
    failed = False
    # Read before the claim, so a job committed after it still wakes this thread.
    seen = JOB_WAKEUP.generation
    try:
        max_attempts = settings.worker.max_retries + 1
        abandon_exhausted_jobs(conn, MAX_ATTEMPTS_REASON, max_attempts)
        _abandon_checks(conn, max_attempts)
        _abandon_drafts(conn, settings.drafts.max_attempts)
        _abandon_ai_runs(conn, settings)
        conn.commit()

        if STOPPING.is_set():
            return  # the process is ending: a job claimed now would be cut off
        job = claim_job(conn, settings.worker.job_timeout_s, max_attempts)
        if job is None:
            # Students come first: a check is taken only when no submission is, and
            # by one thread at a time, so the other threads stay free for submissions
            # that arrive while it runs.
            holds_check_slot = CHECK_SLOT.acquire(blocking=False)
            if holds_check_slot:
                check = claim_reference_check(
                    conn, settings.worker.job_timeout_s, max_attempts
                )
            if check is None:
                # Given back at once: a draft runs for minutes, and checks must not
                # wait for it.
                if holds_check_slot:
                    CHECK_SLOT.release()
                    holds_check_slot = False
                # A teacher may be waiting at the form for an AI run; a draft is read
                # later. One AI run at a time, so the other threads stay free.
                holds_ai_run_slot = AI_RUN_SLOT.acquire(blocking=False)
                if holds_ai_run_slot:
                    ai_run = claim_ai_run(
                        conn,
                        settings.assignment_ai.lease_s,
                        settings.assignment_ai.max_attempts,
                    )
                if ai_run is None:
                    if holds_ai_run_slot:
                        AI_RUN_SLOT.release()
                        holds_ai_run_slot = False
                    draft, holds_draft_slot = _claim_draft_in_a_slot(conn, settings)
        # Commits the claim so other workers see it, or ends the empty claim's
        # transaction: an idle thread must not sit in an open one.
        conn.commit()

        if job is not None:
            log_event(
                logger,
                "job_claimed",
                submission_id=job.id,
                assignment_id=job.assignment_id,
                attempts=job.attempts,
                queue_wait_ms=job.queue_wait_ms,
                language=job.language,
            )
            run_job(conn, settings, job, ready)
        elif check is not None:
            run_reference_check(conn, settings, check, ready)
        elif ai_run is not None:
            run_ai_run(
                conn,
                settings,
                ai_run,
                lambda language: draft_sandbox(settings, language, guard, ready),
                draft_llm,
            )
        elif draft is not None:
            sandbox = draft_sandbox(settings, draft.language, guard, ready)
            run_draft(conn, settings, draft, sandbox, draft_llm)
        else:
            idle = True
    except Exception as e:  # noqa: BLE001 - the loop must survive any single failure
        conn.rollback()
        claimed = job is not None or check is not None
        if claimed and isinstance(e, SandboxError) and guard.confirm_mismatch():
            # Not the student's fault and not a real attempt: back to the front of
            # the queue for the restarted worker. The guard has logged and set
            # `stopped`, so this thread's loop ends.
            _release_after_mismatch(conn, job, check)
            return
        # Type only: messages can contain student code or row data (privacy rule).
        log_event(
            logger,
            "job_error",
            level=logging.ERROR,
            submission_id=job.id if job is not None else None,
            check_id=check.id if check is not None else None,
            draft_id=draft.id if draft is not None else None,
            run_id=ai_run.id if ai_run is not None else None,
            reason=type(e).__name__,
        )
        failed = True
    finally:
        # Held for the whole run, even one whose row a save has deleted meanwhile.
        if holds_check_slot:
            CHECK_SLOT.release()
        if holds_ai_run_slot:
            AI_RUN_SLOT.release()
        if holds_draft_slot:
            DRAFT_SLOTS.give_back()
    if ready is not None and not guard.stopped.is_set() and not STOPPING.is_set():
        # After the results are stored, so starting it is never part of a job's wait.
        # Each idle round also replaces one that waited too long (ready_max_age_s).
        ready.prepare()
    if idle:
        JOB_WAKEUP.wait(seen, settings.worker.poll_interval_s)
    elif failed:
        # A full pause, never cut short by a NOTIFY: a failing database or Docker
        # must not be retried once per new submission.
        time.sleep(settings.worker.poll_interval_s)


def _abandon_checks(conn: psycopg.Connection, max_attempts: int) -> None:
    for abandoned in abandon_exhausted_reference_checks(
        conn, MAX_ATTEMPTS_REASON, max_attempts
    ):
        log_event(
            logger,
            "reference_check_abandoned",
            level=logging.WARNING,
            check_id=abandoned.id,
            assignment_id=abandoned.assignment_id,
            attempts=abandoned.attempts,
            reason="max_attempts",
        )


def _claim_draft_in_a_slot(
    conn: psycopg.Connection, settings: Settings
) -> tuple[ClaimedDraft | None, bool]:
    """A draft and whether this thread now holds a draft slot (only with a draft)."""
    if not DRAFT_SLOTS.try_take(settings.drafts.max_running):
        return None, False
    try:
        draft = claim_draft(conn, settings.drafts.lease_s, settings.drafts.max_attempts)
    except Exception:
        DRAFT_SLOTS.give_back()
        raise
    if draft is None:
        DRAFT_SLOTS.give_back()
        return None, False
    return draft, True


def _abandon_ai_runs(conn: psycopg.Connection, settings: Settings) -> None:
    max_attempts = settings.assignment_ai.max_attempts
    for abandoned in abandon_exhausted_ai_runs(conn, max_attempts):
        log_event(
            logger,
            "ai_run_abandoned",
            level=logging.WARNING,
            run_id=abandoned.id,
            assignment_id=abandoned.assignment_id,
            teacher_id=abandoned.teacher_id,
            action=abandoned.action,
            attempts=abandoned.attempts,
            # What its attempts spent: paid, though nothing came of it.
            **usage_fields(
                settings.llm.cost_currency,
                abandoned.input_tokens,
                abandoned.output_tokens,
                abandoned.cost,
            ),
            reason="max_attempts",
        )


def _abandon_drafts(conn: psycopg.Connection, max_attempts: int) -> None:
    for abandoned in abandon_exhausted_drafts(conn, max_attempts):
        log_event(
            logger,
            "draft_abandoned",
            level=logging.WARNING,
            draft_id=abandoned.id,
            teacher_id=abandoned.teacher_id,
            attempts=abandoned.attempts,
            reason="max_attempts",
        )


def _release_after_mismatch(
    conn: psycopg.Connection,
    job: ClaimedJob | None,
    check: ClaimedReferenceCheck | None,
) -> None:
    """Hand the claimed submission or check back to the queue, uncharged (NFR-13)."""
    if job is not None:
        released = release_job(conn, job.id, job.attempts)
        conn.commit()
        log_event(
            logger,
            "job_released" if released else "job_discarded",
            level=logging.WARNING,
            submission_id=job.id,
            reason="sandbox_image_mismatch" if released else "lease_lost",
        )
    elif check is not None:
        released = release_reference_check(conn, check.id, check.attempts)
        conn.commit()
        log_event(
            logger,
            "reference_check_released" if released else "reference_check_discarded",
            level=logging.WARNING,
            check_id=check.id,
            assignment_id=check.assignment_id,
            # A save deletes the check's row too (see run_reference_check).
            reason="sandbox_image_mismatch" if released else "replaced_or_lease_lost",
        )


def run_job(
    conn: psycopg.Connection,
    settings: Settings,
    job: ClaimedJob,
    ready: ReadyContainers | None = None,
) -> None:
    """Run one claimed job and store its results. Hints come later, on request (D47)."""
    started = time.monotonic()
    row = get_assignment(conn, job.assignment_id)
    if row is None:
        raise RuntimeError("assignment not found")

    prepared = prepare_run(
        settings,
        test_file_text=row.test_file,
        language=job.language,
        code=job.code,
        time_limit_ms=row.time_limit_ms,
        memory_limit_mb=row.memory_limit_mb,
    )
    if isinstance(prepared, RunRefused):
        _fail_for_good(conn, job, prepared.reason, prepared.log_reason)
        return
    test_file, profile, request = prepared.test_file, prepared.profile, prepared.request

    conn.commit()  # end the read-only transaction; the job stays protected by its lease, not by a row lock.
    run_started = time.monotonic()
    results = run_submission(settings.sandbox, profile.image, request, ready=ready)
    run_ms = _elapsed_ms(run_started)
    # Logged with every run_ms: a cold run includes the container's start (NFR-18).
    ready_container = ready is not None and ready.last_take_was_ready

    if harness_blames_the_test_file(test_file, results):
        # Confirmed on the host (exit 3 alone can be faked by the student's code), so
        # this is the teacher's file, and resubmitting cannot help. No test_results row
        # is stored, so each case's facts go to the log (CLAUDE.md, logging).
        for index, result in enumerate(results):
            log_event(
                logger,
                "case_ran",
                submission_id=job.id,
                case_index=index,
                exit_code=result.exit_code,
                duration_ms=result.duration_ms,
            )
        _fail_for_good(
            conn,
            job,
            INVALID_TEST_FILE,
            "invalid_test_file",
            run_ms=run_ms,
            ready_container=ready_container,
            total=len(results),
        )
        return
    judge_results = judge_all(
        test_file,
        results,
        memory_limit_mb=request.memory_limit_mb,
        min_memory_limit_mb=profile.min_memory_limit_mb,
        crash_notes=profile.crash_notes,
    )

    # The limits this run really had (FR-42): the assignment's can change later.
    written = finish_job(
        conn,
        job.id,
        job.attempts,
        judge_results,
        time_limit_ms=request.time_limit_ms,
        memory_limit_mb=request.memory_limit_mb,
    )
    conn.commit()
    if not written:
        # Another worker re-claimed the job after our lease ran out; its result wins.
        log_event(
            logger,
            "job_discarded",
            level=logging.WARNING,
            submission_id=job.id,
            reason="lease_lost",
            attempts=job.attempts,
            run_ms=run_ms,
            ready_container=ready_container,
        )
        return

    # Per-test outcomes and durations are in test_results; the log carries the summary.
    log_event(
        logger,
        "job_finished",
        submission_id=job.id,
        assignment_id=job.assignment_id,
        attempts=job.attempts,
        queue_wait_ms=job.queue_wait_ms,
        run_ms=run_ms,
        ready_container=ready_container,
        total_ms=_elapsed_ms(started),
        passed=sum(1 for r in judge_results if r.outcome == "passed"),
        total=len(judge_results),
        slowest_case_ms=max(r.duration_ms for r in judge_results),
    )


@dataclass(frozen=True)
class PreparedRun:
    """What one sandbox call needs, checked against the configuration."""

    test_file: AnyTestFile
    profile: LanguageProfile
    request: RunRequest


@dataclass(frozen=True)
class RunRefused:
    """Why a job cannot run, now or after any retry: a fixed reason (it can be shown to
    a student) and its log token."""

    reason: str
    log_reason: str


def prepare_run(
    settings: Settings,
    *,
    test_file_text: str,
    language: str,
    code: str,
    time_limit_ms: int,
    memory_limit_mb: int,
) -> PreparedRun | RunRefused:
    """The sandbox request for code in a language against a test file, or why there is
    none. Shared by submissions and reference checks, so both run the same way."""
    try:
        test_file = parse_test_file(test_file_text)
    except ValueError:
        # Retrying cannot fix a broken test file, so fail now instead of burning
        # the retry budget. The reason is fixed text: the exception message would
        # quote the teacher's test data.
        return RunRefused(INVALID_TEST_FILE, "invalid_test_file")

    profile = settings.languages.get(language)
    if profile is None:
        # The profile was removed from the configuration after the job was queued.
        # Retrying cannot bring it back.
        return RunRefused(UNKNOWN_LANGUAGE_REASON, "unknown_language")
    if profile.test_kind != test_file.kind:
        # A web app cannot answer stdin cases, nor a program requests (FR-75). No page
        # offers such a language, but a submission made before a change still can.
        return RunRefused(TEST_KIND_MISMATCH_REASON, "test_kind_mismatch")
    request = RunRequest(
        code=code,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        output_limit_kb=settings.sandbox.output_limit_kb,
        cases=case_inputs(test_file, settings.sandbox.output_limit_kb),
        program=profile.program(),
    )
    return PreparedRun(test_file, profile, request)


def draft_sandbox(
    settings: Settings,
    language: str,
    guard: RunnerGuard,
    ready: ReadyContainers | None,
) -> DraftSandbox:
    """The submission path, lent to a draft's tools and final check (FR-90): the same
    request, sandbox call and judge as a student's code, so generated code can do no
    more than a student's. On a SandboxError the tools ask `guard` whether the image
    is another runner's, as the job loop does for a submission (NFR-13)."""

    def run(
        *, code: str, cases_yaml: str, time_limit_ms: int, memory_limit_mb: int
    ) -> list[JudgeResult]:
        prepared = prepare_run(
            settings,
            test_file_text=cases_yaml,
            language=language,
            code=code,
            time_limit_ms=time_limit_ms,
            memory_limit_mb=memory_limit_mb,
        )
        if isinstance(prepared, RunRefused):
            # Unreachable: the tools parse the file and the job checks the profile
            # before anything runs.
            raise RuntimeError(f"draft run refused: {prepared.log_reason}")  # noqa: TRY004 - a bug, not a type check
        results = run_submission(
            settings.sandbox, prepared.profile.image, prepared.request, ready=ready
        )
        return judge_all(
            prepared.test_file,
            results,
            memory_limit_mb=prepared.request.memory_limit_mb,
            min_memory_limit_mb=prepared.profile.min_memory_limit_mb,
            crash_notes=prepared.profile.crash_notes,
        )

    return DraftSandbox(run=run, image_differs=guard.confirm_mismatch)


def run_reference_check(
    conn: psycopg.Connection,
    settings: Settings,
    check: ClaimedReferenceCheck,
    ready: ReadyContainers | None = None,
) -> None:
    """Run an assignment's reference solution against all its cases and store each
    verdict (FR-82).

    The teacher's code goes through the same sandbox and judge as a submission, with
    the values the check copied when it was queued. No hint, no leak check, and nothing
    in submissions or test_results.
    """
    started = time.monotonic()
    prepared = prepare_run(
        settings,
        test_file_text=check.test_file,
        language=check.language,
        code=check.code,
        time_limit_ms=check.time_limit_ms,
        memory_limit_mb=check.memory_limit_mb,
    )
    if isinstance(prepared, RunRefused):
        _fail_check(conn, check, prepared)
        return

    run_started = time.monotonic()
    results = run_submission(
        settings.sandbox, prepared.profile.image, prepared.request, ready=ready
    )
    run_ms = _elapsed_ms(run_started)
    ready_container = ready is not None and ready.last_take_was_ready
    if harness_blames_the_test_file(prepared.test_file, results):
        # No verdicts are stored, so the run's per-case durations go to the log.
        refused = RunRefused(INVALID_TEST_FILE, "invalid_test_file")
        durations = [result.duration_ms for result in results]
        _fail_check(
            conn,
            check,
            refused,
            run_ms=run_ms,
            ready_container=ready_container,
            case_durations_ms=durations,
        )
        return
    judged = judge_all(
        prepared.test_file,
        results,
        memory_limit_mb=prepared.request.memory_limit_mb,
        min_memory_limit_mb=prepared.profile.min_memory_limit_mb,
        crash_notes=prepared.profile.crash_notes,
    )

    written = finish_reference_check(
        conn,
        check.id,
        check.attempts,
        judged,
        output_max_chars=check_output_max_chars(settings, prepared.test_file),
        stderr_max_chars=settings.submissions.result_output_max_chars,
    )
    conn.commit()
    # The assignment was saved again (a new check is queued) or the lease ran out and
    # another thread re-claimed it. Either way this result is not the latest.
    discarded = {} if written else {"reason": "replaced_or_lease_lost"}
    # One line with every case, by position: no names, no code, no outputs (D39, D42).
    # A discarded run is logged in full too: it ran, and the log is its only record.
    log_event(
        logger,
        "reference_check_finished" if written else "reference_check_discarded",
        level=logging.INFO if written else logging.WARNING,
        check_id=check.id,
        assignment_id=check.assignment_id,
        language=check.language,
        attempts=check.attempts,
        queue_wait_ms=check.queue_wait_ms,
        run_ms=run_ms,
        ready_container=ready_container,
        total_ms=_elapsed_ms(started),
        passed=sum(1 for r in judged if r.outcome == "passed"),
        total=len(judged),
        case_outcomes=[r.outcome for r in judged],
        case_durations_ms=[r.duration_ms for r in judged],
        **discarded,
    )


def check_output_max_chars(settings: Settings, test_file: AnyTestFile) -> int:
    """How much of each case's output a check stores. A web case's answer line is read
    as JSON by the page, so it gets its own, larger cap; past it, it is cut like
    printed text and can no longer be read."""
    if isinstance(test_file, HttpTestFile):
        return settings.reference_checks.http_answer_max_chars
    return settings.submissions.result_output_max_chars


def _fail_check(
    conn: psycopg.Connection,
    check: ClaimedReferenceCheck,
    refused: RunRefused,
    **summary: int | list[int],
) -> None:
    written = fail_reference_check(conn, check.id, check.attempts, refused.reason)
    conn.commit()
    log_event(
        logger,
        "reference_check_failed" if written else "reference_check_discarded",
        level=logging.WARNING,
        check_id=check.id,
        assignment_id=check.assignment_id,
        reason=refused.log_reason if written else "replaced_or_lease_lost",
        language=check.language,
        attempts=check.attempts,
        queue_wait_ms=check.queue_wait_ms,
        **summary,
    )


def _fail_for_good(
    conn: psycopg.Connection,
    job: ClaimedJob,
    reason: str,
    log_reason: str,
    **summary: int,
) -> None:
    """Fail a job that no retry can fix, with a fixed reason, and log it with
    `summary` (counts and timings of a run that did happen)."""
    written = fail_job(conn, job.id, job.attempts, reason)
    conn.commit()
    log_event(
        logger,
        "job_failed" if written else "job_discarded",
        level=logging.WARNING,
        submission_id=job.id,
        reason=log_reason if written else "lease_lost",
        language=job.language,
        **summary,
    )


def case_inputs(test_file: AnyTestFile, output_limit_kb: int) -> list[CaseInput]:
    """What each case sends into the sandbox: inputs and requests, never expectations.

    A web case's input is the harness's request (testcases.harness_request), with the
    output budget the runner will hold its answer to.
    """
    if isinstance(test_file, HttpTestFile):
        return [
            CaseInput(
                name=case.name,
                input=harness_request(
                    test_file.database, case, output_limit_kb=output_limit_kb
                ),
            )
            for case in test_file.cases
        ]
    return [CaseInput(name=case.name, input=case.input) for case in test_file.cases]


def harness_blames_the_test_file(
    test_file: AnyTestFile, results: Sequence[RunResult]
) -> bool:
    """Did the harness say the test file's SQL failed (exit 3), and is that true?

    The student's code runs in the harness's process and can exit with 3 itself, so
    the SQL is run again on the host, as at upload. Upload checked it already: only a
    difference between the host's and the image's SQLite can make this true.
    """
    if not isinstance(test_file, HttpTestFile):
        return False
    claimed = any(
        result.killed_by is None
        and not result.build_failed
        and result.exit_code == EXIT_DATABASE_SQL_FAILED
        for result in results
    )
    if not claimed:
        return False
    try:
        check_database_sql(test_file, timeout_s=SQL_RECHECK_TIMEOUT_S)
    except SqlCheckUnconfirmedError:
        # Out of time or no temporary database on the host: no proof against the
        # file, so the exit stays the student's.
        return False
    except ValueError:
        return True
    return False


def judge_all(
    test_file: AnyTestFile,
    results: Sequence[RunResult],
    *,
    memory_limit_mb: int,
    min_memory_limit_mb: int,
    crash_notes: CrashNotes,
) -> list[JudgeResult]:
    """Every case's verdict, in the test file's order."""
    if isinstance(test_file, HttpTestFile):
        return [
            judge_http(
                case,
                result,
                memory_limit_mb=memory_limit_mb,
                min_memory_limit_mb=min_memory_limit_mb,
                crash_notes=crash_notes,
            )
            for result, case in zip(results, test_file.cases, strict=True)
        ]
    return [
        judge(
            case.name,
            result,
            case.expected_output,
            case.hidden,
            memory_limit_mb=memory_limit_mb,
            min_memory_limit_mb=min_memory_limit_mb,
            crash_notes=crash_notes,
        )
        for result, case in zip(results, test_file.cases, strict=True)
    ]


def request_hint_safely(
    conn: psycopg.Connection,
    settings: Settings,
    provider: LLMProvider,
    request: ClaimedHintRequest,
) -> None:
    """request_hint, but a failure is logged and swallowed: the results are stored."""
    try:
        request_hint(conn, settings, provider, request)
    except Exception as e:  # noqa: BLE001 - the hint is optional, the job is already done
        conn.rollback()
        # Type only: messages can contain student code (privacy rule).
        log_event(
            logger,
            "hint_error",
            level=logging.ERROR,
            submission_id=request.submission_id,
            reason=type(e).__name__,
        )


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def log_hint_skipped(request: ClaimedHintRequest, reason: str) -> None:
    """Record why a submission has no hint row. Nothing else records it (D42)."""
    log_event(
        logger,
        "hint_skipped",
        submission_id=request.submission_id,
        assignment_id=request.assignment_id,
        reason=reason,
    )


def target_differs_from_choice(
    outcome: HintOutcome, shown_tests: Sequence[FailingTest], choice: HintChoice
) -> bool | None:
    """Whether the model's test is not the one the student chose (FR-87). None without
    a hint, or when the prompt named no choice (prompt_builder.hint_on_choice).
    `outcome.target_test` is still the name the model saw, an alias for a hidden test
    (D39)."""
    if not isinstance(outcome, HintSuccess):
        return None
    on_choice = hint_on_choice(outcome.target_test, shown_tests, choice)
    return None if on_choice is None else not on_choice


def log_hint_stored(
    submission_id: int,
    language: str,
    outcome: HintOutcome,
    temperature: float | None,
    choice: HintChoice,
    differs_from_choice: bool | None,
) -> None:
    """The hint's metrics. Never its text or the test it is about: a hidden test's name
    can describe its input (D39). The language says which prompt family the version
    belongs to; the row has it through its submission (FR-56). The choice is its kind
    only, for the same reason (FR-87)."""
    if isinstance(outcome, HintSuccess):
        shown = outcome.leak_check_passed
        status = "shown" if shown else "rejected"
        reason = None if shown else str(outcome.leak_check_reason)
    else:
        status = "failed"
        reason = outcome.error_reason.value
    cost: Decimal = outcome.cost
    log_event(
        logger,
        "hint_stored",
        submission_id=submission_id,
        status=status,
        reason=reason,
        attempts=outcome.attempts,
        latency_ms=outcome.latency_ms,
        input_tokens=outcome.input_tokens,
        output_tokens=outcome.output_tokens,
        cost=f"{cost:f}",
        currency=outcome.currency,
        model=outcome.model,
        prompt_version=outcome.prompt_version,
        # The prompt version stays the same when only this changes.
        temperature=temperature,
        language=language,
        used_reference_solution=outcome.used_reference_solution,
        choice=choice.kind,
        # A hint about another test than the chosen one is stored and shown as any
        # other (the leak check decides); this line is how such hints are counted.
        target_differs_from_choice=differs_from_choice,
    )


def request_hint(
    conn: psycopg.Connection,
    settings: Settings,
    provider: LLMProvider,
    request: ClaimedHintRequest,
) -> None:
    """Generate and store the hint the student asked for, if it is allowed."""
    hints_config = settings.hints
    profile = settings.languages.get(request.language)
    if profile is None or not profile.hint_prompt:
        # The page offers no hint in such a language; a request made anyway (or before
        # the profile changed) must never reach another language's prompt. The prompt
        # is chosen by the profile, never by the language's name (FR-56).
        log_hint_skipped(request, "no_prompt_for_language")
        return
    if all(result.outcome == "passed" for result in request.judge_results):
        log_hint_skipped(request, "all_passed")  # FR-13: all tests passed, no hint
        return

    # With job threads (D45) several hints can pass this check at once, so the cap can
    # be overshot by up to worker.concurrency hints, a fraction of a cent. Accepted.
    spent = get_current_monthly_spending(conn, settings.llm.budget_timezone)
    conn.commit()  # end the read transaction before the slow LLM call
    if spent >= settings.llm.monthly_cost_cap:  # NFR-7: the cap disables hints only
        log_hint_skipped(request, "cost_cap")
        return

    context = get_hint_context(conn, request.assignment_id)
    conn.commit()
    if context is None:
        raise RuntimeError("assignment not found")
    if file_kind(context.test_file) != profile.test_kind:
        # A prompt is written for one kind of test: a stdin prompt must never be
        # built from web cases (the worker fails such a run anyway).
        log_hint_skipped(request, "test_kind_mismatch")
        return
    # FR-85, D64: the class's language picks the profile's English prompt when it has
    # one. The class of the assignment, read now: a class switched to English since
    # the submission gets English hints from then on.
    prompt_version = profile.hint_prompt_for(context.ui_language)
    templates = load_templates(prompt_version)
    # The test file gives the visible failing tests their input and expected output
    # (FR-58).
    failing_tests = failing_tests_from_results(
        request.judge_results,
        hints_config.max_output_chars,
        cases_by_name(context.test_file),
    )

    # FR-54: a reference in another language is no reference for this submission,
    # neither for the prompt nor for the leak check.
    reference = (
        context.reference_solution
        if request.language == context.reference_language
        else None
    )
    # FR-50: the one place the arm is decided. Built into the prompt and recorded with
    # the hint from this same value. Without a reference, always "without".
    in_arm = in_reference_arm(
        request.submission_id, hints_config.reference_solution_share
    )
    prompt_reference = reference if in_arm else None
    # FR-87: the test the student chose, as this prompt version can follow it.
    choice = prompt_choice(templates, request.choice)
    try:
        prompt = build_prompt(
            templates,
            assignment=context.description,
            code=request.code,
            failing_tests=failing_tests,
            reference_solution=prompt_reference,
            max_code_chars=hints_config.max_prompt_code_chars,
            max_failing_tests=hints_config.max_failing_tests,
            # The limits the run was judged against; the assignment's may have
            # changed since. Older submissions did not store them.
            time_limit_ms=request.time_limit_ms or context.time_limit_ms,
            memory_limit_mb=request.memory_limit_mb or context.memory_limit_mb,
            max_web_details_chars=hints_config.max_web_details_chars,
            database=database_sql(context.test_file),
            choice=choice,
        )
    except PromptTooLargeError:
        log_hint_skipped(request, "prompt_too_large")
        return

    # The tests build_prompt showed, so the model can only name a test it was shown.
    shown_tests = shown_failing_tests(
        failing_tests, hints_config.max_failing_tests, choice
    )
    shown_names = [t.name for t in shown_tests]
    outcome = generate_hint(
        provider,
        prompt,
        allowed_test_names=shown_names,
        # FR-21: the leak check sees the reference in both arms.
        reference_solution=reference,
        prompt_reference=prompt_reference,
        student_code=request.code,
        hints_config=hints_config,
        llm_config=settings.llm,
        prompt_version=prompt_version,
        leak_rules=profile.hint_leak_rules,
    )
    differs_from_choice = target_differs_from_choice(outcome, shown_tests, choice)
    if isinstance(outcome, HintSuccess):
        # The model answered with an alias for a hidden case (D39). The row stores the
        # real name, so the teacher view and the evaluation can join it to test_results.
        stored_names = {t.name: t.stored_name for t in shown_tests}
        outcome = replace(outcome, target_test=stored_names[outcome.target_test])
    inserted = insert_hint(conn, request.submission_id, outcome)
    conn.commit()
    if inserted:
        log_hint_stored(
            request.submission_id,
            request.language,
            outcome,
            settings.llm.temperature,
            request.choice,
            differs_from_choice,
        )
    else:
        log_hint_skipped(request, "already_stored")


def judge(
    name: str,
    run: RunResult,
    expected_output: str,
    hidden: bool = False,
    *,
    memory_limit_mb: int,
    min_memory_limit_mb: int = 0,
    crash_notes: CrashNotes = "",
) -> JudgeResult:
    """The outcome of one stdin case. A memory limit below the language's
    `min_memory_limit_mb` cannot be judged from the reading (D49), so then memory gives
    no verdict (no correct_mle, no mle from the peak); the container's kill still does.
    """

    def verdict() -> Verdict:
        return "right" if outputs_match(run.output, expected_output) else "wrong"

    return _judged(
        name, run, hidden, verdict, memory_limit_mb, min_memory_limit_mb, crash_notes
    )


def judge_http(
    case: HttpCase,
    run: RunResult,
    *,
    memory_limit_mb: int,
    min_memory_limit_mb: int = 0,
    crash_notes: CrashNotes = "",
) -> JudgeResult:
    """The outcome of one web case, from the harness's answer line (FR-74).

    Limits and crashes as for a stdin case. An exit 0 without a readable answer (the
    student's code ended the process itself) is an error, not a wrong answer. The
    stored output is the answer line as it came, so the pages can show the responses.
    """
    return _judged(
        case.name,
        run,
        case.hidden,
        lambda: http_verdict(case, run.output),
        memory_limit_mb,
        min_memory_limit_mb,
        crash_notes,
    )


def _judged(
    name: str,
    run: RunResult,
    hidden: bool,
    verdict: Callable[[], Verdict],
    memory_limit_mb: int,
    min_memory_limit_mb: int,
    crash_notes: CrashNotes,
) -> JudgeResult:
    # Order matters: a killed run has a non-zero exit code, and a crash after the
    # right output must not count as a pass.
    outcome: Outcome
    over_memory = memory_limit_mb >= min_memory_limit_mb and _over_memory_limit(
        run.peak_memory_kb, memory_limit_mb
    )
    if run.build_failed:
        # The program never ran, so its empty output must not be compared, and a build
        # stopped for time or memory is not the student's limit (FR-55).
        outcome = "compile_error"
    elif run.killed_by is not None and over_memory:
        # Nothing stops a program at the memory limit any more (D49), so a memory hog
        # runs on until a time or output kill. Memory is the real problem, and the
        # hint must be about memory, not speed.
        outcome = "mle"
    elif run.killed_by is not None:
        outcome = KILL_OUTCOMES[run.killed_by]
    elif run.exit_code != 0:
        outcome = "error"
    else:
        found = verdict()
        if found == "no_answer":
            outcome = "error"
        elif found == "wrong":
            # Wrong is wrong, over the memory limit or not: the logic comes first
            # (FR-43).
            outcome = "failed"
        elif over_memory:
            outcome = "correct_mle"
        else:
            outcome = "passed"

    return JudgeResult(
        name=name,
        outcome=outcome,
        output=run.output,
        duration_ms=run.duration_ms,
        hidden=hidden,
        stderr_tail=_explained_stderr(run, outcome, crash_notes),
        peak_memory_kb=run.peak_memory_kb,
    )


def _explained_stderr(run: RunResult, outcome: Outcome, crash_notes: CrashNotes) -> str:
    """The stderr tail, plus one line for an ending no tool explains (FR-55).

    A signal (a segmentation fault prints nothing), an exit code with nothing on
    stderr, a build stopped for a limit. A Python traceback already says what
    happened and gets nothing more. Stored with the results, so the page, the teacher
    and the hint all read the same text.
    """
    note: str | None = None
    if outcome == "compile_error" and run.killed_by is not None:
        note = build_stopped_message(run.killed_by)
    elif outcome == "error" and run.exit_code == 0:
        # Ended normally but left nothing to compare: a web app's code ended the
        # harness before it answered (os._exit), or printed a fake answer.
        note = NO_ANSWER_MESSAGE
    elif (
        outcome == "error"
        and run.exit_code is not None
        and (run.exit_code < 0 or not run.stderr_tail.strip())
    ):
        note = exit_message(run.exit_code, run.stderr_tail, crash_notes)
    if note is None:
        return run.stderr_tail
    if run.stderr_tail and not run.stderr_tail.endswith("\n"):
        return f"{run.stderr_tail}\n{note}\n"
    return f"{run.stderr_tail}{note}\n"


def _over_memory_limit(peak_memory_kb: int | None, memory_limit_mb: int) -> bool:
    # Not measured counts as within the limit: the student is not blamed for a gap in
    # the measurement, and the container limit still bounds the program.
    if peak_memory_kb is None:
        return False
    return peak_memory_kb > memory_limit_mb * KB_PER_MB


if __name__ == "__main__":
    main()
