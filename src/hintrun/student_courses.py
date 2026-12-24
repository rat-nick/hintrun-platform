"""What a student sees of their own work on Moji predmeti and a predmet page (FR-108).

One query reads the student's own assignments with their own latest attempt; the rest is
plain functions over those rows, so the "Nastavi gde si stao" rule and the groups are
unit tested without a database. Nothing here reads another student's rows.
"""

import datetime
from dataclasses import dataclass

import psycopg

from hintrun.db import STUDENT_CAN_SEE, attempt_all_passed_sql
from hintrun.db_classes import ClassSummary

# "Nastavi" and the row's sub-line say "pre N min". Past this many minutes the unit
# changes, so "pre 4300 min" never appears.
_MINUTES_PER_HOUR = 60
_MINUTES_PER_DAY = 24 * 60


@dataclass(frozen=True)
class CourseAssignment:
    """One assignment of a class, with the logged-in student's own attempts at it."""

    id: int
    class_id: int
    title: str
    open: bool
    lesson_date: datetime.date | None
    created_at: datetime.datetime
    # How many attempts this student made; also the number of their latest one.
    attempts: int = 0
    latest_status: str | None = None
    latest_at: datetime.datetime | None = None
    latest_id: int | None = None
    # Counts of the latest attempt over all results, hidden cases included; None until
    # it has results.
    latest_passed: int | None = None
    latest_total: int | None = None
    # The number of the first attempt that passed every test, None if never solved.
    solved_attempt: int | None = None
    solved_total: int | None = None
    # When the student last saved a draft of their code (FR-110); None without one.
    draft_at: datetime.datetime | None = None

    @property
    def solved(self) -> bool:
        return self.solved_attempt is not None

    @property
    def draft_only(self) -> bool:
        """A draft and no submission: the row reads "Nacrt, nije predato"."""
        return self.draft_at is not None and self.latest_at is None

    @property
    def draft_is_newer(self) -> bool:
        return self.draft_at is not None and (
            self.latest_at is None or self.draft_at > self.latest_at
        )

    @property
    def last_work_at(self) -> datetime.datetime | None:
        """The newer of the latest submission and the draft."""
        moments = [m for m in (self.latest_at, self.draft_at) if m is not None]
        return max(moments) if moments else None


_ASSIGNMENTS_QUERY = f"""
    SELECT a.id, a.class_id, a.title, a.open, a.lesson_date, a.created_at,
           mine.attempts,
           l.status, l.created_at, l.id, l.passed, l.total,
           sv.number, sv.total, d.updated_at
    FROM assignments AS a
    JOIN classes AS c ON c.id = a.class_id
    JOIN enrollments AS e ON e.class_id = c.id AND e.student_id = %(student_id)s
    CROSS JOIN LATERAL (
        SELECT COUNT(*) AS attempts FROM submissions AS s
        WHERE s.assignment_id = a.id AND s.student_id = %(student_id)s
    ) AS mine
    LEFT JOIN LATERAL (
        SELECT s.id, s.status, s.created_at,
               COUNT(*) FILTER (WHERE t.outcome = 'passed') AS passed,
               COUNT(t.id) AS total
        FROM submissions AS s
        LEFT JOIN test_results AS t ON t.submission_id = s.id
        WHERE s.assignment_id = a.id AND s.student_id = %(student_id)s
        GROUP BY s.id
        ORDER BY s.created_at DESC, s.id DESC
        LIMIT 1
    ) AS l ON TRUE
    LEFT JOIN LATERAL (
        SELECT s.number, s.total FROM (
            SELECT s.id, s.status,
                   ROW_NUMBER() OVER (ORDER BY s.created_at, s.id) AS number,
                   (SELECT COUNT(*) FROM test_results AS t
                    WHERE t.submission_id = s.id) AS total
            FROM submissions AS s
            WHERE s.assignment_id = a.id AND s.student_id = %(student_id)s
        ) AS s
        WHERE {attempt_all_passed_sql("s")}
        ORDER BY s.number
        LIMIT 1
    ) AS sv ON TRUE
    LEFT JOIN code_drafts AS d
      ON d.assignment_id = a.id AND d.student_id = %(student_id)s
    WHERE {STUDENT_CAN_SEE}
      AND (%(class_id)s::bigint IS NULL OR a.class_id = %(class_id)s)
    ORDER BY a.class_id, a.id
"""  # noqa: S608 - constants only; values are bound parameters


def get_course_assignments(
    conn: psycopg.Connection, student_id: int, class_id: int | None = None
) -> list[CourseAssignment]:
    """The student's assignments in their active classes (one class if given), not
    archived, each with only this student's own attempts."""
    rows = conn.execute(
        _ASSIGNMENTS_QUERY, {"student_id": student_id, "class_id": class_id}
    ).fetchall()
    return [
        CourseAssignment(
            id=r[0],
            class_id=r[1],
            title=r[2],
            open=r[3],
            lesson_date=r[4],
            created_at=r[5],
            attempts=r[6],
            latest_status=r[7],
            latest_at=r[8],
            latest_id=r[9],
            latest_passed=r[10] if r[11] else None,
            latest_total=r[11] or None,
            solved_attempt=r[12],
            solved_total=r[13],
            draft_at=r[14],
        )
        for r in rows
    ]


def continue_assignment(rows: list[CourseAssignment]) -> CourseAssignment | None:
    """The open, unsolved assignment the student worked on last, by the newer of their
    latest submission and their saved draft, or None (the Nastavi card). Closed,
    archived (never loaded), solved and untouched assignments are skipped; ties go to
    the newest assignment."""
    best: tuple[datetime.datetime, int] | None = None
    chosen: CourseAssignment | None = None
    for r in rows:
        moment = r.last_work_at
        if not r.open or r.solved or moment is None:
            continue
        key = (moment, r.id)
        if best is None or key > best:
            best, chosen = key, r
    return chosen


def minutes_ago(moment: datetime.datetime, now: datetime.datetime) -> int:
    return max(0, int((now - moment).total_seconds() // 60))


def ago_parts(minutes: int) -> tuple[str, int]:
    """The unit and amount for "pre N min / h / d": ("min", 5), ("h", 3), ("d", 2)."""
    if minutes < _MINUTES_PER_HOUR:
        return "min", minutes
    if minutes < _MINUTES_PER_DAY:
        return "h", minutes // _MINUTES_PER_HOUR
    return "d", minutes // _MINUTES_PER_DAY


@dataclass(frozen=True)
class CourseProgress:
    solved: int
    total: int
    # Open assignments with today's lesson date that the student has not solved.
    unsolved_today: int


def course_progress(
    rows: list[CourseAssignment], today: datetime.date
) -> CourseProgress:
    return CourseProgress(
        solved=sum(1 for r in rows if r.solved),
        total=len(rows),
        unsolved_today=sum(
            1 for r in rows if r.open and not r.solved and r.lesson_date == today
        ),
    )


@dataclass(frozen=True)
class CourseGroups:
    today: list[CourseAssignment]
    earlier_unsolved: list[CourseAssignment]
    # Unsolved and closed: still visible and openable, but out of the way (ticket 183).
    closed_unsolved: list[CourseAssignment]
    solved_earlier: list[CourseAssignment]


def lesson_day(row: CourseAssignment, zone: datetime.tzinfo) -> datetime.date:
    """The day an assignment belongs to: its lesson date, else its creation day."""
    return row.lesson_date or row.created_at.astimezone(zone).date()


def group_assignments(
    rows: list[CourseAssignment], today: datetime.date, zone: datetime.tzinfo
) -> CourseGroups:
    """Danas (open, lesson date is today), Ranije, još nerešeno (open, newest lesson
    first), Zatvoreni (closed and unsolved, newest first) and Rešeni ranije (solved,
    open or closed). An assignment with no lesson date counts by its creation day."""
    solved = [r for r in rows if r.solved]
    unsolved_open = [r for r in rows if not r.solved and r.open]
    unsolved_closed = [r for r in rows if not r.solved and not r.open]
    today_rows = [r for r in rows if r.open and r.lesson_date == today]

    def newest_first(group: list[CourseAssignment]) -> list[CourseAssignment]:
        return sorted(group, key=lambda r: (lesson_day(r, zone), r.id), reverse=True)

    # A solved assignment dated today stays in Danas, as before; a closed one does not.
    today_ids = {r.id for r in today_rows}
    return CourseGroups(
        today=sorted(today_rows, key=lambda r: r.id),
        earlier_unsolved=newest_first(
            [r for r in unsolved_open if r.id not in today_ids]
        ),
        closed_unsolved=newest_first(unsolved_closed),
        solved_earlier=newest_first([r for r in solved if r.id not in today_ids]),
    )


@dataclass(frozen=True)
class CourseCard:
    """A predmet on Moji predmeti: the class and the student's own progress in it."""

    class_: ClassSummary
    progress: CourseProgress


@dataclass(frozen=True)
class NastaviCard:
    """The "Nastavi gde si stao" card: the assignment and the name of its predmet."""

    row: CourseAssignment
    class_name: str
