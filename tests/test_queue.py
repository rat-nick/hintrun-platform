from collections.abc import Iterator

import psycopg
import pytest
from db_helpers import insert_submission

from hintrun.db_queue import ClaimedJob, abandon_exhausted_jobs, claim_job

# Long enough that a slow test run cannot expire a lease by accident.
LEASE_S = 60
MAX_ATTEMPTS = 3


def _state(conn: psycopg.Connection, submission_id: int) -> tuple[str, int, bool, bool]:
    row = conn.execute(
        """SELECT status, attempts, locked_until > NOW(), started_at IS NOT NULL
        FROM submissions
        WHERE id = %s
        """,
        (submission_id,),
    ).fetchone()
    assert row is not None
    return row


@pytest.fixture
def submission_id(db_url: str) -> Iterator[int]:
    conn = psycopg.connect(db_url)
    try:
        submission_id, _ = insert_submission(conn)
        conn.commit()
        yield submission_id
    finally:
        # insert_submission also creates a teacher, class, student and assignment, and
        # these rows are committed, so they would break every test that runs after
        # this one. TRUNCATE ... CASCADE follows the foreign keys down to all the
        # dependent tables, whatever order they were created in.
        conn.rollback()  # leave any aborted transaction first
        conn.execute("TRUNCATE teachers, students CASCADE")
        conn.commit()
        conn.close()


def test_uncommitted_claim_is_skipped_by_row_lock(
    submission_id: int, db_url: str
) -> None:
    conn_a = psycopg.connect(db_url)
    conn_b = psycopg.connect(db_url)
    try:
        conn_b.execute("SET lock_timeout = '500ms'")

        # A claims and keeps its transaction open, so the row is locked.
        row_a = claim_job(conn_a, LEASE_S, MAX_ATTEMPTS)
        assert row_a is not None and row_a.id == submission_id

        # SKIP LOCKED: B gets nothing instead of waiting on A's row lock.
        row_b = claim_job(conn_b, LEASE_S, MAX_ATTEMPTS)
        assert row_b is None
        conn_b.rollback()  # end B's transaction before it tries again

        # Rolling back undoes A's claim and frees the row, so B can take it.
        conn_a.rollback()
        row_b = claim_job(conn_b, LEASE_S, MAX_ATTEMPTS)
        assert row_b is not None and row_b.id == submission_id
        conn_b.rollback()
    finally:
        conn_a.close()
        conn_b.close()


def test_committed_claim_is_skipped_while_its_lease_is_live(
    submission_id: int, db_url: str
) -> None:
    conn_a = psycopg.connect(db_url)
    conn_b = psycopg.connect(db_url)
    try:
        row_a = claim_job(conn_a, LEASE_S, MAX_ATTEMPTS)
        assert row_a is not None and row_a.id == submission_id

        # Committed like the worker does: no row lock is left, only the live lease
        # keeps B out.
        conn_a.commit()
        row_b = claim_job(conn_b, LEASE_S, MAX_ATTEMPTS)
        assert row_b is None
        conn_b.rollback()

        # B must also leave the row untouched, not just return None.
        assert _state(conn_b, submission_id) == ("running", 1, True, True)
    finally:
        conn_a.close()
        conn_b.close()


def test_claim_returns_none_when_the_queue_is_empty(db_url: str) -> None:
    # No fixture: the database must be empty, which holds because every test cleans up.
    conn = psycopg.connect(db_url)
    try:
        row = claim_job(conn, LEASE_S, MAX_ATTEMPTS)
        assert row is None
    finally:
        conn.close()


def test_claim_marks_the_job_running_with_a_live_lease(
    submission_id: int, db_url: str
) -> None:
    conn = psycopg.connect(db_url)
    try:
        row = claim_job(conn, LEASE_S, MAX_ATTEMPTS)
        assert row is not None
        assert row.id == submission_id
        assert row.attempts == 1

        # Commit first: a connection sees its own uncommitted writes, which proves nothing.
        conn.commit()
        assert _state(conn, submission_id) == ("running", 1, True, True)
    finally:
        conn.close()


# --- Re-claim and abandon (D25) -----------------------------------------------------
#
# Time is data in the row: a lease is expired by moving `locked_until` into the past,
# so no test sleeps or depends on the clock.

ABANDON_REASON = "max attempts reached"


@pytest.fixture
def worker(db_url: str) -> Iterator[psycopg.Connection]:
    conn = psycopg.connect(db_url)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _claim(conn: psycopg.Connection) -> ClaimedJob | None:
    job = claim_job(conn, LEASE_S, MAX_ATTEMPTS)
    conn.commit()  # like main(): other workers must see the claim
    return job


def _expire_lease(conn: psycopg.Connection, submission_id: int) -> None:
    conn.execute(
        "UPDATE submissions SET locked_until = NOW() - interval '1 second' "
        "WHERE id = %s",
        (submission_id,),
    )
    conn.commit()


def _claim_and_expire(conn: psycopg.Connection, submission_id: int, times: int) -> None:
    for _ in range(times):
        job = _claim(conn)
        assert job is not None and job.id == submission_id
        _expire_lease(conn, submission_id)


def _abandon(conn: psycopg.Connection) -> None:
    abandon_exhausted_jobs(conn, ABANDON_REASON, MAX_ATTEMPTS)
    conn.commit()


def _outcome(
    conn: psycopg.Connection, submission_id: int
) -> tuple[str, str | None, bool]:
    row = conn.execute(
        "SELECT status, error_reason, finished_at IS NOT NULL "
        "FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert row is not None
    return row


def _started_at(conn: psycopg.Connection, submission_id: int) -> object:
    row = conn.execute(
        "SELECT started_at FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row is not None
    return row[0]


def test_expired_lease_is_reclaimed_with_one_more_attempt(
    submission_id: int, worker: psycopg.Connection
) -> None:
    _claim_and_expire(worker, submission_id, times=1)

    job = _claim(worker)

    assert job is not None and job.id == submission_id
    assert job.attempts == 2
    assert _state(worker, submission_id) == ("running", 2, True, True)


def test_reclaim_keeps_the_first_started_at(
    submission_id: int, worker: psycopg.Connection
) -> None:
    # Queue wait time is started_at - created_at, so a retry must not move it.
    _claim(worker)
    first_started_at = _started_at(worker, submission_id)
    _expire_lease(worker, submission_id)

    _claim(worker)

    assert _started_at(worker, submission_id) == first_started_at


def test_job_runs_exactly_max_attempts_times(
    submission_id: int, worker: psycopg.Connection
) -> None:
    # Pins the off-by-one: with MAX_ATTEMPTS = 3 the third claim works, a fourth does not.
    _claim_and_expire(worker, submission_id, times=MAX_ATTEMPTS)

    assert _claim(worker) is None
    assert _state(worker, submission_id)[1] == MAX_ATTEMPTS


def test_abandon_fails_a_job_that_used_all_attempts(
    submission_id: int, worker: psycopg.Connection
) -> None:
    _claim_and_expire(worker, submission_id, times=MAX_ATTEMPTS)

    _abandon(worker)

    assert _outcome(worker, submission_id) == ("failed", ABANDON_REASON, True)


def test_abandon_leaves_the_last_attempt_alone_while_its_lease_is_live(
    submission_id: int, worker: psycopg.Connection
) -> None:
    # The worker running the final attempt is still working; it must not be failed.
    _claim_and_expire(worker, submission_id, times=MAX_ATTEMPTS - 1)
    _claim(worker)

    _abandon(worker)

    assert _outcome(worker, submission_id) == ("running", None, False)


def test_abandon_leaves_a_job_with_attempts_left_for_a_retry(
    submission_id: int, worker: psycopg.Connection
) -> None:
    _claim_and_expire(worker, submission_id, times=MAX_ATTEMPTS - 1)

    _abandon(worker)

    assert _outcome(worker, submission_id) == ("running", None, False)
    assert _claim(worker) is not None


@pytest.mark.parametrize("status", ["queued", "done", "failed"])
def test_abandon_only_touches_running_jobs(
    submission_id: int, worker: psycopg.Connection, status: str
) -> None:
    # Adversarial row: attempts used up and an expired lease, but not running.
    worker.execute(
        "UPDATE submissions SET status = %s, attempts = %s, "
        "locked_until = NOW() - interval '1 second' WHERE id = %s",
        (status, MAX_ATTEMPTS, submission_id),
    )
    worker.commit()

    _abandon(worker)

    assert _outcome(worker, submission_id)[:2] == (status, None)


def test_oldest_submission_is_claimed_first(
    submission_id: int, worker: psycopg.Connection
) -> None:
    # insert_submission always makes the same teacher and student, so a second call
    # would collide. Copy the first row instead, in its own transaction so that
    # created_at is later.
    row = worker.execute(
        """
        INSERT INTO submissions (assignment_id, student_id, code)
        SELECT assignment_id, student_id, code FROM submissions WHERE id = %s
        RETURNING id
        """,
        (submission_id,),
    ).fetchone()
    worker.commit()
    assert row is not None
    newer_id = row[0]

    first = _claim(worker)
    second = _claim(worker)

    assert first is not None and second is not None
    assert (first.id, second.id) == (submission_id, newer_id)


# --- queue wait (D42) ---


def test_claim_reports_the_wait_since_the_submission_was_made(
    submission_id: int, worker: psycopg.Connection
) -> None:
    worker.execute(
        "UPDATE submissions SET created_at = NOW() - INTERVAL '5 seconds' WHERE id = %s",
        (submission_id,),
    )
    worker.commit()

    job = _claim(worker)

    assert job is not None
    assert 5000 <= job.queue_wait_ms < 15000


def test_a_retry_reports_the_same_queue_wait_as_the_first_claim(
    submission_id: int, worker: psycopg.Connection
) -> None:
    # The wait is submitted -> FIRST claim. A job that is retried after its lease
    # expired must not look like it queued for the whole time it was running.
    worker.execute(
        "UPDATE submissions SET created_at = NOW() - INTERVAL '10 seconds' WHERE id = %s",
        (submission_id,),
    )
    worker.commit()
    first = _claim(worker)
    worker.execute(
        "UPDATE submissions SET locked_until = NOW() - INTERVAL '1 second' WHERE id = %s",
        (submission_id,),
    )
    worker.commit()

    retry = _claim(worker)

    assert first is not None and retry is not None
    assert retry.attempts == 2
    assert retry.queue_wait_ms == first.queue_wait_ms
