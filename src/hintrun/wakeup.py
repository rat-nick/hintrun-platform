"""Waking the worker when a job is committed (NFR-17).

The code that queues a job sends a Postgres NOTIFY in the same transaction, so it is
delivered only when the job is committed. The worker has one listening connection; it
wakes one waiting thread of the matching kind, which then claims as it always does
(`SKIP LOCKED`, students before reference checks). Polling every
`worker.poll_interval_s` stays the fallback for every notification that never arrives:
a dropped listening connection, a job left by a crash, a lease running out.

A notification carries only the kind of job, never an id or anything about a student.
"""

import logging
import threading
from collections.abc import Callable, Mapping
from typing import Literal

import psycopg
from psycopg import sql

from hintrun.structured_logging import log_event

logger = logging.getLogger(__name__)

CHANNEL = "hintrun_jobs"
LISTEN = sql.SQL("LISTEN {}").format(sql.Identifier(CHANNEL))
# Names the listener's backend in pg_stat_activity.
APPLICATION_NAME = "hintrun-worker-listener"

JobKind = Literal["submission", "hint", "reference_check", "draft", "ai_run"]


def notify_worker(conn: psycopg.Connection, kind: JobKind) -> None:
    """Tell the worker a job of `kind` is waiting, once the caller's transaction commits.

    Postgres holds the notification until commit and drops it on rollback, so a waking
    thread always finds the row. It also merges identical notifications of one
    transaction: a transaction that queues several jobs of one kind wakes one thread,
    and the rest are claimed on the next poll (no caller queues several today).
    """
    conn.execute("SELECT pg_notify(%s, %s)", (CHANNEL, kind))


class Wakeup:
    """Lets idle threads of one kind sleep until a job may be there, or until timeout.

    A thread reads `generation` before it claims and passes it to `wait` after an
    empty claim. A job committed between the two has moved the generation on, so the
    thread does not sleep through it. Each notification wakes one thread, not all:
    the others would only find nothing to claim.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._generation = 0
        self._waiting = 0

    @property
    def generation(self) -> int:
        with self._condition:
            return self._generation

    @property
    def waiting(self) -> int:
        """How many threads are inside `wait` now."""
        with self._condition:
            return self._waiting

    def wake(self) -> None:
        with self._condition:
            self._generation += 1
            self._condition.notify()

    def wait(self, seen: int, timeout_s: float) -> bool:
        """Sleep until a wake after `seen`, at most `timeout_s`. True when woken."""
        with self._condition:
            self._waiting += 1
            try:
                return self._condition.wait_for(
                    lambda: self._generation != seen, timeout=timeout_s
                )
            finally:
                self._waiting -= 1


def listen_for_jobs(
    connect: Callable[[], psycopg.Connection],
    wakeups: Mapping[str, Wakeup],
    retry_s: float,
    stop: threading.Event,
) -> None:
    """Wake the waiting threads on each notification until `stop` is set.

    Never raises: a lost connection is logged once, retried every `retry_s`, and
    logged again once it is back. Meanwhile the threads poll as before.
    """
    lost = False
    while not stop.is_set():
        try:
            with connect() as conn:
                conn.autocommit = True
                # LISTEN before the name: whoever sees the name may rely on it hearing.
                conn.execute(LISTEN)
                conn.execute(
                    "SELECT set_config('application_name', %s, false)",
                    (APPLICATION_NAME,),
                )
                if lost:
                    log_event(logger, "worker_listen_restored")
                    lost = False
                _dispatch_until_stopped(conn, wakeups, retry_s, stop)
        except Exception as e:  # noqa: BLE001 - the listener must outlive any failure
            if not lost:
                # Type only, as everywhere in the worker.
                log_event(
                    logger,
                    "worker_listen_lost",
                    level=logging.WARNING,
                    reason=type(e).__name__,
                )
                lost = True
            stop.wait(retry_s)


def _dispatch_until_stopped(
    conn: psycopg.Connection,
    wakeups: Mapping[str, Wakeup],
    window_s: float,
    stop: threading.Event,
) -> None:
    # The window bounds how late `stop` is noticed. A closed connection raises inside
    # it; one whose server vanished without a word (killed, network gone) raises only
    # when something is sent, hence the query after every window.
    while not stop.is_set():
        for notification in conn.notifies(timeout=window_s):
            wakeup = wakeups.get(notification.payload)
            if wakeup is not None:
                wakeup.wake()
        conn.execute("SELECT 1")
