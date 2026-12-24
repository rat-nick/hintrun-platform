from dataclasses import dataclass

import psycopg
import psycopg.rows

from hintrun.db import attempt_all_passed_sql
from hintrun.hint_choice import NO_CHOICE, HintChoice
from hintrun.languages import DEFAULT_LANGUAGE
from hintrun.results import JudgeResult, stored_text

CLAIM_QUERY = """
    UPDATE submissions
    SET     status = 'running', 
            locked_until = NOW() + make_interval(secs => %s), 
            attempts = attempts + 1, 
            started_at = coalesce(started_at, NOW())
    WHERE id = (
        SELECT id FROM
        submissions
        WHERE
            (status = 'queued')
            OR (status = 'running' AND locked_until < NOW() AND attempts < %s)
        ORDER BY created_at ASC
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, assignment_id, code, attempts, language,
        -- Time from submitting to the FIRST claim. started_at keeps its first value
        -- (coalesce above), so a retry does not inflate the queue wait.
        (EXTRACT(EPOCH FROM (started_at - created_at)) * 1000)::bigint AS queue_wait_ms
"""


ABANDON_QUERY = """
    UPDATE submissions
    SET 
        status = 'failed',
        error_reason = %s,
        finished_at = NOW()
    WHERE 
        status = 'running' 
        AND locked_until < NOW()
        AND attempts >= %s 
    """


@dataclass(frozen=True)
class ClaimedJob:
    """A job that has been claimed for execution.

    The caller owns the transaction. If the job is finished or failed, the caller must
    commit or roll back the transaction to release the row lock.
    """

    id: int
    assignment_id: int
    code: str
    attempts: int
    queue_wait_ms: int
    # The profile it runs with (FR-53): a configured language when it was submitted.
    language: str = DEFAULT_LANGUAGE


def claim_job(
    conn: psycopg.Connection, lease_s: int, max_attempts: int
) -> ClaimedJob | None:
    """Claim a job from the database.

    Returns the claimed job as a ClaimedJob instance, or None if no job is available.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(ClaimedJob)) as cur:
        cur.execute(CLAIM_QUERY, (lease_s, max_attempts))
        row = cur.fetchone()
        return row


def abandon_exhausted_jobs(
    conn: psycopg.Connection, error_reason: str, max_attempts: int
) -> None:
    """Mark a job as failed if it has been running too long and has reached the max attempts."""
    with conn.cursor() as cur:
        cur.execute(ABANDON_QUERY, (error_reason, max_attempts))


# D25: a result is written only by the run that still owns the row. If the lease ran
# out and another worker re-claimed the job, `attempts` has moved on and this run's
# late result must be dropped. `status = 'running'` also protects a row that was
# already abandoned or finished.
FINISH_QUERY = """
    UPDATE submissions
    SET status = 'done', finished_at = NOW(),
        time_limit_ms = %(time_limit_ms)s, memory_limit_mb = %(memory_limit_mb)s
    WHERE id = %(job_id)s AND attempts = %(attempts)s AND status = 'running'
    RETURNING id
"""


# submissions.error_reason when the teacher's test file does not parse: the one failure
# that is not the system's (FR-67).
INVALID_TEST_FILE = "invalid test file"


FAIL_QUERY = """
    UPDATE submissions
    SET status = 'failed', error_reason = %s, finished_at = NOW()
    WHERE id = %s AND attempts = %s AND status = 'running'
"""


# Hands a job back as if it had never been claimed: queued, no lease, the attempt
# returned. Safe for D25: while the row is queued no run can write it, and the next
# claim moves `attempts` back past any older run's value. started_at goes too, so
# queue_wait_ms measures to the claim that really runs the job (evaluation data).
RELEASE_QUERY = """
    UPDATE submissions
    SET status = 'queued', locked_until = NULL, attempts = attempts - 1,
        started_at = NULL
    WHERE id = %s AND attempts = %s AND status = 'running'
"""


def release_job(conn: psycopg.Connection, job_id: int, attempts: int) -> bool:
    """Give a claimed job back to the queue without charging the attempt.

    For a run that never got to the student's code because the worker itself is
    wrong (NFR-13). `attempts` is the value from the claim; returns False, and changes
    nothing, if the row no longer carries it. The caller owns the transaction.
    """
    cur = conn.execute(RELEASE_QUERY, (job_id, attempts))
    return cur.rowcount == 1


def fail_job(
    conn: psycopg.Connection, job_id: int, attempts: int, error_reason: str
) -> bool:
    """Mark a job as failed for a reason the student cannot fix by resubmitting.

    `attempts` is the value from the claim. Returns False, and changes nothing, if the
    row no longer carries it (D25). The caller owns the transaction. error_reason must
    be a fixed text: it can be shown to students, so never put exception messages or
    test data into it.
    """
    cur = conn.execute(FAIL_QUERY, (error_reason, job_id, attempts))
    return cur.rowcount == 1


def finish_job(
    conn: psycopg.Connection,
    job_id: int,
    attempts: int,
    results: list[JudgeResult],
    *,
    time_limit_ms: int,
    memory_limit_mb: int,
) -> bool:
    """Store the per-case results and mark the job done, in one transaction.

    `attempts` is the value from the claim. Returns False, and stores nothing, if the
    row no longer carries it (D25). The limits are the ones the run used (FR-42): the
    assignment's can change later.

    The results were judged on the program's raw text; only the stored copy has each
    NUL replaced (stored_text), so a stray NUL still fails its case.
    """
    if not results:
        raise ValueError("Results list cannot be empty")

    with conn.cursor() as cur, conn.transaction():
        # The conditional update comes first: it takes the row lock and tells us
        # whether we still own the job before any result row is written.
        cur.execute(
            FINISH_QUERY,
            {
                "job_id": job_id,
                "attempts": attempts,
                "time_limit_ms": time_limit_ms,
                "memory_limit_mb": memory_limit_mb,
            },
        )
        if cur.fetchone() is None:
            return False

        cur.executemany(
            """
            INSERT INTO test_results (submission_id, test_name, outcome, output, duration_ms, hidden, stderr_tail, peak_memory_kb)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    job_id,
                    r.name,
                    r.outcome,
                    None if r.output is None else stored_text(r.output),
                    r.duration_ms,
                    r.hidden,
                    None if r.stderr_tail is None else stored_text(r.stderr_tail),
                    r.peak_memory_kb,
                )
                for r in results
            ],
        )
    return True


@dataclass(frozen=True)
class ClaimedHintRequest:
    """A hint request a hint thread has taken, with what the pipeline needs."""

    submission_id: int
    assignment_id: int
    code: str
    judge_results: list[JudgeResult]
    # The limits the run used (FR-42); None for submissions checked before they
    # were stored.
    time_limit_ms: int | None = None
    memory_limit_mb: int | None = None
    language: str = DEFAULT_LANGUAGE
    # The test the student asked about (FR-87); requests before ticket 080 have none.
    choice: HintChoice = NO_CHOICE


# Same pattern as CLAIM_QUERY: SKIP LOCKED so two hint threads never take the same
# request, and a lease so a request whose thread died is taken again. Requests older
# than the page's waiting time are left alone: nobody is waiting for them any more.
CLAIM_HINT_QUERY = f"""
    UPDATE submissions
    SET hint_locked_until = NOW() + make_interval(secs => %(lease_s)s)
    WHERE id = (
        SELECT s.id
        FROM submissions AS s
        WHERE s.hint_requested_at > NOW() - make_interval(secs => %(window_s)s)
          AND (s.hint_locked_until IS NULL OR s.hint_locked_until < NOW())
          AND NOT EXISTS (SELECT 1 FROM hints AS h WHERE h.submission_id = s.id)
          -- FR-37 at the point that costs money: a request made while the solving
          -- attempt was still running is never sent to the model. Same definition of
          -- "solved" as SOLVING_ATTEMPT_QUERY.
          AND NOT EXISTS (
              SELECT 1 FROM submissions AS o
              WHERE o.student_id = s.student_id
                AND o.assignment_id = s.assignment_id
                AND o.id <> s.id
                AND {attempt_all_passed_sql("o")}
          )
        ORDER BY s.hint_requested_at
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, assignment_id, code, time_limit_ms, memory_limit_mb, language,
              hint_test, hint_hidden
"""  # noqa: S608 - constants only; values are bound parameters


def claim_hint_request(
    conn: psycopg.Connection, lease_s: int, window_s: int
) -> ClaimedHintRequest | None:
    """Take the oldest open hint request, or None. The caller commits the claim."""
    row = conn.execute(
        CLAIM_HINT_QUERY, {"lease_s": lease_s, "window_s": window_s}
    ).fetchone()
    if row is None:
        return None
    (
        submission_id,
        assignment_id,
        code,
        time_limit_ms,
        memory_limit_mb,
        language,
        hint_test,
        hint_hidden,
    ) = row
    # In case order (rows are inserted in that order): the prompt shows the first
    # failing cases, so the order must be the one the teacher wrote.
    results = conn.execute(
        """
        SELECT test_name, outcome, output, duration_ms, hidden, stderr_tail,
               peak_memory_kb
        FROM test_results
        WHERE submission_id = %s
        ORDER BY id
        """,
        (submission_id,),
    ).fetchall()
    return ClaimedHintRequest(
        submission_id=submission_id,
        assignment_id=assignment_id,
        code=code,
        judge_results=[JudgeResult(*r) for r in results],
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        language=language,
        choice=HintChoice(test=hint_test, hidden=hint_hidden),
    )
