"""Queries for the admin dashboard: costs, hint and queue health, teacher accounts.

Aggregates only, and no student names or usernames: the admin page is for running the
system, not for looking at students (that is the teacher view).
"""

import datetime
from dataclasses import dataclass, field
from decimal import Decimal

import psycopg
import psycopg.rows

from hintrun.db import attempt_all_passed_sql
from hintrun.db_hints import DAY_START, MONTH_START
from hintrun.db_queue import INVALID_TEST_FILE


def admin_exists(conn: psycopg.Connection) -> bool:
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM teachers WHERE is_admin)"
    ).fetchone()
    return row is not None and bool(row[0])


def make_teacher_admin(conn: psycopg.Connection, email: str) -> bool:
    """Set is_admin on the teacher with this email (case-insensitive).

    Returns False if there is no such teacher. The caller owns the transaction.
    """
    cursor = conn.execute(
        "UPDATE teachers SET is_admin = TRUE WHERE lower(email) = lower(%s)", (email,)
    )
    return cursor.rowcount == 1


@dataclass(frozen=True)
class TeacherAccount:
    id: int
    email: str = field(repr=False)
    name: str = field(repr=False)
    is_admin: bool
    class_count: int


def list_teachers(conn: psycopg.Connection) -> list[TeacherAccount]:
    with conn.cursor(row_factory=psycopg.rows.class_row(TeacherAccount)) as cur:
        cur.execute(
            """
            SELECT t.id, t.email, t.name, t.is_admin,
                   (SELECT COUNT(*) FROM classes AS c WHERE c.teacher_id = t.id)
                       AS class_count
            FROM teachers AS t
            ORDER BY lower(t.name), t.id
            """
        )
        return cur.fetchall()


def get_teacher_account(
    conn: psycopg.Connection, teacher_id: int
) -> TeacherAccount | None:
    with conn.cursor(row_factory=psycopg.rows.class_row(TeacherAccount)) as cur:
        cur.execute(
            """
            SELECT t.id, t.email, t.name, t.is_admin,
                   (SELECT COUNT(*) FROM classes AS c WHERE c.teacher_id = t.id)
                       AS class_count
            FROM teachers AS t
            WHERE t.id = %s
            """,
            (teacher_id,),
        )
        return cur.fetchone()


@dataclass(frozen=True)
class AllTimeTotals:
    """Real use since the start (FR-67): what happened, never what was registered.

    Every share is computed in SQL from integers and rounded down, so "100%" can only
    mean none was missing. Where a number could be too high or too low, it is too low. Days and minutes are in the budget timezone.
    """

    # Usage
    students_submitted: int
    students_registered: int
    teachers: int  # whose classes have a submission
    classes: int  # with a submission, active or not
    assignments: int  # with a submission, archived or not
    first_submission: datetime.date | None
    days_with_submissions: int
    # Volume
    submissions_checked: int
    test_cases_run: int
    # Load
    busiest_day: datetime.date | None
    busiest_day_submissions: int
    busiest_minute_submissions: int
    turnaround_median_s: float | None
    turnaround_p95_s: float | None
    # Reliability
    failed_submissions: int  # by the system: a teacher's broken test file is not
    checked_share_permille: int | None  # done / (done + failed), rounded down
    # Hints, from hint rows (hints before D47 have no request time)
    hints_shown: int
    hints_blocked: int  # by the leak check
    hints_failed: int
    ratings_helpful: int
    ratings_total: int
    helpful_share_pct: int | None  # of all ratings, rounded down
    hint_cost: Decimal


@dataclass(frozen=True)
class LanguageCount:
    language: str
    submissions: int


def get_all_time_totals(conn: psycopg.Connection, timezone: str) -> AllTimeTotals:
    with conn.cursor(row_factory=psycopg.rows.class_row(AllTimeTotals)) as cur:
        cur.execute(
            """
            WITH s AS (
                SELECT
                    COUNT(DISTINCT student_id) AS students_submitted,
                    MIN((created_at AT TIME ZONE %(tz)s)::date) AS first_submission,
                    COUNT(DISTINCT (created_at AT TIME ZONE %(tz)s)::date)
                        AS days_with_submissions,
                    COUNT(*) FILTER (WHERE status = 'done') AS submissions_checked,
                    COUNT(*) FILTER (
                        WHERE status = 'failed'
                          AND error_reason IS DISTINCT FROM %(invalid_test_file)s
                    ) AS failed_submissions,
                    percentile_cont(0.5) WITHIN GROUP (
                        ORDER BY EXTRACT(EPOCH FROM finished_at - created_at)
                    ) FILTER (WHERE status = 'done' AND finished_at IS NOT NULL)
                        ::float AS turnaround_median_s,
                    percentile_cont(0.95) WITHIN GROUP (
                        ORDER BY EXTRACT(EPOCH FROM finished_at - created_at)
                    ) FILTER (WHERE status = 'done' AND finished_at IS NOT NULL)
                        ::float AS turnaround_p95_s
                FROM submissions
            ),
            per_day AS (
                SELECT (created_at AT TIME ZONE %(tz)s)::date AS day, COUNT(*) AS n
                FROM submissions GROUP BY 1
                ORDER BY n DESC, day LIMIT 1
            ),
            per_minute AS (
                SELECT COUNT(*) AS n FROM submissions
                GROUP BY date_trunc('minute', created_at)
                ORDER BY n DESC LIMIT 1
            ),
            h AS (
                SELECT
                    COUNT(*) FILTER (
                        WHERE error_reason IS NULL AND leak_check_passed
                    ) AS hints_shown,
                    COUNT(*) FILTER (
                        WHERE error_reason IS NULL AND NOT leak_check_passed
                    ) AS hints_blocked,
                    COUNT(*) FILTER (WHERE error_reason IS NOT NULL) AS hints_failed,
                    COALESCE(SUM(cost), 0) AS hint_cost
                FROM hints
            ),
            r AS (
                SELECT COUNT(*) FILTER (WHERE rating = 'helpful') AS helpful,
                       COUNT(*) AS total
                FROM hint_ratings
            )
            SELECT
                s.students_submitted,
                (SELECT COUNT(*) FROM students) AS students_registered,
                (SELECT COUNT(DISTINCT c.teacher_id)
                 FROM classes AS c
                 JOIN assignments AS a ON a.class_id = c.id
                 WHERE EXISTS (SELECT 1 FROM submissions AS x
                               WHERE x.assignment_id = a.id)) AS teachers,
                (SELECT COUNT(DISTINCT a.class_id)
                 FROM assignments AS a
                 WHERE EXISTS (SELECT 1 FROM submissions AS x
                               WHERE x.assignment_id = a.id)) AS classes,
                (SELECT COUNT(*) FROM assignments AS a
                 WHERE EXISTS (SELECT 1 FROM submissions AS x
                               WHERE x.assignment_id = a.id)) AS assignments,
                s.first_submission,
                s.days_with_submissions,
                s.submissions_checked,
                -- compile_error: the program did not build, so no case ran (FR-55).
                -- A kill with 0 ms: the container was stopped before this case finished
                -- (sandbox._unfinished_result). Only the first of them had started, so
                -- this is at most one too low per such submission, never too high.
                (SELECT COUNT(*) FROM test_results
                 WHERE outcome <> 'compile_error'
                   AND NOT (duration_ms = 0 AND outcome IN ('tle', 'mle', 'ole'))
                ) AS test_cases_run,
                (SELECT day FROM per_day) AS busiest_day,
                COALESCE((SELECT n FROM per_day), 0) AS busiest_day_submissions,
                COALESCE((SELECT n FROM per_minute), 0) AS busiest_minute_submissions,
                s.turnaround_median_s,
                s.turnaround_p95_s,
                s.failed_submissions,
                (s.submissions_checked * 1000
                    / NULLIF(s.submissions_checked + s.failed_submissions, 0))::int
                    AS checked_share_permille,
                h.hints_shown, h.hints_blocked, h.hints_failed,
                r.helpful AS ratings_helpful,
                r.total AS ratings_total,
                (r.helpful * 100 / NULLIF(r.total, 0))::int AS helpful_share_pct,
                h.hint_cost
            FROM s, h, r
            """,
            {"tz": timezone, "invalid_test_file": INVALID_TEST_FILE},
        )
        row = cur.fetchone()
    if row is None:  # unreachable: the CTEs without GROUP BY give exactly one row
        raise RuntimeError("all-time totals query returned no row")
    return row


def get_language_counts(conn: psycopg.Connection) -> list[LanguageCount]:
    """Checked submissions per language, the most used first."""
    with conn.cursor(row_factory=psycopg.rows.class_row(LanguageCount)) as cur:
        cur.execute(
            """
            SELECT language, COUNT(*) AS submissions
            FROM submissions
            WHERE status = 'done'
            GROUP BY language
            ORDER BY submissions DESC, language
            """
        )
        return cur.fetchall()


@dataclass(frozen=True)
class QueueHealth:
    queued: int
    running: int
    stuck: int  # running, but the lease ran out: the worker likely died
    oldest_queued_s: int | None
    failed_7d: int
    submissions_24h: int
    avg_wait_s_24h: float | None  # created -> started, the queue wait
    max_wait_s_24h: float | None


def get_queue_health(conn: psycopg.Connection) -> QueueHealth:
    with conn.cursor(row_factory=psycopg.rows.class_row(QueueHealth)) as cur:
        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'queued') AS queued,
                COUNT(*) FILTER (WHERE status = 'running') AS running,
                COUNT(*) FILTER (
                    WHERE status = 'running' AND locked_until < NOW()
                ) AS stuck,
                EXTRACT(EPOCH FROM NOW() - MIN(created_at) FILTER (
                    WHERE status = 'queued'
                ))::int AS oldest_queued_s,
                COUNT(*) FILTER (
                    WHERE status = 'failed' AND created_at > NOW() - INTERVAL '7 days'
                ) AS failed_7d,
                COUNT(*) FILTER (
                    WHERE created_at > NOW() - INTERVAL '24 hours'
                ) AS submissions_24h,
                AVG(EXTRACT(EPOCH FROM started_at - created_at)) FILTER (
                    WHERE started_at IS NOT NULL
                      AND created_at > NOW() - INTERVAL '24 hours'
                )::float AS avg_wait_s_24h,
                MAX(EXTRACT(EPOCH FROM started_at - created_at)) FILTER (
                    WHERE started_at IS NOT NULL
                      AND created_at > NOW() - INTERVAL '24 hours'
                )::float AS max_wait_s_24h
            FROM submissions
            """
        )
        row = cur.fetchone()
    if row is None:  # unreachable: an aggregate query always returns one row
        raise RuntimeError("queue query returned no row")
    return row


@dataclass(frozen=True)
class HintOutcomeRow:
    """Hints of this month grouped by what happened to them."""

    kind: str  # "shown", "rejected" or "error"
    reason: str | None  # leak_check_reason for rejected, error_reason for error
    count: int
    avg_latency_ms: int | None
    avg_input_tokens: int | None
    avg_output_tokens: int | None
    cost: Decimal


def get_hint_outcomes(conn: psycopg.Connection, timezone: str) -> list[HintOutcomeRow]:
    with conn.cursor(row_factory=psycopg.rows.class_row(HintOutcomeRow)) as cur:
        cur.execute(
            f"""
            SELECT
                CASE
                    WHEN error_reason IS NOT NULL THEN 'error'
                    WHEN leak_check_passed THEN 'shown'
                    ELSE 'rejected'
                END AS kind,
                COALESCE(error_reason, leak_check_reason) AS reason,
                COUNT(*) AS count,
                AVG(latency_ms)::int AS avg_latency_ms,
                AVG(input_tokens)::int AS avg_input_tokens,
                AVG(output_tokens)::int AS avg_output_tokens,
                COALESCE(SUM(cost), 0) AS cost
            FROM hints
            WHERE created_at >= {MONTH_START}
            GROUP BY 1, 2
            ORDER BY 1 DESC, 2 NULLS FIRST
            """,  # noqa: S608 - constants only; values are bound parameters
            {"tz": timezone},
        )
        return cur.fetchall()


@dataclass(frozen=True)
class DailyActivity:
    """One calendar day in the budget timezone (FR-68)."""

    day: datetime.date
    students: int  # who submitted
    submissions: int
    wait_p95_s: float | None  # created -> started; None if none had started
    failed: int  # by the system: a teacher's broken test file is not (as in FR-67)
    hints: int
    cost: Decimal


def get_daily_activity(
    conn: psycopg.Connection, timezone: str, days: int
) -> list[DailyActivity]:
    """Every day of the last `days` calendar days (today included) with at least one
    submission or hint, newest first. Days are in `timezone`, so a night submission
    lands on the school's day, and a window does not shift on DST days.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(DailyActivity)) as cur:
        cur.execute(
            """
            WITH first_day AS (
                SELECT (now() AT TIME ZONE %(tz)s)::date - (%(days)s - 1) AS d
            ),
            s AS (
                SELECT
                    (created_at AT TIME ZONE %(tz)s)::date AS day,
                    COUNT(DISTINCT student_id) AS students,
                    COUNT(*) AS submissions,
                    percentile_cont(0.95) WITHIN GROUP (
                        ORDER BY EXTRACT(EPOCH FROM started_at - created_at)
                    ) FILTER (WHERE started_at IS NOT NULL)::float AS wait_p95_s,
                    COUNT(*) FILTER (
                        WHERE status = 'failed'
                          AND error_reason IS DISTINCT FROM %(invalid_test_file)s
                    ) AS failed
                FROM submissions
                WHERE (created_at AT TIME ZONE %(tz)s)::date >= (SELECT d FROM first_day)
                GROUP BY 1
            ),
            h AS (
                SELECT
                    (created_at AT TIME ZONE %(tz)s)::date AS day,
                    COUNT(*) AS hints,
                    COALESCE(SUM(cost), 0) AS cost
                FROM hints
                WHERE (created_at AT TIME ZONE %(tz)s)::date >= (SELECT d FROM first_day)
                GROUP BY 1
            )
            SELECT
                day,
                COALESCE(s.students, 0) AS students,
                COALESCE(s.submissions, 0) AS submissions,
                s.wait_p95_s,
                COALESCE(s.failed, 0) AS failed,
                COALESCE(h.hints, 0) AS hints,
                COALESCE(h.cost, 0) AS cost
            FROM s FULL JOIN h USING (day)
            ORDER BY day DESC
            """,
            {"tz": timezone, "days": days, "invalid_test_file": INVALID_TEST_FILE},
        )
        return cur.fetchall()


@dataclass(frozen=True)
class RecentActivity:
    """Who used the system lately (FR-68). Windows are calendar days in the budget
    timezone, today included, like the per-day list."""

    students_7d: int
    classes_7d: int
    students_30d: int
    classes_30d: int
    never_logged_in: int  # enrolled in an active class, last_login NULL
    enrolled_in_active: int  # the population of never_logged_in


def get_recent_activity(
    conn: psycopg.Connection, timezone: str, short_days: int, long_days: int
) -> RecentActivity:
    with conn.cursor(row_factory=psycopg.rows.class_row(RecentActivity)) as cur:
        cur.execute(
            """
            WITH today AS (SELECT (now() AT TIME ZONE %(tz)s)::date AS d),
            recent AS (
                SELECT s.student_id, a.class_id,
                       (s.created_at AT TIME ZONE %(tz)s)::date
                           > (SELECT d FROM today) - %(short)s AS short
                FROM submissions AS s
                JOIN assignments AS a ON a.id = s.assignment_id
                WHERE (s.created_at AT TIME ZONE %(tz)s)::date
                      > (SELECT d FROM today) - %(long)s
            ),
            active_students AS (
                SELECT DISTINCT st.id, st.last_login
                FROM students AS st
                JOIN enrollments AS e ON e.student_id = st.id
                JOIN classes AS c ON c.id = e.class_id AND c.active
            )
            SELECT
                COUNT(DISTINCT student_id) FILTER (WHERE short) AS students_7d,
                COUNT(DISTINCT class_id) FILTER (WHERE short) AS classes_7d,
                COUNT(DISTINCT student_id) AS students_30d,
                COUNT(DISTINCT class_id) AS classes_30d,
                (SELECT COUNT(*) FROM active_students
                 WHERE last_login IS NULL) AS never_logged_in,
                (SELECT COUNT(*) FROM active_students) AS enrolled_in_active
            FROM recent
            """,
            {"tz": timezone, "short": short_days, "long": long_days},
        )
        row = cur.fetchone()
    if row is None:  # unreachable: an aggregate query always returns one row
        raise RuntimeError("recent activity query returned no row")
    return row


@dataclass(frozen=True)
class LanguageOutcomes:
    """Submissions of the last days per language. The shares are of `checked` (status
    done), not of `submissions`: a failed or queued one has no results to look at."""

    language: str
    submissions: int
    failed: int  # by the system
    checked: int
    with_compile_error: int
    with_timeout: int
    with_memory: int  # mle or correct_mle


def get_language_outcomes(
    conn: psycopg.Connection, timezone: str, days: int
) -> list[LanguageOutcomes]:
    """A submission counts once per kind however many of its tests hit it. Kills with
    0 ms count here, unlike in FR-67's test cases run: when the container is stopped,
    the case that caused it is stored with 0 ms as well, and the submission really did
    run out of time or memory."""
    with conn.cursor(row_factory=psycopg.rows.class_row(LanguageOutcomes)) as cur:
        cur.execute(
            """
            SELECT
                s.language,
                COUNT(*) AS submissions,
                COUNT(*) FILTER (
                    WHERE s.status = 'failed'
                      AND s.error_reason IS DISTINCT FROM %(invalid_test_file)s
                ) AS failed,
                COUNT(*) FILTER (WHERE s.status = 'done') AS checked,
                COUNT(*) FILTER (
                    WHERE s.status = 'done' AND EXISTS (
                        SELECT 1 FROM test_results AS t
                        WHERE t.submission_id = s.id AND t.outcome = 'compile_error')
                ) AS with_compile_error,
                COUNT(*) FILTER (
                    WHERE s.status = 'done' AND EXISTS (
                        SELECT 1 FROM test_results AS t
                        WHERE t.submission_id = s.id AND t.outcome = 'tle')
                ) AS with_timeout,
                COUNT(*) FILTER (
                    WHERE s.status = 'done' AND EXISTS (
                        SELECT 1 FROM test_results AS t
                        WHERE t.submission_id = s.id
                          AND t.outcome IN ('mle', 'correct_mle'))
                ) AS with_memory
            FROM submissions AS s
            WHERE (s.created_at AT TIME ZONE %(tz)s)::date
                  >= (now() AT TIME ZONE %(tz)s)::date - (%(days)s - 1)
            GROUP BY s.language
            ORDER BY submissions DESC, s.language
            """,
            {"tz": timezone, "days": days, "invalid_test_file": INVALID_TEST_FILE},
        )
        return cur.fetchall()


@dataclass(frozen=True)
class RatingCounts:
    """Ratings of the hints created this month, and how many shown hints got one."""

    helpful: int
    not_helpful: int
    shown_hints: int
    rated_hints: int  # shown hints with at least one rating


def get_rating_counts(conn: psycopg.Connection, timezone: str) -> RatingCounts:
    with conn.cursor(row_factory=psycopg.rows.class_row(RatingCounts)) as cur:
        cur.execute(
            f"""
            SELECT
                COUNT(r.id) FILTER (WHERE r.rating = 'helpful') AS helpful,
                COUNT(r.id) FILTER (WHERE r.rating = 'not_helpful') AS not_helpful,
                COUNT(DISTINCT h.id) FILTER (
                    WHERE h.leak_check_passed AND h.error_reason IS NULL
                ) AS shown_hints,
                COUNT(DISTINCT h.id) FILTER (
                    WHERE h.leak_check_passed AND h.error_reason IS NULL
                      AND r.id IS NOT NULL
                ) AS rated_hints
            FROM hints AS h
            LEFT JOIN hint_ratings AS r ON r.hint_id = h.id
            WHERE h.created_at >= {MONTH_START}
            """,  # noqa: S608 - constants only; values are bound parameters
            {"tz": timezone},
        )
        row = cur.fetchone()
    if row is None:  # unreachable: an aggregate query always returns one row
        raise RuntimeError("ratings query returned no row")
    return row


_UNANSWERED = f"""
    s.hint_requested_at < NOW() - make_interval(secs => %(timeout_s)s)
    -- A hint thread that claimed it late may still be waiting for the model.
    AND (s.hint_locked_until IS NULL OR s.hint_locked_until < NOW())
    AND NOT EXISTS (SELECT 1 FROM hints AS h WHERE h.submission_id = s.id)
    AND NOT EXISTS (
        SELECT 1 FROM submissions AS o
        WHERE o.student_id = s.student_id
          AND o.assignment_id = s.assignment_id
          AND o.id <> s.id
          AND {attempt_all_passed_sql("o")}
          -- Solved later than that, the student had already waited for nothing.
          AND o.finished_at <= s.hint_requested_at + make_interval(secs => %(timeout_s)s)
    )
"""  # noqa: S608 - constants only; values are bound parameters


@dataclass(frozen=True)
class HintService:
    """Hint requests nobody answered, and how long answered ones took (FR-66)."""

    unanswered_today: int
    unanswered_7d: int
    wait_median_s: float | None
    wait_p95_s: float | None


def get_hint_service(
    conn: psycopg.Connection, timezone: str, pending_timeout_s: int
) -> HintService:
    """Unanswered = asked for longer ago than the page waits, no hint row (not even a
    failed one), not being generated right now, and not made moot by another solving attempt that finished while the
    page still waited (FR-37, the same "solved" as the claim). Requests before D47 have no request time: never counted.
    The wait is request to the stored hint, over every hint that has a request time.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(HintService)) as cur:
        cur.execute(
            f"""
            SELECT
                (SELECT COUNT(*) FROM submissions AS s
                 WHERE s.hint_requested_at >= {DAY_START}
                   AND {_UNANSWERED}) AS unanswered_today,
                (SELECT COUNT(*) FROM submissions AS s
                 WHERE s.hint_requested_at >= NOW() - INTERVAL '7 days'
                   AND {_UNANSWERED}) AS unanswered_7d,
                w.median AS wait_median_s,
                w.p95 AS wait_p95_s
            FROM (
                SELECT
                    percentile_cont(0.5) WITHIN GROUP (ORDER BY secs)::float AS median,
                    percentile_cont(0.95) WITHIN GROUP (ORDER BY secs)::float AS p95
                FROM (
                    SELECT EXTRACT(EPOCH FROM h.created_at - s.hint_requested_at)
                           AS secs
                    FROM hints AS h
                    JOIN submissions AS s ON s.id = h.submission_id
                    WHERE s.hint_requested_at IS NOT NULL
                      AND h.created_at >= NOW() - INTERVAL '7 days'
                ) AS waits
            ) AS w
            """,  # noqa: S608 - constants only; values are bound parameters
            {"tz": timezone, "timeout_s": pending_timeout_s},
        )
        row = cur.fetchone()
    if row is None:  # unreachable: a SELECT without a grouped FROM returns one row
        raise RuntimeError("hint service query returned no row")
    return row


@dataclass(frozen=True)
class CheckTile:
    """Provera predaja (FR-111): is the queue moving?"""

    queued: int
    oldest_queued_s: float | None
    median_s_1h: float | None  # created -> finished, checks finished in the last hour
    since_last_finished_s: float | None


def get_check_tile(conn: psycopg.Connection) -> CheckTile:
    with conn.cursor(row_factory=psycopg.rows.class_row(CheckTile)) as cur:
        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'queued') AS queued,
                EXTRACT(EPOCH FROM NOW() - MIN(created_at) FILTER (
                    WHERE status = 'queued'
                ))::float AS oldest_queued_s,
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY EXTRACT(EPOCH FROM finished_at - created_at)
                ) FILTER (
                    WHERE status = 'done' AND finished_at > NOW() - INTERVAL '1 hour'
                )::float AS median_s_1h,
                EXTRACT(EPOCH FROM NOW() - MAX(finished_at) FILTER (
                    WHERE status = 'done'
                ))::float AS since_last_finished_s
            FROM submissions
            """
        )
        row = cur.fetchone()
    if row is None:  # unreachable: an aggregate query always returns one row
        raise RuntimeError("check tile query returned no row")
    return row


@dataclass(frozen=True)
class HintTile:
    """Saveti (FR-111): do requested hints arrive?"""

    unanswered_today: int
    oldest_unanswered_s: float | None
    wait_median_s: float | None  # request to stored hint, hints of today
    since_last_hint_s: float | None  # last hint a student could see
    stalled: int  # asked in the problem window, still nothing after the problem wait


def get_hint_tile(
    conn: psycopg.Connection,
    timezone: str,
    pending_timeout_s: int,
    problem_wait_s: int,
    problem_window_s: int,
) -> HintTile:
    """Unanswered is FR-66's rule (`_UNANSWERED`). `stalled` is the part of it that
    was asked recently enough to still matter: an old request from this morning does
    not mean hints are down now."""
    with conn.cursor(row_factory=psycopg.rows.class_row(HintTile)) as cur:
        cur.execute(
            f"""
            SELECT
                (SELECT COUNT(*) FROM submissions AS s
                 WHERE s.hint_requested_at >= {DAY_START}
                   AND {_UNANSWERED}) AS unanswered_today,
                (SELECT EXTRACT(EPOCH FROM NOW() - MIN(s.hint_requested_at))::float
                 FROM submissions AS s
                 WHERE s.hint_requested_at >= {DAY_START}
                   AND {_UNANSWERED}) AS oldest_unanswered_s,
                (SELECT percentile_cont(0.5) WITHIN GROUP (
                            ORDER BY EXTRACT(EPOCH FROM h.created_at
                                                        - s.hint_requested_at)
                        )::float
                 FROM hints AS h
                 JOIN submissions AS s ON s.id = h.submission_id
                 WHERE s.hint_requested_at IS NOT NULL
                   AND h.created_at >= {DAY_START}) AS wait_median_s,
                (SELECT EXTRACT(EPOCH FROM NOW() - MAX(created_at))::float
                 FROM hints
                 WHERE error_reason IS NULL AND leak_check_passed) AS since_last_hint_s,
                (SELECT COUNT(*) FROM submissions AS s
                 WHERE s.hint_requested_at
                           >= NOW() - make_interval(secs => %(window_s)s)
                   AND s.hint_requested_at
                           < NOW() - make_interval(secs => %(problem_s)s)
                   AND {_UNANSWERED}) AS stalled
            """,  # noqa: S608 - constants only; values are bound parameters
            {
                "tz": timezone,
                "timeout_s": pending_timeout_s,
                "problem_s": problem_wait_s,
                "window_s": problem_window_s,
            },
        )
        row = cur.fetchone()
    if row is None:  # unreachable: a SELECT without FROM returns one row
        raise RuntimeError("hint tile query returned no row")
    return row


@dataclass(frozen=True)
class TodayCounts:
    """Danas (FR-111). Everything counts submissions of active courses only, so the
    numbers beside each other describe the same population."""

    students: int
    students_in_courses: int
    submissions: int
    hints_shown: int
    courses: int
    active_courses: int


def get_today_counts(conn: psycopg.Connection, timezone: str) -> TodayCounts:
    with conn.cursor(row_factory=psycopg.rows.class_row(TodayCounts)) as cur:
        cur.execute(
            f"""
            WITH today AS (
                SELECT s.id, s.student_id, a.class_id
                FROM submissions AS s
                JOIN assignments AS a ON a.id = s.assignment_id
                JOIN classes AS c ON c.id = a.class_id
                WHERE c.active AND s.created_at >= {DAY_START}
            )
            SELECT
                (SELECT COUNT(DISTINCT student_id) FROM today) AS students,
                (SELECT COUNT(DISTINCT e.student_id)
                 FROM enrollments AS e JOIN classes AS c ON c.id = e.class_id
                 WHERE c.active) AS students_in_courses,
                (SELECT COUNT(*) FROM today) AS submissions,
                (SELECT COUNT(*) FROM hints AS h JOIN today AS t
                    ON t.id = h.submission_id
                 WHERE h.error_reason IS NULL AND h.leak_check_passed
                   AND h.created_at >= {DAY_START}) AS hints_shown,
                (SELECT COUNT(DISTINCT class_id) FROM today) AS courses,
                (SELECT COUNT(*) FROM classes WHERE active) AS active_courses
            """,  # noqa: S608 - constants only; values are bound parameters
            {"tz": timezone},
        )
        row = cur.fetchone()
    if row is None:  # unreachable: a SELECT without a grouped FROM returns one row
        raise RuntimeError("today counts query returned no row")
    return row


@dataclass(frozen=True)
class TeacherContribution:
    id: int
    name: str = field(repr=False)
    total: int
    recent: int
    for_not_helpful: int


def get_teacher_contributions(
    conn: psycopg.Connection, days: int
) -> list[TeacherContribution]:
    """Better hints (FR-64) per teacher, in total and in the last `days` days, and how
    many of the total were for a hint some student rated not helpful (FR-65).

    Every teacher is listed, with zeros if they wrote none. The window is rolling.
    EXISTS, not a join: several students may rate one hint.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(TeacherContribution)) as cur:
        cur.execute(
            """
            SELECT t.id, t.name,
                   COUNT(th.id) AS total,
                   COUNT(th.id) FILTER (
                       WHERE th.created_at >= NOW() - make_interval(days => %(days)s)
                   ) AS recent,
                   COUNT(th.id) FILTER (
                       WHERE EXISTS (
                           SELECT 1 FROM hint_ratings AS r
                           WHERE r.hint_id = th.hint_id AND r.rating = 'not_helpful'
                       )
                   ) AS for_not_helpful
            FROM teachers AS t
            LEFT JOIN teacher_hints AS th ON th.teacher_id = t.id
            GROUP BY t.id, t.name
            ORDER BY total DESC, lower(t.name), t.id
            """,
            {"days": days},
        )
        return cur.fetchall()


@dataclass(frozen=True)
class ErrorGroup:
    """Greške sistema (FR-111): identical errors (same place and reason) in one row.
    Only codes, times and counts: never anything a student wrote."""

    place: str  # "hint" or "check"
    reason: str
    first_at: datetime.datetime
    last_at: datetime.datetime
    count: int


# A failed check is stamped by finished_at (the moment it was given up), a failed hint by
# created_at. The teacher's own broken test file is not the system's error (FR-67).
_ERROR_EVENTS = """
    SELECT 'check' AS place, COALESCE(error_reason, '') AS reason,
           COALESCE(finished_at, created_at) AS at
    FROM submissions
    WHERE status = 'failed'
      AND error_reason IS DISTINCT FROM %(invalid_test_file)s
    UNION ALL
    SELECT 'hint', error_reason, created_at
    FROM hints
    WHERE error_reason IS NOT NULL
"""


def get_error_groups(conn: psycopg.Connection, days: int) -> list[ErrorGroup]:
    with conn.cursor(row_factory=psycopg.rows.class_row(ErrorGroup)) as cur:
        cur.execute(
            f"""
            SELECT place, reason,
                   MIN(at) AS first_at, MAX(at) AS last_at, COUNT(*) AS count
            FROM ({_ERROR_EVENTS}) AS e
            WHERE at > NOW() - make_interval(days => %(days)s)
            GROUP BY place, reason
            ORDER BY MAX(at) DESC, place, reason
            """,  # noqa: S608 - constants only; values are bound parameters
            {"days": days, "invalid_test_file": INVALID_TEST_FILE},
        )
        return cur.fetchall()


def get_error_times(
    conn: psycopg.Connection, place: str, days: int
) -> list[tuple[datetime.datetime, str]]:
    """(time, reason) of every error of one place in the window, newest first."""
    rows = conn.execute(
        f"""
        SELECT at, reason FROM ({_ERROR_EVENTS}) AS e
        WHERE place = %(place)s AND at > NOW() - make_interval(days => %(days)s)
        ORDER BY at DESC
        """,  # noqa: S608 - constants only; values are bound parameters
        {"place": place, "days": days, "invalid_test_file": INVALID_TEST_FILE},
    ).fetchall()
    return [(at, reason) for at, reason in rows]
