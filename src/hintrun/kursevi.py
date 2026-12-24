"""FR-106: what the teacher's Kursevi page says about each course, and the lists its
combined "Poslednje predaje" needs (all of the teacher's courses at once).

The numbers use the rules of the Napredak grid: "zapelo" is the length of its "Zapeli
sada" list, so the two pages never disagree.
"""

import datetime
from collections.abc import Sequence
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import psycopg

from hintrun.napredak import minutes_since
from hintrun.teacher_db import get_class_live, get_class_progress


@dataclass(frozen=True)
class CourseActivity:
    today_count: int  # submissions since the school's midnight
    last_at: datetime.datetime | None  # the newest submission ever
    stuck_now: int  # students on the course's "Zapeli sada" list


@dataclass(frozen=True)
class StudentOption:
    id: int
    name: str


def assignment_titles(
    conn: psycopg.Connection, class_ids: Sequence[int]
) -> dict[int, tuple[str, str]]:
    """Assignment id to (title, course name), archived assignments included: their
    submissions are still in the list."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT a.id, a.title, c.name FROM assignments AS a "
            "JOIN classes AS c ON c.id = a.class_id WHERE c.id = ANY(%s)",
            (list(class_ids),),
        )
        return {int(row[0]): (row[1], row[2]) for row in cur.fetchall()}


def students_of_courses(
    conn: psycopg.Connection, class_ids: Sequence[int]
) -> list[StudentOption]:
    """Every student enrolled in any of the courses, once, by name."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT s.id, s.name FROM students AS s "
            "JOIN enrollments AS e ON e.student_id = s.id "
            "WHERE e.class_id = ANY(%s) ORDER BY s.name, s.id",
            (list(class_ids),),
        )
        return [StudentOption(int(row[0]), row[1]) for row in cur.fetchall()]


def course_activity(
    conn: psycopg.Connection, class_id: int, today: datetime.date, zone: ZoneInfo
) -> CourseActivity:
    midnight = datetime.datetime.combine(today, datetime.time.min, tzinfo=zone)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FILTER (WHERE s.created_at >= %s), MAX(s.created_at) "
            "FROM submissions AS s JOIN assignments AS a ON a.id = s.assignment_id "
            "WHERE a.class_id = %s",
            (midnight, class_id),
        )
        row = cur.fetchone()
    if row is None:  # an aggregate query always returns one row
        raise RuntimeError("no activity row")
    cells = get_class_progress(conn, class_id)
    live = get_class_live(conn, class_id, today, cells)
    return CourseActivity(int(row[0]), row[1], len(live.rail.stuck_list))


def last_seen_text(
    last_at: datetime.datetime | None,
    now: datetime.datetime,
    zone: ZoneInfo,
) -> tuple[str, int | str | None]:
    """How the course's list says when the last submission came, as a kind and its
    value, for the template to word: ("none", None), ("minutes", n) for under an hour,
    ("hours", n) for the rest of today, ("yesterday", "21:15") or ("date", "15. 12.")."""
    if last_at is None:
        return ("none", None)
    local = last_at.astimezone(zone)
    today = now.astimezone(zone).date()
    if local.date() == today:
        minutes = minutes_since(last_at, now)
        if minutes < 60:
            return ("minutes", minutes)
        return ("hours", minutes // 60)
    if local.date() == today - datetime.timedelta(days=1):
        return ("yesterday", local.strftime("%H:%M"))
    return ("date", f"{local.day}. {local.month}.")
