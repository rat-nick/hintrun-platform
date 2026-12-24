"""FR-104: what the class page's Napredak section shows, built once for the page and
for its refresh fragment, so the two never differ.

The cell meaning is `progress_state.cell_state` (ticket 134); this module only orders
and labels what the template draws.
"""

import datetime
import math
from dataclasses import dataclass

import psycopg

from hintrun.config import Settings, school_today
from hintrun.progress_state import CellState, EarlierSummary, ProgressRail
from hintrun.teacher_db import (
    ClassProgressCell,
    EnrolledStudent,
    get_class_live,
    get_class_progress,
    list_class_students,
    list_grid_assignments,
)

# The refresh choices in seconds; 0 is off. Remembered in a cookie per browser.
REFRESH_CHOICES = (10, 30, 60, 0)
REFRESH_COOKIE = "napredak_osvezavanje"
SORT_STUCK = "zapeli"
SOLVED_STATES = (CellState.SOLVED, CellState.SOLVED_HARD)


def refresh_choice(value: str | None, default: int) -> int:
    """A refresh interval from a cookie or query value, else the default."""
    if value is not None and value.isdigit() and int(value) in REFRESH_CHOICES:
        return int(value)
    return default


@dataclass(frozen=True)
class NapredakColumn:
    assignment_id: int
    title: str
    tests: int | None  # the most tests any attempt was checked against
    solved: int
    stuck: int


@dataclass(frozen=True)
class NapredakCell:
    state: CellState
    attempts: int
    best_passed: int | None
    total: int | None
    percent: int  # width of the test bar
    submission_id: int | None  # the latest submission (FR-89); None: nothing yet


@dataclass(frozen=True)
class NapredakRow:
    student: EnrolledStudent
    cells: list[NapredakCell]
    solved_today: int
    earlier: EarlierSummary


@dataclass(frozen=True)
class NapredakView:
    today: datetime.date
    columns: list[NapredakColumn]
    rows: list[NapredakRow]
    rail: ProgressRail
    stuck_names: dict[int, str]  # student id -> name, for the "Zapeli sada" list
    stuck_titles: dict[int, str]  # assignment id -> title
    stuck_first: bool
    earlier_count: int  # how many older assignments the Ranije column sums up
    stuck_minutes: dict[tuple[int, int], int]  # (student, assignment) -> minutes ago


# The Serbian Latin alphabet; dž, lj and nj are letters of their own.
_ALPHABET = [
    "a",
    "b",
    "c",
    "č",
    "ć",
    "d",
    "dž",
    "đ",
    "e",
    "f",
    "g",
    "h",
    "i",
    "j",
    "k",
    "l",
    "lj",
    "m",
    "n",
    "nj",
    "o",
    "p",
    "r",
    "s",
    "š",
    "t",
    "u",
    "v",
    "z",
    "ž",
]
_DIGRAPHS = ("dž", "lj", "nj")
_RANK = {letter: n for n, letter in enumerate(_ALPHABET)}


def alphabet_key(word: str) -> list[int]:
    """The word as letter ranks in the Serbian Latin alphabet. Unknown characters
    (digits, spaces, q, w, x, y) sort after the letters, by code point."""
    text = word.lower()
    ranks: list[int] = []
    position = 0
    while position < len(text):
        pair = text[position : position + 2]
        if pair in _DIGRAPHS:
            ranks.append(_RANK[pair])
            position += 2
            continue
        ranks.append(_RANK.get(text[position], len(_ALPHABET) + ord(text[position])))
        position += 1
    return ranks


def surname_key(name: str) -> tuple[list[int], list[int]]:
    """Names are "Given Surname": sort by the last word, then the whole name."""
    words = name.split()
    return (alphabet_key(words[-1] if words else ""), alphabet_key(name))


def _cell(c: ClassProgressCell | None) -> NapredakCell:
    if c is None:
        return NapredakCell(CellState.NOT_STARTED, 0, None, None, 0, None)
    state = c.state
    if state is CellState.NOT_STARTED:
        # Attempts exist but none has been checked yet (still queued).
        state = CellState.WORKING
    total = c.total
    if state in SOLVED_STATES:
        percent = 100
    elif total:
        percent = round(100 * (c.best_passed or 0) / total)
    else:
        percent = 0
    return NapredakCell(
        state, c.attempts, c.best_passed, total, percent, c.latest_submission_id
    )


def minutes_since(moment: datetime.datetime, now: datetime.datetime) -> int:
    return max(0, math.floor((now - moment).total_seconds() / 60))


def _stuck_attempts(row: NapredakRow) -> int:
    return max((c.attempts for c in row.cells if c.state is CellState.STUCK), default=0)


def build_napredak(
    conn: psycopg.Connection,
    settings: Settings,
    class_id: int,
    stuck_first: bool,
) -> NapredakView:
    today = school_today(settings)
    students = list_class_students(conn, class_id)
    titles = {a.id: a.title for a in list_grid_assignments(conn, class_id)}
    cells = get_class_progress(conn, class_id) if students else {}
    live = get_class_live(conn, class_id, today, cells)
    ids = live.today_assignment_ids
    columns = []
    for assignment_id in ids:
        column_cells = [cells.get((s.id, assignment_id)) for s in students]
        present = [c for c in column_cells if c is not None]
        columns.append(
            NapredakColumn(
                assignment_id,
                titles[assignment_id],
                max((c.total or 0 for c in present), default=0) or None,
                sum(1 for c in present if c.state in SOLVED_STATES),
                sum(1 for c in present if c.state is CellState.STUCK),
            )
        )
    rows = []
    for s in students:
        row_cells = [_cell(cells.get((s.id, a))) for a in ids]
        rows.append(
            NapredakRow(
                s,
                row_cells,
                sum(1 for c in row_cells if c.state in SOLVED_STATES),
                live.earlier[s.id],
            )
        )
    rows.sort(key=lambda r: surname_key(r.student.name))
    if stuck_first:
        # Stable sort: the most attempts on a stuck cell first, the rest by surname.
        rows.sort(key=lambda r: -_stuck_attempts(r))
    now = datetime.datetime.now(datetime.UTC)
    stuck_minutes = {
        (e.student_id, e.assignment_id): minutes_since(
            cells[(e.student_id, e.assignment_id)].last_at, now
        )
        for e in live.rail.stuck_list
    }
    return NapredakView(
        today=today,
        columns=columns,
        rows=rows,
        rail=live.rail,
        stuck_names={s.id: s.name for s in students},
        stuck_titles={a: titles[a] for a in ids},
        stuck_first=stuck_first,
        earlier_count=rows[0].earlier.of if rows else 0,
        stuck_minutes=stuck_minutes,
    )
