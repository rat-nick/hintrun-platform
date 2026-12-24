"""FR-104 (ticket 134): Ranije summary and the rail, from the database."""

import datetime

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import seed_submission, teacher_id_of
from test_class_progress_grid import add_assignment, add_student
from web_helpers import EMAIL, seed_class

from hintrun.progress_state import CellState
from hintrun.teacher_db import get_class_live, get_class_progress

TODAY = datetime.date(2026, 12, 18)
PASS = {"a": "passed", "b": "passed"}
ZERO = {"a": "failed", "b": "failed"}
CRASH = {"a": "error", "b": "error"}


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def set_date(db: psycopg.Connection, aid: int, d: datetime.date | None) -> None:
    db.execute("UPDATE assignments SET lesson_date = %s WHERE id = %s", (d, aid))
    db.commit()


def test_cell_state_from_the_database(db: psycopg.Connection, me: int) -> None:
    class_id = seed_class(db, teacher_id=me, code="CELL000001")
    a = add_assignment(db, class_id, "A")
    stuck = add_student(db, class_id, "s1", "Stuck")
    hard = add_student(db, class_id, "s2", "Hard")
    running = add_student(db, class_id, "s3", "Running")
    for _ in range(2):
        seed_submission(db, a, stuck, ZERO)
    seed_submission(db, a, stuck, CRASH)
    for _ in range(3):
        seed_submission(db, a, hard, ZERO)
    seed_submission(db, a, hard, PASS)
    seed_submission(db, a, running)  # queued: ignored
    cells = get_class_progress(db, class_id)
    assert cells[(stuck, a)].state is CellState.STUCK
    assert cells[(hard, a)].state is CellState.SOLVED_HARD
    assert cells[(running, a)].state is CellState.NOT_STARTED


def test_ranije_and_rail_for_a_class_of_28(db: psycopg.Connection, me: int) -> None:
    class_id = seed_class(db, teacher_id=me, code="LIVE000001")
    old = add_assignment(db, class_id, "Old")
    undated = add_assignment(db, class_id, "Undated")
    archived = add_assignment(db, class_id, "Arch", archived=True)
    today1 = add_assignment(db, class_id, "T1")
    today2 = add_assignment(db, class_id, "T2")
    future = add_assignment(db, class_id, "Future")
    set_date(db, old, TODAY - datetime.timedelta(days=7))
    set_date(db, archived, TODAY - datetime.timedelta(days=7))
    set_date(db, today1, TODAY)
    set_date(db, today2, TODAY)
    set_date(db, future, TODAY + datetime.timedelta(days=7))
    students = [add_student(db, class_id, f"u{i:02d}", f"N{i}") for i in range(28)]
    stuck, done, idle = students[0], students[1], students[2]
    for _ in range(3):
        seed_submission(db, today1, stuck, ZERO)
    for aid in (today1, today2, old):
        seed_submission(db, aid, done, PASS)
    seed_submission(db, archived, done, PASS)
    seed_submission(db, undated, done, ZERO)
    cells = get_class_progress(db, class_id)
    live = get_class_live(db, class_id, TODAY, cells)
    assert live.today_assignment_ids == (today1, today2)
    assert (live.earlier[done].solved, live.earlier[done].of) == (1, 2)
    assert (live.earlier[idle].solved, live.earlier[idle].of) == (0, 2)
    assert live.rail.stuck_now == (stuck,)
    assert live.rail.solved_all == (done,)
    assert len(live.rail.nothing_yet) == 26
    assert idle in live.rail.nothing_yet
    entry = live.rail.stuck_list[0]
    assert (entry.student_id, entry.assignment_id, entry.attempts) == (
        stuck,
        today1,
        3,
    )
    assert (entry.best_passed, entry.total) == (0, 2)
