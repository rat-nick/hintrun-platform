from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import psycopg
import psycopg.rows

from hintrun.db import attempt_all_passed_sql
from hintrun.hint_choice import HINT_CHOICE_HIDDEN, NO_CHOICE, HintChoice
from hintrun.hint_pipeline import HintOutcome, HintSuccess
from hintrun.languages import DEFAULT_LANGUAGE
from hintrun.results import stored_text
from hintrun.wakeup import notify_worker

# Midnight today and the start of this month in the school's timezone (a bound `tz`), as
# absolute times: both must roll over at the school's midnight, not the server's. Every
# query that counts by day or month uses these, so the cap, the limits and the admin
# page agree.
DAY_START = "date_trunc('day', NOW() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s"


MONTH_START = "date_trunc('month', NOW() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s"


def get_current_monthly_spending(conn: psycopg.Connection, timezone: str) -> Decimal:
    """Sum the cost of all hints created this calendar month, in `timezone`.

    Failed and leak-rejected hints count too: the provider bills for them (D33).
    The timezone is explicit because the month must roll over at the school's midnight,
    not at the DB session's. Returns Decimal(0) when no hint has a cost yet.
    """
    row = conn.execute(
        f"""
        SELECT COALESCE(SUM(cost), 0)
        FROM hints
        WHERE created_at >= {MONTH_START}
        """,  # noqa: S608 - constants only; values are bound parameters
        {"tz": timezone},
    ).fetchone()
    if row is None:  # unreachable: an aggregate query always returns one row
        raise RuntimeError("spending query returned no row")
    return Decimal(row[0])


def insert_hint(
    conn: psycopg.Connection, submission_id: int, hint_outcome: HintOutcome
) -> bool:
    """Store a hint outcome. Returns False if the submission already had a hint.

    The caller owns the transaction and decides whether to commit.
    """
    text: str | None
    target_test: str | None
    leak_check_reason: str | None
    error_reason: str | None
    if isinstance(hint_outcome, HintSuccess):
        # The model may echo a NUL from the prompt (ticket 067); text cannot hold one.
        text = stored_text(hint_outcome.text)
        target_test = hint_outcome.target_test
        leak_check_passed = hint_outcome.leak_check_passed
        leak_check_reason = hint_outcome.leak_check_reason
        if leak_check_reason is not None:
            leak_check_reason = stored_text(leak_check_reason)
        error_reason = None
    else:
        # hints_error_xor_content: an error row has no content. leak_check_passed is
        # NOT NULL, and False is the only value the schema allows on an error row.
        text = None
        target_test = None
        leak_check_passed = False
        leak_check_reason = None
        error_reason = hint_outcome.error_reason.value

    row = conn.execute(
        """
        INSERT INTO hints (
            submission_id, text, target_test, prompt_version, model,
            used_reference_solution, leak_check_passed, leak_check_reason, error_reason,
            latency_ms, input_tokens, output_tokens, cost, currency, attempts
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (submission_id) DO NOTHING
        RETURNING id
        """,
        (
            submission_id,
            text,
            target_test,
            hint_outcome.prompt_version,
            hint_outcome.model,
            hint_outcome.used_reference_solution,
            leak_check_passed,
            leak_check_reason,
            error_reason,
            hint_outcome.latency_ms,
            hint_outcome.input_tokens,
            hint_outcome.output_tokens,
            hint_outcome.cost,
            hint_outcome.currency,
            hint_outcome.attempts,
        ),
    ).fetchone()
    return row is not None


@dataclass(frozen=True)
class HintContext:
    """What the hint prompt needs from an assignment."""

    description: str
    reference_solution: str | None
    time_limit_ms: int
    memory_limit_mb: int
    # The visible failing tests' input and expected output come from here (FR-58).
    test_file: str
    # FR-85: the page language of the assignment's class ("sr" or "en"), which picks
    # the profile's English hint prompt (LanguageProfile.hint_prompt_for).
    ui_language: str
    # FR-54: the reference solution is used only for submissions in this language.
    reference_language: str = DEFAULT_LANGUAGE


def get_hint_context(
    conn: psycopg.Connection, assignment_id: int
) -> HintContext | None:
    """Get the description, reference solution, limits and test file of an assignment,
    or None if missing.

    Separate from get_assignment: only the worker's hint step may read the reference
    solution, and the judging code has no need for it.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(HintContext)) as cur:
        cur.execute(
            "SELECT a.description, a.reference_solution, a.time_limit_ms, "
            "a.memory_limit_mb, a.reference_language, a.test_file, c.ui_language "
            "FROM assignments AS a JOIN classes AS c ON c.id = a.class_id "
            "WHERE a.id = %s",
            (assignment_id,),
        )
        return cur.fetchone()


@dataclass(frozen=True)
class ShownHint:
    """A hint as the student may see it.

    target_test is None when the hint is about a hidden case: its name is never shown
    (D39), so it is removed here and cannot reach a template. rating is the submitting
    student's own rating ("helpful" / "not_helpful"), or None if not rated yet (FR-23).
    """

    id: int
    text: str
    target_test: str | None
    rating: str | None


def get_shown_hint(conn: psycopg.Connection, submission_id: int) -> ShownHint | None:
    """Get the hint a student may see: one that passed the leak check (FR-16).

    Rejected and failed hints are stored but never returned. The decision is made here,
    in the query, so no caller can show a rejected hint by forgetting a check. The
    target name is blanked for a hidden case, and also when no result row matches it:
    unknown is treated as hidden (D39).
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(ShownHint)) as cur:
        cur.execute(
            """
            SELECT
                h.id,
                h.text,
                CASE WHEN COALESCE(t.hidden, TRUE) THEN NULL ELSE h.target_test END
                    AS target_test,
                r.rating
            FROM hints AS h
            JOIN submissions AS s ON s.id = h.submission_id
            LEFT JOIN test_results AS t
                ON t.submission_id = h.submission_id AND t.test_name = h.target_test
            LEFT JOIN hint_ratings AS r
                ON r.hint_id = h.id AND r.student_id = s.student_id
            WHERE h.submission_id = %s AND h.leak_check_passed AND h.error_reason IS NULL
            """,
            (submission_id,),
        )
        return cur.fetchone()


HINT_RATINGS = ("helpful", "not_helpful")


def insert_hint_rating(
    conn: psycopg.Connection, submission_id: int, student_id: int, rating: str
) -> int | None:
    """Store a student's rating of the hint on their submission (FR-23).

    Returns the new rating's id, or None if nothing was stored: the submission is not
    this student's, its hint was never shown (rejected, failed or missing), or the
    student already rated it. Once means once: a second rating never replaces the
    first. All three rules are in the one statement, so no caller can skip one. The
    caller owns the transaction.
    """
    if rating not in HINT_RATINGS:
        raise ValueError("rating must be 'helpful' or 'not_helpful'")
    row = conn.execute(
        """
        INSERT INTO hint_ratings (student_id, hint_id, rating)
        SELECT s.student_id, h.id, %s
        FROM hints AS h
        JOIN submissions AS s ON s.id = h.submission_id
        WHERE h.submission_id = %s
          AND s.student_id = %s
          AND h.leak_check_passed
          AND h.error_reason IS NULL
        ON CONFLICT (hint_id, student_id) DO NOTHING
        RETURNING id
        """,
        (rating, submission_id, student_id),
    ).fetchone()
    return int(row[0]) if row else None


def is_hint_pending(
    conn: psycopg.Connection, submission_id: int, pending_timeout_s: int
) -> bool:
    """Whether a requested hint may still arrive for this submission (D47).

    True when the student asked for a hint less than `pending_timeout_s` ago and no
    hint row exists yet. After that the page stops waiting, which also covers a worker
    that crashed and a cap that disabled hints (no row is written).
    """
    row = conn.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM submissions AS s
            WHERE s.id = %s
              AND s.hint_requested_at > NOW() - make_interval(secs => %s)
              AND NOT EXISTS (SELECT 1 FROM hints AS h WHERE h.submission_id = s.id)
        )
        """,
        (submission_id, pending_timeout_s),
    ).fetchone()
    return row is not None and bool(row[0])


# --- hint requests (D47) ---------------------------------------------------------------

HintRequestResult = Literal[
    "requested", "daily_limit", "already_solved", "hints_off", "not_allowed"
]


# FR-96: the assignment's setting as it is now, not the one the submission recorded:
# a teacher who turns hints off stops new requests on older attempts too. Whether a
# request is already stored comes along, because the page shows that state first.
ASSIGNMENT_HINTS_ENABLED_QUERY = """
    SELECT a.hints_enabled, s.hint_requested_at IS NOT NULL
    FROM submissions AS s
    JOIN assignments AS a ON a.id = s.assignment_id
    WHERE s.id = %(submission_id)s AND s.student_id = %(student_id)s
"""


COUNT_HINT_REQUESTS_TODAY_QUERY = f"""
    SELECT count(*)
    FROM submissions
    WHERE student_id = %(student_id)s
      AND hint_requested_at >= {DAY_START}
"""  # noqa: S608 - constants only; values are bound parameters


# Every condition for a valid request in one statement, so nothing can change between
# checking and writing: the student's own submission, checked, at least one case not
# passed (FR-13), and not asked before. The student's choice (FR-87) is checked and
# written here too: a chosen visible test must be one of this submission's visible
# results that did not pass, and "hidden tests" needs a hidden result that did not pass
# and no visible test named like the marker, which would make the choice ambiguous.
REQUEST_HINT_QUERY = """
    UPDATE submissions AS s
    SET hint_requested_at = NOW(),
        hint_test = %(hint_test)s,
        hint_hidden = %(hint_hidden)s
    WHERE s.id = %(submission_id)s
      AND s.student_id = %(student_id)s
      AND s.status = 'done'
      AND s.hint_requested_at IS NULL
      AND NOT EXISTS (SELECT 1 FROM hints AS h WHERE h.submission_id = s.id)
      -- FR-96 again: a teacher's flip committed after the hints_off check is still seen.
      AND EXISTS (
          SELECT 1 FROM assignments AS a
          WHERE a.id = s.assignment_id AND a.hints_enabled
      )
      AND EXISTS (
          SELECT 1 FROM test_results AS t
          WHERE t.submission_id = s.id AND t.outcome <> 'passed'
      )
      AND (
          %(hint_test)s::text IS NULL
          OR EXISTS (
              SELECT 1 FROM test_results AS t
              WHERE t.submission_id = s.id
                AND NOT t.hidden
                AND t.test_name = %(hint_test)s::text
                AND t.outcome <> 'passed'
          )
      )
      AND (
          NOT %(hint_hidden)s::boolean
          OR (
              EXISTS (
                  SELECT 1 FROM test_results AS t
                  WHERE t.submission_id = s.id AND t.hidden AND t.outcome <> 'passed'
              )
              AND NOT EXISTS (
                  SELECT 1 FROM test_results AS t
                  WHERE t.submission_id = s.id
                    AND NOT t.hidden
                    AND t.test_name = %(hidden_marker)s::text
              )
          )
      )
    RETURNING s.id
"""


# FR-37: "solved" is a finished submission with at least one test result and none that
# is not passed, hidden ones included. Attempt numbers count the student's submissions
# of the assignment in order, the same way the teacher pages do. ANY solving attempt
# blocks new requests, also on older failing attempts that never asked: otherwise a
# student who solved it could still collect one hint per old attempt, which is the hint
# farming FR-37 is there to stop. Hints already shown stay shown.
SOLVING_ATTEMPT_QUERY = f"""
    WITH attempts AS (
        SELECT s.id, s.status,
               ROW_NUMBER() OVER (ORDER BY s.created_at, s.id) AS number
        FROM submissions AS s
        WHERE s.student_id = %(student_id)s
          AND s.assignment_id = (
              SELECT assignment_id FROM submissions
              WHERE id = %(submission_id)s AND student_id = %(student_id)s
          )
    )
    SELECT a.number
    FROM attempts AS a
    WHERE {attempt_all_passed_sql("a")}
      -- The asked-about submission itself is FR-13's case (nothing to hint about).
      AND a.id <> %(submission_id)s
    ORDER BY a.number
    LIMIT 1
"""  # noqa: S608 - constants only; values are bound parameters


def solving_attempt(
    conn: psycopg.Connection, student_id: int, submission_id: int
) -> int | None:
    """The number of the student's first all-passed attempt at this submission's
    assignment other than this submission, or None (FR-37)."""
    row = conn.execute(
        SOLVING_ATTEMPT_QUERY,
        {"student_id": student_id, "submission_id": submission_id},
    ).fetchone()
    return int(row[0]) if row else None


def count_hint_requests_today(
    conn: psycopg.Connection, student_id: int, timezone: str
) -> int:
    """How many hints the student has asked for since midnight in `timezone`."""
    row = conn.execute(
        COUNT_HINT_REQUESTS_TODAY_QUERY, {"student_id": student_id, "tz": timezone}
    ).fetchone()
    return int(row[0]) if row else 0


def request_hint_for_submission(
    conn: psycopg.Connection,
    student_id: int,
    submission_id: int,
    daily_limit: int,
    timezone: str,
    choice: HintChoice = NO_CHOICE,
) -> HintRequestResult:
    """Record the student's request for a hint, and the test they chose (FR-87), within
    the daily limit.

    The caller owns the transaction and must commit; the commit of a recorded request
    wakes a hint thread (NFR-17). "hints_off" (FR-96): the teacher turned hints off for
    the assignment. "already_solved" (FR-37): another attempt at the assignment passed
    everything. Both are checked before the daily limit and write nothing, so a refusal
    never counts. "not_allowed" covers every other reason the same way: not their
    submission, not checked yet, all cases passed, already asked, or a choice that is
    not a failing test of this submission.
    """
    # Locks the student's row until commit, so the student's requests take turns. Without
    # it, two requests at the same moment could both count 19 and both pass.
    conn.execute("SELECT 1 FROM students WHERE id = %s FOR UPDATE", (student_id,))
    # The same order as the results page (`_hint_state`), so the logged reason is the
    # one the student sees.
    if solving_attempt(conn, student_id, submission_id) is not None:
        return "already_solved"
    enabled = conn.execute(
        ASSIGNMENT_HINTS_ENABLED_QUERY,
        {"submission_id": submission_id, "student_id": student_id},
    ).fetchone()
    if enabled is not None and not enabled[0] and not enabled[1]:
        # An already stored request shows as pending or unavailable on the page, so it
        # falls through to "not_allowed" below instead.
        return "hints_off"
    if count_hint_requests_today(conn, student_id, timezone) >= daily_limit:
        return "daily_limit"
    row = conn.execute(
        REQUEST_HINT_QUERY,
        {
            "submission_id": submission_id,
            "student_id": student_id,
            "hint_test": choice.test,
            "hint_hidden": choice.hidden,
            "hidden_marker": HINT_CHOICE_HIDDEN,
        },
    ).fetchone()
    if row is None:
        return "not_allowed"
    notify_worker(conn, "hint")
    return "requested"


def has_hint_request(conn: psycopg.Connection, submission_id: int) -> bool:
    """Whether a hint was asked for. A hint row counts too: hints made before D47 were
    automatic and have no request time, and a second request could never be answered."""
    row = conn.execute(
        """
        SELECT s.hint_requested_at IS NOT NULL
               OR EXISTS (SELECT 1 FROM hints AS h WHERE h.submission_id = s.id)
        FROM submissions AS s
        WHERE s.id = %s
        """,
        (submission_id,),
    ).fetchone()
    return bool(row[0]) if row else False
