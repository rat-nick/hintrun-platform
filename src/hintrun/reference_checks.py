"""The reference check queue (FR-82): the worker runs an assignment's reference solution
against its cases, so a teacher learns of a wrong expected output before students do.

A job of its own kind, in its own table: nothing here touches submissions, test_results
or hints. The queue works as the submission queue does (claim with SKIP LOCKED, a lease,
at most max_attempts claims, D25's ownership check on every write), and the worker
claims a check only when no submission is waiting.
"""

import datetime
from dataclasses import dataclass
from typing import Any

import psycopg
import psycopg.rows
from psycopg.types.json import Jsonb

from hintrun.results import JudgeResult, stored_text
from hintrun.testcases import is_empty_test_file
from hintrun.wakeup import notify_worker

# The one rule for "has a reference solution": a non-blank one. A save deletes the old
# check and queues a new one from the saved row, so a run of an outdated version can no
# longer write its result: the id it finishes by is gone (FR-82, "a save replaces it").
_DELETE_CHECK = "DELETE FROM reference_checks WHERE assignment_id = %s"
_QUEUE_CHECK = r"""
    INSERT INTO reference_checks (
        assignment_id, code, language, test_file, time_limit_ms, memory_limit_mb
    )
    SELECT id, reference_solution, reference_language, test_file, time_limit_ms,
           memory_limit_mb
    FROM assignments
    WHERE id = %s AND reference_solution ~ '\S'
"""


def queue_reference_check(conn: psycopg.Connection, assignment_id: int) -> bool:
    """Replace the assignment's check with a queued one for the row as saved now.

    Without a reference solution the check is only deleted. Call it in the transaction
    that saves the assignment, after the save, so the check copies the saved values.
    Returns whether a check was queued. The caller owns the transaction; its commit
    wakes the worker (NFR-17).
    """
    conn.execute(_DELETE_CHECK, (assignment_id,))
    row = conn.execute(
        "SELECT test_file FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    if row is None or is_empty_test_file(row[0]):
        # An assignment still being written (FR-114): nothing to run the solution on.
        return False
    queued = conn.execute(_QUEUE_CHECK, (assignment_id,)).rowcount == 1
    if queued:
        notify_worker(conn, "reference_check")
    return queued


@dataclass(frozen=True)
class ClaimedReferenceCheck:
    """A check the worker owns until its lease runs out, with everything it runs."""

    id: int
    assignment_id: int
    code: str
    language: str
    test_file: str
    time_limit_ms: int
    memory_limit_mb: int
    attempts: int
    queue_wait_ms: int


_CLAIM = """
    UPDATE reference_checks
    SET status = 'running',
        locked_until = NOW() + make_interval(secs => %s),
        attempts = attempts + 1,
        started_at = coalesce(started_at, NOW())
    WHERE id = (
        SELECT id FROM reference_checks
        WHERE status = 'queued'
           OR (status = 'running' AND locked_until < NOW() AND attempts < %s)
        ORDER BY created_at ASC
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, assignment_id, code, language, test_file, time_limit_ms,
        memory_limit_mb, attempts,
        -- From queueing to the first claim, as for submissions.
        (EXTRACT(EPOCH FROM (started_at - created_at)) * 1000)::bigint AS queue_wait_ms
"""


def claim_reference_check(
    conn: psycopg.Connection, lease_s: int, max_attempts: int
) -> ClaimedReferenceCheck | None:
    """Claim the oldest waiting check, or a running one whose lease ran out.

    The caller commits the claim so other job threads skip it.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(ClaimedReferenceCheck)) as cur:
        cur.execute(_CLAIM, (lease_s, max_attempts))
        return cur.fetchone()


_ABANDON = """
    UPDATE reference_checks
    SET status = 'failed', error_reason = %s, finished_at = NOW()
    WHERE status = 'running' AND locked_until < NOW() AND attempts >= %s
    RETURNING id, assignment_id, attempts
"""


@dataclass(frozen=True)
class AbandonedCheck:
    id: int
    assignment_id: int
    attempts: int


def abandon_exhausted_reference_checks(
    conn: psycopg.Connection, error_reason: str, max_attempts: int
) -> list[AbandonedCheck]:
    """Fail the checks whose last allowed run lost its lease, and return them."""
    with conn.cursor(row_factory=psycopg.rows.class_row(AbandonedCheck)) as cur:
        cur.execute(_ABANDON, (error_reason, max_attempts))
        return cur.fetchall()


# D25: only the run that still owns the row writes. A save in the meantime deleted the
# row, and a re-claim after a lost lease moved `attempts` on.
_FINISH = """
    UPDATE reference_checks
    SET status = 'done', results = %(results)s, finished_at = NOW()
    WHERE id = %(id)s AND attempts = %(attempts)s AND status = 'running'
"""
_FAIL = """
    UPDATE reference_checks
    SET status = 'failed', error_reason = %(reason)s, finished_at = NOW()
    WHERE id = %(id)s AND attempts = %(attempts)s AND status = 'running'
"""
# Hands the check back unclaimed, as release_job does for a submission (NFR-13).
_RELEASE = """
    UPDATE reference_checks
    SET status = 'queued', locked_until = NULL, attempts = attempts - 1,
        started_at = NULL
    WHERE id = %(id)s AND attempts = %(attempts)s AND status = 'running'
"""


def finish_reference_check(
    conn: psycopg.Connection,
    check_id: int,
    attempts: int,
    results: list[JudgeResult],
    *,
    output_max_chars: int,
    stderr_max_chars: int,
) -> bool:
    """Store the per-case results, cut to the given sizes, and mark the check done.

    Returns False, and stores nothing, if the run no longer owns the row. The caller
    owns the transaction.
    """
    cases = [_as_json(r, output_max_chars, stderr_max_chars) for r in results]
    params = {"id": check_id, "attempts": attempts, "results": Jsonb(cases)}
    return conn.execute(_FINISH, params).rowcount == 1


def fail_reference_check(
    conn: psycopg.Connection, check_id: int, attempts: int, reason: str
) -> bool:
    """End the check as failed with a fixed reason (never an exception message)."""
    params = {"id": check_id, "attempts": attempts, "reason": reason}
    return conn.execute(_FAIL, params).rowcount == 1


def release_reference_check(
    conn: psycopg.Connection, check_id: int, attempts: int
) -> bool:
    """Give a claimed check back to the queue without charging the attempt."""
    params = {"id": check_id, "attempts": attempts}
    return conn.execute(_RELEASE, params).rowcount == 1


def _as_json(
    result: JudgeResult, output_max_chars: int, stderr_max_chars: int
) -> dict[str, Any]:
    """One case as stored. Every text has a known upper size: the output keeps its
    start (with `output_cut` when cut, FR-57), the stderr tail its end."""
    output = result.output
    output_cut = output is not None and len(output) > output_max_chars
    if output is not None:
        output = stored_text(output[:output_max_chars])
    stderr_tail = result.stderr_tail
    if stderr_tail is not None:
        stderr_tail = stderr_tail[-stderr_max_chars:]
        stderr_tail = stored_text(stderr_tail)
    return {
        "name": result.name,
        "hidden": result.hidden,
        "outcome": result.outcome,
        "output": output,
        "output_cut": output_cut,
        "stderr_tail": stderr_tail,
        "duration_ms": result.duration_ms,
        "peak_memory_kb": result.peak_memory_kb,
    }


@dataclass(frozen=True)
class CheckedCase(JudgeResult):
    """A case of a reference check: a verdict like a submission's, whose output may
    have been cut when it was stored."""

    output_cut: bool = False


@dataclass(frozen=True)
class ReferenceCheck:
    """The latest check of an assignment, as stored."""

    id: int
    status: str
    error_reason: str | None
    language: str
    created_at: datetime.datetime
    finished_at: datetime.datetime | None
    results: list[CheckedCase]


def get_reference_check(
    conn: psycopg.Connection, assignment_id: int
) -> ReferenceCheck | None:
    """The assignment's check, or None if it has none. `results` is empty until done."""
    row = conn.execute(
        """
        SELECT id, status, error_reason, language, created_at, finished_at, results
        FROM reference_checks
        WHERE assignment_id = %s
        """,
        (assignment_id,),
    ).fetchone()
    if row is None:
        return None
    check_id, status, error_reason, language, created_at, finished_at, results = row
    return ReferenceCheck(
        id=check_id,
        status=status,
        error_reason=error_reason,
        language=language,
        created_at=created_at,
        finished_at=finished_at,
        results=[_checked_case(case) for case in results or []],
    )


def _checked_case(case: dict[str, Any]) -> CheckedCase:
    # Explicit keys, with defaults for the optional ones, so a row written by an
    # older version of this code still loads.
    return CheckedCase(
        name=case["name"],
        outcome=case["outcome"],
        output=case.get("output"),
        duration_ms=case["duration_ms"],
        hidden=case.get("hidden", False),
        stderr_tail=case.get("stderr_tail"),
        peak_memory_kb=case.get("peak_memory_kb"),
        output_cut=case.get("output_cut", False),
    )
