"""The worker starts a job the moment it is committed (NFR-17, ticket 085).

Real threads and the test database: the code that queues a job sends a NOTIFY in its
transaction, the listener wakes one idle thread, and polling stays the fallback.
"""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, cast

import psycopg
import pytest
from db_helpers import insert_class, insert_student
from sandbox_helpers import REPO_CONFIG
from test_worker import TEST_FILE

from hintrun import worker
from hintrun.config import Settings, load_settings
from hintrun.db import connect
from hintrun.db_assignments import insert_assignment
from hintrun.db_classes import enroll_student
from hintrun.db_hints import request_hint_for_submission
from hintrun.db_queue import claim_job
from hintrun.db_submissions import create_submission
from hintrun.llm import LLMProvider
from hintrun.wakeup import (
    APPLICATION_NAME,
    CHANNEL,
    LISTEN,
    Wakeup,
    listen_for_jobs,
)
from hintrun.worker import HINT_WAKEUP, JOB_WAKEUP, RunnerGuard, hint_loop, job_loop

# What "the moment it is committed" means in the ticket.
WAKE_LIMIT_S = 0.1
# Long enough that only a NOTIFY can explain a claim within WAKE_LIMIT_S.
SLOW_POLL_S = 10.0
# How often the listener in these tests notices `stop` and retries a lost connection.
LISTENER_RETRY_S = 0.1
DAILY_LIMIT = 20
TIMEZONE = "Europe/Belgrade"


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    """Commits, like the web app does; the rows go at the end."""
    connection = psycopg.connect(db_url)
    try:
        yield connection
    finally:
        connection.rollback()
        connection.execute("TRUNCATE teachers, students CASCADE")
        connection.commit()
        connection.close()


@pytest.fixture
def listening(db_url: str) -> Iterator[psycopg.Connection]:
    """A connection that hears what the worker would hear."""
    connection = psycopg.connect(db_url, autocommit=True)
    connection.execute(LISTEN)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def worker_db(db_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """The worker's own connections (db.connect) go to the test database."""
    monkeypatch.setenv("DATABASE_URL", db_url)
    return db_url


def settings_polling_every(seconds: float) -> Settings:
    settings = load_settings(REPO_CONFIG)
    return settings.model_copy(
        update={
            "worker": settings.worker.model_copy(update={"poll_interval_s": seconds})
        }
    )


def heard(listening: psycopg.Connection) -> list[tuple[str, str]]:
    return [(n.channel, n.payload) for n in listening.notifies(timeout=0.2)]


def wait_until(condition: Callable[[], bool], timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "condition never became true"
        time.sleep(0.02)


def open_assignment_with_student(conn: psycopg.Connection) -> tuple[int, int]:
    """(assignment_id, student_id) of an open assignment the student may submit to."""
    class_id = insert_class(conn)
    record = insert_assignment(
        conn, class_id, "Zbir", "Saberi dva broja.", None, TEST_FILE, 1000, 64
    )
    conn.execute("UPDATE assignments SET open = TRUE WHERE id = %s", (record.id,))
    student_id = insert_student(conn)
    enroll_student(conn, student_id, class_id)
    conn.commit()
    return record.id, student_id


def checked_submission_with_a_failure(conn: psycopg.Connection) -> tuple[int, int]:
    """(submission_id, student_id) of a checked submission that may ask for a hint."""
    assignment_id, student_id = open_assignment_with_student(conn)
    row = conn.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status, finished_at) "
        "VALUES (%s, %s, 'print(1)', 'done', NOW()) RETURNING id",
        (assignment_id, student_id),
    ).fetchone()
    assert row is not None
    conn.execute(
        "INSERT INTO test_results (submission_id, test_name, outcome, duration_ms) "
        "VALUES (%s, 'small', 'failed', 1)",
        (row[0],),
    )
    conn.commit()
    return int(row[0]), student_id


def listener_pid(conn: psycopg.Connection) -> int | None:
    row = conn.execute(
        "SELECT pid FROM pg_stat_activity "
        "WHERE datname = current_database() AND application_name = %s",
        (APPLICATION_NAME,),
    ).fetchone()
    conn.commit()
    return None if row is None else int(row[0])


@contextmanager
def running_listener(conn: psycopg.Connection) -> Iterator[threading.Thread]:
    """The worker's listener, on the test database, until the block ends."""
    stop = threading.Event()
    thread = threading.Thread(
        target=listen_for_jobs,
        args=(connect, worker.WAKEUPS, LISTENER_RETRY_S, stop),
        daemon=True,
    )
    thread.start()
    try:
        wait_until(lambda: listener_pid(conn) is not None)
        yield thread
    finally:
        stop.set()
        thread.join(timeout=2)


class EndOfTest(BaseException):
    """Not an Exception, so it passes claim_and_run_one's handler and ends the loop."""


class Claims:
    """Stands in for the run after a claim: notes when and what, then ends the thread."""

    def __init__(self) -> None:
        self.at: list[float] = []
        self.ids: list[int] = []

    def job(
        self, conn: psycopg.Connection, settings: Settings, job: Any, ready: Any
    ) -> None:
        self.at.append(time.monotonic())
        self.ids.append(job.id)
        raise EndOfTest

    def hint(self, conn: Any, settings: Any, provider: Any, request: Any) -> None:
        self.at.append(time.monotonic())
        self.ids.append(request.submission_id)
        raise EndOfTest


def start(
    loop: Callable[[], None], wakeup: Wakeup, count: int = 1
) -> list[threading.Thread]:
    def target() -> None:
        try:
            loop()
        except EndOfTest:
            pass

    threads = [threading.Thread(target=target, daemon=True) for _ in range(count)]
    for thread in threads:
        thread.start()
    # Each has made its empty claim and is waiting.
    wait_until(lambda: wakeup.waiting == count)
    return threads


# --- The notification ------------------------------------------------------------------


def test_a_submission_notifies_on_commit_with_only_its_kind(
    conn: psycopg.Connection, listening: psycopg.Connection
) -> None:
    assignment_id, student_id = open_assignment_with_student(conn)
    heard(listening)  # whatever the setup sent

    submission_id = create_submission(conn, assignment_id, student_id, "print(3)")
    assert submission_id is not None
    assert heard(listening) == []  # not before the commit
    conn.commit()

    assert heard(listening) == [(CHANNEL, "submission")]


def test_a_rolled_back_submission_wakes_nobody(
    conn: psycopg.Connection, listening: psycopg.Connection
) -> None:
    assignment_id, student_id = open_assignment_with_student(conn)
    heard(listening)

    create_submission(conn, assignment_id, student_id, "print(3)")
    conn.rollback()

    assert heard(listening) == []


def test_a_hint_request_notifies_on_commit_and_a_refused_one_does_not(
    conn: psycopg.Connection, listening: psycopg.Connection
) -> None:
    submission_id, student_id = checked_submission_with_a_failure(conn)
    heard(listening)

    result = request_hint_for_submission(
        conn, student_id, submission_id, DAILY_LIMIT, TIMEZONE
    )
    assert result == "requested"
    conn.commit()
    assert heard(listening) == [(CHANNEL, "hint")]

    again = request_hint_for_submission(
        conn, student_id, submission_id, DAILY_LIMIT, TIMEZONE
    )
    assert again == "not_allowed"
    conn.commit()
    assert heard(listening) == []


def test_saving_with_a_reference_solution_notifies_and_without_one_does_not(
    conn: psycopg.Connection, listening: psycopg.Connection
) -> None:
    class_id = insert_class(conn)
    conn.commit()
    heard(listening)

    insert_assignment(conn, class_id, "Zbir", "Opis.", "print(3)", TEST_FILE, 1000, 64)
    conn.commit()
    assert heard(listening) == [(CHANNEL, "reference_check")]

    insert_assignment(conn, class_id, "Zbir", "Opis.", None, TEST_FILE, 1000, 64)
    conn.commit()
    assert heard(listening) == []


# --- Waking --------------------------------------------------------------------------


def test_a_wake_between_reading_the_generation_and_waiting_is_not_lost() -> None:
    wakeup = Wakeup()
    seen = wakeup.generation
    wakeup.wake()  # the job was committed after the empty claim, before the wait

    assert wakeup.wait(seen, timeout_s=0) is True
    assert wakeup.wait(wakeup.generation, timeout_s=0.01) is False


def test_a_waiting_job_thread_claims_a_committed_submission_within_100_ms(
    conn: psycopg.Connection, worker_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_polling_every(SLOW_POLL_S)
    claims = Claims()
    monkeypatch.setattr(worker, "run_job", claims.job)
    assignment_id, student_id = open_assignment_with_student(conn)

    with running_listener(conn):
        (thread,) = start(lambda: job_loop(settings, RunnerGuard([], "")), JOB_WAKEUP)
        queued = create_submission(conn, assignment_id, student_id, "print(3)")
        committed_at = time.monotonic()
        conn.commit()
        thread.join(timeout=2)

    assert queued is not None
    assert claims.ids == [queued.id]
    assert claims.at[0] - committed_at < WAKE_LIMIT_S


def test_a_waiting_hint_thread_claims_a_committed_request_within_100_ms(
    conn: psycopg.Connection, worker_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_polling_every(SLOW_POLL_S)
    claims = Claims()
    monkeypatch.setattr(worker, "request_hint_safely", claims.hint)
    submission_id, student_id = checked_submission_with_a_failure(conn)
    provider = cast(LLMProvider, object())

    with running_listener(conn):
        (thread,) = start(lambda: hint_loop(settings, provider), HINT_WAKEUP)
        request_hint_for_submission(
            conn, student_id, submission_id, DAILY_LIMIT, TIMEZONE
        )
        committed_at = time.monotonic()
        conn.commit()
        thread.join(timeout=2)

    assert claims.ids == [submission_id]
    assert claims.at[0] - committed_at < WAKE_LIMIT_S


def test_one_notify_wakes_one_of_several_threads_and_the_job_is_claimed_once(
    conn: psycopg.Connection, worker_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_polling_every(SLOW_POLL_S)
    claims = Claims()
    monkeypatch.setattr(worker, "run_job", claims.job)
    claim_attempts: list[int] = []
    real_claim = claim_job

    def counted_claim(*args: Any) -> Any:
        claim_attempts.append(1)
        return real_claim(*args)

    monkeypatch.setattr(worker, "claim_job", counted_claim)
    assignment_id, student_id = open_assignment_with_student(conn)
    guard = RunnerGuard([], "")

    with running_listener(conn):
        threads = start(lambda: job_loop(settings, guard), JOB_WAKEUP, count=4)
        claim_attempts.clear()
        queued = create_submission(conn, assignment_id, student_id, "print(3)")
        conn.commit()
        wait_until(lambda: len(claims.ids) == 1)
        time.sleep(0.3)  # time for any other woken thread to claim too

        # Only the woken thread looked: no herd of empty claims.
        assert queued is not None
        assert claim_attempts == [1]
        assert claims.ids == [queued.id]
        row = conn.execute(
            "SELECT status, attempts FROM submissions WHERE id = %s", (queued.id,)
        ).fetchone()
        assert row == ("running", 1)

        guard.stopped.set()
        for _ in threads:
            JOB_WAKEUP.wake()
        for thread in threads:
            thread.join(timeout=2)
    assert not any(thread.is_alive() for thread in threads)


# --- Polling stays the fallback --------------------------------------------------------


def test_a_job_without_a_notification_is_claimed_by_polling(
    conn: psycopg.Connection, worker_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row left by a crash, or a lost NOTIFY: nothing wakes the thread."""
    poll_s = 0.3
    settings = settings_polling_every(poll_s)
    claims = Claims()
    monkeypatch.setattr(worker, "run_job", claims.job)
    assignment_id, student_id = open_assignment_with_student(conn)

    with running_listener(conn):
        (thread,) = start(lambda: job_loop(settings, RunnerGuard([], "")), JOB_WAKEUP)
        row = conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code) "
            "VALUES (%s, %s, 'print(3)') RETURNING id",
            (assignment_id, student_id),
        ).fetchone()
        assert row is not None
        committed_at = time.monotonic()
        conn.commit()
        thread.join(timeout=2)

    assert claims.ids == [row[0]]
    # One poll interval, plus the time of one claim.
    assert claims.at[0] - committed_at < poll_s + WAKE_LIMIT_S


def test_a_dropped_listening_connection_is_logged_and_reconnected(
    conn: psycopg.Connection, worker_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    with running_listener(conn) as thread:
        first = listener_pid(conn)
        conn.execute("SELECT pg_terminate_backend(%s)", (first,))
        conn.commit()
        wait_until(lambda: listener_pid(conn) not in (None, first))

        # Listening again: a committed job wakes a thread.
        seen = JOB_WAKEUP.generation
        conn.execute("SELECT pg_notify(%s, 'submission')", (CHANNEL,))
        conn.commit()
        assert JOB_WAKEUP.wait(seen, timeout_s=2)
        assert thread.is_alive()

    events = [getattr(r, "event", None) for r in caplog.records]
    assert events.count("worker_listen_lost") == 1
    assert events.count("worker_listen_restored") == 1
    lost = next(
        r for r in caplog.records if getattr(r, "event", None) == "worker_listen_lost"
    )
    assert lost.fields == {"reason": "OperationalError"}  # type: ignore[attr-defined]


def test_a_listener_that_cannot_connect_keeps_retrying_and_logs_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    attempts: list[int] = []
    stop = threading.Event()

    def unreachable() -> psycopg.Connection:
        attempts.append(1)
        if len(attempts) >= 3:
            stop.set()
        raise psycopg.OperationalError("connection refused")

    listen_for_jobs(unreachable, worker.WAKEUPS, 0.01, stop)

    assert len(attempts) == 3
    events = [getattr(r, "event", None) for r in caplog.records]
    assert events.count("worker_listen_lost") == 1
