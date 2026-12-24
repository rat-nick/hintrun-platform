"""FR-106: the course's Predaje tab, every submission to the course's assignments,
newest first.

Which submissions belong to a course is decided by the course's assignments, never by
student membership: a student in two teachers' courses shows only what they handed in
to this course's assignments. Paging is by keyset on (created_at, id), so a submission
that arrives after page 1 neither shifts page 2 nor shows up twice.

Zapeo and the attempt number use the rules of the Napredak grid (`cell_state`,
`ALL_PASSED`, the attempt numbering of `attempts_cte`); nothing is counted a second time
here.
"""

import datetime
from collections.abc import Sequence
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql

from hintrun.napredak import minutes_since
from hintrun.progress_state import CellState, CheckedAttempt, cell_state
from hintrun.teacher_db import ALL_PASSED
from hintrun.texts import tr

PAGE_SIZE = 50

# Test outcomes that make a submission an error rather than a wrong answer, most
# telling first: the row names the first one a submission has. Greške filters on them.
ERROR_OUTCOMES = ("compile_error", "tle", "error", "mle", "ole")

OUTCOME_FILTERS = ("resene", "neresene", "greske")

_WEEKDAYS = (
    "ponedeljak",
    "utorak",
    "sreda",
    "četvrtak",
    "petak",
    "subota",
    "nedelja",
)


def weekday_name(day: datetime.date) -> str:
    """The weekday of `day` in the page language (for the "Danas, petak 18. 12." heads)."""
    return tr(_WEEKDAYS[day.weekday()])


@dataclass(frozen=True)
class CourseAssignment:
    id: int
    title: str


def list_course_assignments(
    conn: psycopg.Connection, class_id: int
) -> list[CourseAssignment]:
    """Every assignment of the course, archived ones too: their submissions are still
    in the list. Oldest first."""
    with conn.cursor(row_factory=psycopg.rows.class_row(CourseAssignment)) as cur:
        cur.execute(
            "SELECT id, title FROM assignments WHERE class_id = %s "
            "ORDER BY created_at, id",
            (class_id,),
        )
        return cur.fetchall()


@dataclass(frozen=True)
class Keyset:
    """The last row of the previous page: the next page is strictly older than it."""

    created_at: datetime.datetime
    id: int


def parse_keyset(value: str | None) -> Keyset | None:
    """`<iso time with zone>,<id>`; raises ValueError for anything else, so the route
    answers 400 instead of failing in the database."""
    if value is None or value == "":
        return None
    moment, _, raw_id = value.rpartition(",")
    created_at = datetime.datetime.fromisoformat(moment)
    if created_at.tzinfo is None or not raw_id.isdigit() or int(raw_id) > 2**62:
        raise ValueError("bad keyset")
    return Keyset(created_at, int(raw_id))


def keyset_text(row_time: datetime.datetime, row_id: int) -> str:
    return f"{row_time.isoformat()},{row_id}"


@dataclass(frozen=True)
class PredajeFilters:
    assignment_id: int | None = None
    outcome: str | None = None  # one of OUTCOME_FILTERS
    student_id: int | None = None

    def is_set(self) -> bool:
        return bool(self.assignment_id or self.outcome or self.student_id)

    def as_args(self) -> dict[str, object]:
        """The filters as query arguments, for links that keep them."""
        args: dict[str, object] = {}
        if self.assignment_id:
            args["zadatak"] = self.assignment_id
        if self.outcome:
            args["ishod"] = self.outcome
        if self.student_id:
            args["ucenik"] = self.student_id
        return args


def _conditions(
    filters: PredajeFilters, keyset: Keyset | None
) -> tuple[sql.Composable, dict[str, object]]:
    """Extra conditions on a submission aliased `a`, each with a bound value."""
    parts: list[sql.Composable] = []
    values: dict[str, object] = {}
    if filters.outcome == "resene":
        parts.append(ALL_PASSED)
    elif filters.outcome == "neresene":
        parts.append(
            sql.SQL("(a.status = 'done' AND NOT ({solved}))").format(solved=ALL_PASSED)
        )
    elif filters.outcome == "greske":
        parts.append(
            sql.SQL(
                "EXISTS (SELECT 1 FROM test_results AS t WHERE t.submission_id = a.id "
                "AND t.outcome = ANY(%(error_outcomes)s))"
            )
        )
        values["error_outcomes"] = list(ERROR_OUTCOMES)
    if filters.student_id:
        parts.append(sql.SQL("a.student_id = %(student_id)s"))
        values["student_id"] = filters.student_id
    if keyset is not None:
        parts.append(sql.SQL("(a.created_at, a.id) < (%(key_time)s, %(key_id)s)"))
        values["key_time"] = keyset.created_at
        values["key_id"] = keyset.id
    text = sql.SQL("").join(sql.SQL(" AND ") + p for p in parts)
    return text, values


def _page_query(
    filters: PredajeFilters, keyset: Keyset | None
) -> tuple[sql.Composed, dict[str, object]]:
    """The newest PAGE_SIZE + 1 submissions of the course. The extra row says whether
    there is a next page. Served by idx_submissions_assignment_created_id: one ordered
    index scan per assignment, merged by the outer ORDER BY (ticket 137's notes)."""
    extra, values = _conditions(filters, keyset)
    values["limit"] = PAGE_SIZE + 1
    if filters.assignment_id:
        values["assignment_id"] = filters.assignment_id
        query = sql.SQL(
            """
            SELECT a.id, a.student_id, a.assignment_id, a.created_at, a.status
            FROM submissions AS a
            WHERE a.assignment_id = %(assignment_id)s{extra}
            ORDER BY a.created_at DESC, a.id DESC
            LIMIT %(limit)s
            """
        ).format(extra=extra)
        return query, values
    query = sql.SQL(
        """
        SELECT s.id, s.student_id, s.assignment_id, s.created_at, s.status
        FROM assignments AS x
        CROSS JOIN LATERAL (
            SELECT a.id, a.student_id, a.assignment_id, a.created_at, a.status
            FROM submissions AS a
            WHERE a.assignment_id = x.id{extra}
            ORDER BY a.created_at DESC, a.id DESC
            LIMIT %(limit)s
        ) AS s
        WHERE x.class_id = ANY(%(class_ids)s)
        ORDER BY s.created_at DESC, s.id DESC
        LIMIT %(limit)s
        """
    ).format(extra=extra)
    return query, values


@dataclass(frozen=True)
class _Attempt:
    id: int
    student_id: int
    assignment_id: int
    created_at: datetime.datetime
    status: str
    number: int
    passed: int
    total: int
    solved: bool
    outcomes: list[str]
    asked_hint: bool


def _attempts_of_pairs(
    conn: psycopg.Connection,
    pairs: set[tuple[int, int]],
    page_ids: list[int],
    newest: Keyset,
) -> dict[tuple[int, int], list[_Attempt]]:
    """The attempts of exactly these (student, assignment) pairs up to the page's newest
    row, oldest first, numbered the way `attempts_cte` numbers them. Later attempts
    cannot change a row, so they are not read. Test results are aggregated only where
    needed: passed and solved for checked attempts (the Zapeo and first-solved rules),
    total and outcomes for the page's own rows."""
    ordered = sorted(pairs)
    query = sql.SQL(
        """
        WITH h AS (
            SELECT s.id, s.student_id, s.assignment_id, s.created_at, s.status,
                s.hint_requested_at,
                ROW_NUMBER() OVER (
                    PARTITION BY s.assignment_id, s.student_id ORDER BY s.created_at, s.id
                ) AS number
            FROM unnest(%(students)s::bigint[], %(assignments)s::bigint[])
                AS p(student_id, assignment_id)
            JOIN submissions AS s
              ON s.assignment_id = p.assignment_id AND s.student_id = p.student_id
            WHERE (s.created_at, s.id) <= (%(newest_time)s, %(newest_id)s)
        )
        SELECT a.id, a.student_id, a.assignment_id, a.created_at, a.status, a.number,
            CASE WHEN a.status = 'done' THEN
                (SELECT COUNT(*) FROM test_results AS t
                 WHERE t.submission_id = a.id AND t.outcome = 'passed')
            ELSE 0 END AS passed,
            CASE WHEN a.id = ANY(%(page_ids)s) THEN
                (SELECT COUNT(*) FROM test_results AS t WHERE t.submission_id = a.id)
            ELSE 0 END AS total,
            (a.status = 'done' AND ({solved})) AS solved,
            CASE WHEN a.id = ANY(%(page_ids)s) THEN
                ARRAY(SELECT DISTINCT t.outcome FROM test_results AS t
                      WHERE t.submission_id = a.id)
            ELSE ARRAY[]::text[] END AS outcomes,
            a.hint_requested_at IS NOT NULL AS asked_hint
        FROM h AS a
        ORDER BY a.created_at, a.id
        """
    ).format(solved=ALL_PASSED)
    out: dict[tuple[int, int], list[_Attempt]] = {}
    with conn.cursor(row_factory=psycopg.rows.tuple_row) as cur:
        cur.execute(
            query,
            {
                "students": [s for s, _ in ordered],
                "assignments": [a for _, a in ordered],
                "newest_time": newest.created_at,
                "newest_id": newest.id,
                "page_ids": page_ids,
            },
        )
        for row in cur.fetchall():
            attempt = _Attempt(*row)
            key = (attempt.student_id, attempt.assignment_id)
            out.setdefault(key, []).append(attempt)
    return out


@dataclass(frozen=True)
class PredajaRow:
    id: int
    time_text: str
    minutes_ago: int | None  # only for today's rows
    student_name: str
    assignment_title: str
    course_name: str  # the course a row belongs to, shown under the student on Kursevi
    number: int
    status: str
    passed: int
    total: int
    solved: bool
    error_outcome: str | None
    first_solved: bool
    stuck: bool
    asked_hint: bool


@dataclass(frozen=True)
class DayGroup:
    label: str
    rows: list[PredajaRow]


@dataclass(frozen=True)
class PredajePage:
    groups: list[DayGroup]
    shown: int  # matching submissions up to the end of this page
    total: int  # matching submissions in the course
    next_key: str | None  # keyset for "Prikaži starije", None on the last page
    newest_key: str | None = None  # the first page's newest row, carried by the link


def _error_outcome(outcomes: list[str]) -> str | None:
    return next((o for o in ERROR_OUTCOMES if o in outcomes), None)


def _checked(attempts: list[_Attempt]) -> list[CheckedAttempt]:
    return [CheckedAttempt(a.passed, a.solved) for a in attempts if a.status == "done"]


def _is_stuck(history: list[_Attempt]) -> bool:
    return cell_state(_checked(history)) == CellState.STUCK


def _row(
    attempt: _Attempt,
    history: list[_Attempt],
    names: tuple[str, str, str],
    now: datetime.datetime,
    zone: ZoneInfo,
    today: datetime.date,
) -> PredajaRow:
    """`history` is the pair's attempts up to and including this one, oldest first, so a
    later attempt cannot change what this row says."""
    local = attempt.created_at.astimezone(zone)
    student_name, title, course_name = names
    solved_before = any(a.solved for a in history[:-1])
    return PredajaRow(
        id=attempt.id,
        time_text=local.strftime("%H:%M"),
        minutes_ago=minutes_since(attempt.created_at, now)
        if local.date() == today
        else None,
        student_name=student_name,
        assignment_title=title,
        course_name=course_name,
        number=attempt.number,
        status=attempt.status,
        passed=attempt.passed,
        total=attempt.total,
        solved=attempt.solved,
        error_outcome=_error_outcome(attempt.outcomes),
        first_solved=attempt.solved and not solved_before,
        stuck=attempt.status == "done" and _is_stuck(history),
        asked_hint=attempt.asked_hint,
    )


def day_label(day: datetime.date, today: datetime.date) -> str:
    when = f"{weekday_name(day)} {day.day}. {day.month}."
    if day == today:
        return tr("Danas, %(when)s", when=when)
    if day == today - datetime.timedelta(days=1):
        return tr("Juče, %(when)s", when=when)
    return when


def list_predaje(
    conn: psycopg.Connection,
    class_ids: Sequence[int],
    filters: PredajeFilters,
    keyset: Keyset | None,
    newest: Keyset | None,
    zone: ZoneInfo,
    titles: dict[int, tuple[str, str]],
) -> PredajePage:
    """One page of the submissions to the assignments of these courses (one course on
    its Predaje tab, all of a teacher's on Kursevi). The caller has checked access to
    the classes and that `filters.assignment_id`, if set, belongs to them. `newest` is
    the newest row the teacher saw on page 1 (`od`): the counts ignore rows that arrived
    after it. `titles` maps the assignment ids to (title, course name)."""
    class_ids = list(class_ids)
    query, values = _page_query(filters, keyset)
    values["class_ids"] = class_ids
    with conn.cursor() as cur:
        cur.execute(query, values)
        found = cur.fetchall()
    has_more = len(found) > PAGE_SIZE
    found = found[:PAGE_SIZE]
    if not found:
        return PredajePage(
            [], 0, _count(conn, class_ids, filters, newest, None)[0], None
        )

    if newest is None:
        newest = Keyset(found[0][3], found[0][0])
    pairs = {(r[1], r[2]) for r in found}
    attempts = _attempts_of_pairs(conn, pairs, [r[0] for r in found], newest)
    student_names = _student_names(conn, {s for s, _ in pairs})
    now = datetime.datetime.now(datetime.UTC)
    today = now.astimezone(zone).date()
    rows_by_day: dict[datetime.date, list[PredajaRow]] = {}
    for submission_id, student_id, assignment_id, created_at, _status in found:
        history = attempts[(student_id, assignment_id)]
        index = next(i for i, a in enumerate(history) if a.id == submission_id)
        title, course_name = titles[assignment_id]
        names = (student_names[student_id], title, course_name)
        row = _row(history[index], history[: index + 1], names, now, zone, today)
        day = created_at.astimezone(zone).date()
        rows_by_day.setdefault(day, []).append(row)
    groups = [DayGroup(day_label(d, today), rows) for d, rows in rows_by_day.items()]
    last = found[-1]
    total, shown = _count(conn, class_ids, filters, newest, Keyset(last[3], last[0]))
    next_key = keyset_text(last[3], last[0]) if has_more else None
    return PredajePage(
        groups, shown, total, next_key, keyset_text(newest.created_at, newest.id)
    )


def _student_names(conn: psycopg.Connection, ids: set[int]) -> dict[int, str]:
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM students WHERE id = ANY(%s)", (sorted(ids),))
        return {r[0]: r[1] for r in cur.fetchall()}


def _count(
    conn: psycopg.Connection,
    class_ids: Sequence[int],
    filters: PredajeFilters,
    newest: Keyset | None,
    up_to: Keyset | None,
) -> tuple[int, int]:
    """(matching rows in the courses at or older than `newest`, of those the ones at or
    newer than `up_to`)."""
    extra, values = _conditions(filters, None)
    if newest is not None:
        extra = sql.SQL(
            "{} AND (a.created_at, a.id) <= (%(od_time)s, %(od_id)s)"
        ).format(extra)
        values["od_time"] = newest.created_at
        values["od_id"] = newest.id
    values["class_ids"] = list(class_ids)
    values["assignment_id"] = filters.assignment_id
    values["up_time"] = up_to.created_at if up_to else None
    values["up_id"] = up_to.id if up_to else None
    query = sql.SQL(
        """
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE (a.created_at, a.id) >= (%(up_time)s::timestamptz, %(up_id)s::bigint))
        FROM submissions AS a
        WHERE a.assignment_id IN (
            SELECT id FROM assignments
            WHERE class_id = ANY(%(class_ids)s)
              AND (%(assignment_id)s::bigint IS NULL OR id = %(assignment_id)s)
        ){extra}
        """
    ).format(extra=extra)
    with conn.cursor() as cur:
        cur.execute(query, values)
        ((total, shown),) = cur.fetchall()
    return int(total), int(shown)
