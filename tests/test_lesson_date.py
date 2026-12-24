"""FR-103 (ticket 133): each assignment has a lesson date ("Datum časa"). The migration
backfills it, the first opening for students sets it, the teacher can change or clear it
on the form, and a copy starts without one."""

import datetime
import logging

import psycopg
import pytest
from flask.testing import FlaskClient
from fresh_db import DOWN_MARKER, MIGRATIONS_DIR, read_up_sql
from staff_helpers import (
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from step_helpers import step_url
from test_teacher_routes import assignment_form
from web_helpers import EMAIL, post_form, seed_class, seed_teacher

from hintrun.config import load_settings, school_today
from hintrun.db_assignments import set_assignment_open
from hintrun.teacher_db import SavedEdit, copy_assignment, update_assignment

MIGRATION = MIGRATIONS_DIR / "20261218130000_add_assignment_lesson_date.sql"
DAY = datetime.date(2026, 12, 18)
EARLIER = datetime.date(2026, 11, 2)
DATE_INPUT = 'type="date" name="lesson_date"'


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def lesson_date(db: psycopg.Connection, assignment_id: int) -> datetime.date | None:
    row = db.execute(
        "SELECT lesson_date FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    db.commit()
    assert row is not None
    return row[0]  # type: ignore[no-any-return]


def set_lesson_date(
    db: psycopg.Connection, assignment_id: int, day: datetime.date | None
) -> None:
    db.execute(
        "UPDATE assignments SET lesson_date = %s WHERE id = %s", (day, assignment_id)
    )
    db.commit()


def set_open(db: psycopg.Connection, assignment_id: int, is_open: bool) -> None:
    db.execute(
        "UPDATE assignments SET open = %s WHERE id = %s", (is_open, assignment_id)
    )
    db.commit()


def page(client: FlaskClient, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def logged_fields(
    caplog: pytest.LogCaptureFixture, event: str
) -> list[dict[str, object]]:
    return [
        r.fields  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == event
    ]


# --- the migration ----------------------------------------------------------------------


def _insert_id(conn: psycopg.Connection, query: str, *params: object) -> int:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return int(row[0])


def _old_assignment(
    conn: psycopg.Connection, class_id: int, is_open: bool, created_at: str
) -> int:
    return _insert_id(
        conn,
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb, open, created_at) "
        "VALUES (%s, 'Zbir', 'Saberi.', 'cases: []', 1000, 64, %s, %s) RETURNING id",
        class_id,
        is_open,
        created_at,
    )


def _old_submission(
    conn: psycopg.Connection, assignment_id: int, student_id: int, created_at: str
) -> None:
    conn.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, created_at) "
        "VALUES (%s, %s, 'print(1)', %s)",
        (assignment_id, student_id, created_at),
    )


def _column_exists(conn: psycopg.Connection) -> bool:
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'assignments' AND column_name = 'lesson_date')"
    ).fetchone()
    assert row is not None
    return bool(row[0])


def test_the_migration_backfills_opened_assignments_and_rolls_back(
    conn: psycopg.Connection,
) -> None:
    # Inside the test's transaction, which is rolled back: DDL is transactional.
    conn.execute(MIGRATION.read_text().split(DOWN_MARKER, 1)[1])
    assert _column_exists(conn) is False
    teacher = _insert_id(
        conn,
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES ('m@example.com', 'M', 'x') RETURNING id",
    )
    class_id = _insert_id(
        conn,
        "INSERT INTO classes (teacher_id, name, class_code) "
        "VALUES (%s, 'Stari', 'OLDCLASS01') RETURNING id",
        teacher,
    )
    student = _insert_id(
        conn,
        "INSERT INTO students (username, name, password_hash) "
        "VALUES ('old-student', 'S', 'x') RETURNING id",
    )
    # 23:30 UTC on 3 November is already 4 November in Belgrade: the school's day counts.
    open_with = _old_assignment(conn, class_id, True, "2026-10-01 08:00+00")
    _old_submission(conn, open_with, student, "2026-11-05 09:00+00")
    _old_submission(conn, open_with, student, "2026-11-03 23:30+00")
    open_without = _old_assignment(conn, class_id, True, "2026-10-01 22:30+00")
    closed_with = _old_assignment(conn, class_id, False, "2026-09-01 08:00+00")
    _old_submission(conn, closed_with, student, "2026-09-10 10:00+00")
    never_opened = _old_assignment(conn, class_id, False, "2026-09-01 08:00+00")

    conn.execute(read_up_sql(MIGRATION))

    def stored(assignment_id: int) -> object:
        row = conn.execute(
            "SELECT lesson_date FROM assignments WHERE id = %s", (assignment_id,)
        ).fetchone()
        assert row is not None
        return row[0]

    assert stored(open_with) == datetime.date(2026, 11, 4)
    assert stored(open_without) == datetime.date(2026, 10, 2)
    assert stored(closed_with) == datetime.date(2026, 9, 10)
    assert stored(never_opened) is None

    conn.execute(MIGRATION.read_text().split(DOWN_MARKER, 1)[1])
    assert _column_exists(conn) is False
    conn.execute(read_up_sql(MIGRATION))
    assert _column_exists(conn) is True


def test_the_backfill_counts_days_in_the_configured_school_timezone() -> None:
    # A migration cannot read config.toml, so it names the zone; this keeps them equal.
    zone = load_settings().llm.budget_timezone
    assert f"AT TIME ZONE '{zone}'" in read_up_sql(MIGRATION)


# --- set on the first opening -----------------------------------------------------------


def test_opening_sets_an_empty_date_and_reopening_keeps_it(
    db: psycopg.Connection,
) -> None:
    class_id = seed_class(db, seed_teacher(db))
    assignment_id = seed_assignment(db, class_id)
    set_open(db, assignment_id, False)

    set_assignment_open(db, assignment_id, False, DAY)  # closing sets nothing
    closed = lesson_date(db, assignment_id)
    set_assignment_open(db, assignment_id, True, EARLIER)
    first = lesson_date(db, assignment_id)
    set_assignment_open(db, assignment_id, False, DAY)
    set_assignment_open(db, assignment_id, True, DAY)
    reopened = lesson_date(db, assignment_id)

    assert (closed, first, reopened) == (None, EARLIER, EARLIER)


def test_a_date_the_teacher_set_before_opening_is_kept(db: psycopg.Connection) -> None:
    class_id = seed_class(db, seed_teacher(db))
    assignment_id = seed_assignment(db, class_id)
    set_open(db, assignment_id, False)
    set_lesson_date(db, assignment_id, EARLIER)

    set_assignment_open(db, assignment_id, True, DAY)

    assert lesson_date(db, assignment_id) == EARLIER


def test_opening_an_open_assignment_without_a_date_gives_it_one(
    db: psycopg.Connection,
) -> None:
    # An open assignment with no date would never get one otherwise.
    class_id = seed_class(db, seed_teacher(db))
    assignment_id = seed_assignment(db, class_id)  # open, no date

    set_assignment_open(db, assignment_id, True, DAY)

    assert lesson_date(db, assignment_id) == DAY


def _save_edit(
    db: psycopg.Connection, assignment_id: int, day: datetime.date | None
) -> SavedEdit | None:
    saved = update_assignment(
        db,
        assignment_id,
        title="Zbir",
        description="Saberi.",
        reference_solution=None,
        time_limit_ms=1000,
        memory_limit_mb=128,
        test_file=None,
        editor_completion=True,
        hints_enabled=True,
        lesson_date=day,
    )
    db.commit()
    return saved


def test_an_edit_racing_a_first_opening_keeps_the_date_it_set(
    db: psycopg.Connection,
) -> None:
    # The route saw the assignment closed and without a date, so it let the empty
    # field through; another tab opened it before the save took the row lock.
    class_id = seed_class(db, seed_teacher(db))
    assignment_id = seed_assignment(db, class_id)
    set_open(db, assignment_id, False)
    set_assignment_open(db, assignment_id, True, DAY)  # the other tab
    db.commit()

    saved = _save_edit(db, assignment_id, None)

    assert saved is not None
    assert lesson_date(db, assignment_id) == DAY
    # The log compares what was under the lock, so nothing changed.
    assert (saved.previous_lesson_date, saved.lesson_date) == (DAY, DAY)


def test_a_closed_assignment_loses_its_date_when_cleared(
    db: psycopg.Connection,
) -> None:
    class_id = seed_class(db, seed_teacher(db))
    assignment_id = seed_assignment(db, class_id)
    set_open(db, assignment_id, False)
    set_lesson_date(db, assignment_id, EARLIER)

    saved = _save_edit(db, assignment_id, None)

    assert saved is not None
    assert (saved.previous_lesson_date, saved.lesson_date) == (EARLIER, None)
    assert lesson_date(db, assignment_id) is None


def test_the_open_button_sets_today_in_the_school_timezone(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    set_open(db, assignment_id, False)
    settings = load_settings()

    before = school_today(settings)
    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/open", {"open": "1"}
    )
    after = school_today(settings)

    assert response.status_code == 303
    # Either side of midnight, it is the school's day the request ran on.
    assert lesson_date(db, assignment_id) in {before, after}


def _in_zone(zone: str) -> datetime.date:
    settings = load_settings()
    llm = settings.llm.model_copy(update={"budget_timezone": zone})
    return school_today(settings.model_copy(update={"llm": llm}))


def test_school_today_is_the_date_in_the_configured_zone() -> None:
    # 25 hours apart, so the two dates always differ, whatever the time of day.
    east = _in_zone("Pacific/Kiritimati")  # UTC+14
    west = _in_zone("Pacific/Pago_Pago")  # UTC-11

    assert (east - west).days in {1, 2}


# --- the form ---------------------------------------------------------------------------


def test_the_new_form_has_an_empty_date_field_and_saving_stores_a_date(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    url = f"/teacher/class/{class_id}/assignments/new"

    body = page(logged_in_teacher, url)
    with caplog.at_level(logging.INFO):
        without = post_form(logged_in_teacher, url, assignment_form())
        with_date = post_form(
            logged_in_teacher, url, assignment_form(lesson_date="2026-12-21")
        )
    rows = db.execute("SELECT lesson_date FROM assignments ORDER BY id").fetchall()

    assert "Datum časa" in body and f'{DATE_INPUT} value=""' in body
    assert (without.status_code, with_date.status_code) == (303, 303)
    assert rows == [(None,), (datetime.date(2026, 12, 21),)]
    assert [f["lesson_date"] for f in logged_fields(caplog, "assignment_created")] == [
        None,
        "2026-12-21",
    ]


def test_a_web_assignment_stores_the_date_from_step_one(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "WEBCLASS01", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        {
            "step": "tekst",
            "title": "Veb",
            "kind": "http",
            "lesson_date": "2026-12-22",
            "go": "tekst",
        },
    )

    assert response.status_code == 303
    row = db.execute("SELECT lesson_date FROM assignments").fetchone()
    assert row == (datetime.date(2026, 12, 22),)
    page_text = page(logged_in_teacher, response.location)
    assert f'{DATE_INPUT} value="2026-12-22"' in page_text


def test_the_teacher_can_change_and_clear_the_date_after_submissions(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student_id)
    set_open(db, assignment_id, False)  # an open one cannot lose its date (below)
    set_lesson_date(db, assignment_id, EARLIER)
    url = f"/teacher/assignment/{assignment_id}/edit"

    before = page(logged_in_teacher, step_url(assignment_id, "tekst"))
    with caplog.at_level(logging.INFO):
        changed = post_form(
            logged_in_teacher, url, assignment_form(lesson_date=" 2026-12-21 ")
        )
        after_change = lesson_date(db, assignment_id)
        cleared = post_form(logged_in_teacher, url, assignment_form(lesson_date=""))
        after_clear = lesson_date(db, assignment_id)

    assert f'{DATE_INPUT} value="2026-11-02"' in before
    assert (changed.status_code, after_change) == (303, datetime.date(2026, 12, 21))
    assert (cleared.status_code, after_clear) == (303, None)
    edits = logged_fields(caplog, "assignment_edited")
    assert [(f["assignment_id"], f["lesson_date_changed"]) for f in edits] == [
        (assignment_id, True),
        (assignment_id, True),
    ]
    assert [f["lesson_date"] for f in edits] == ["2026-12-21", None]


def test_an_open_assignment_cannot_lose_its_date(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    # Only the next opening would fill it again; until then the grid would lose it.
    # Also what an edit page loaded before another tab opened the assignment posts.
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)  # open
    set_lesson_date(db, assignment_id, EARLIER)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit",
        assignment_form(title="Novi naslov", lesson_date=""),
    )
    body = response.get_data(as_text=True)

    assert response.status_code == 400
    assert "pa mora imati datum časa" in body and 'href="#datum-casa"' in body
    row = db.execute(
        "SELECT title, lesson_date FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row == ("Zbir", EARLIER)


def test_a_form_without_the_field_keeps_the_stored_date(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    # A page loaded before the deploy has no date field: saving it must not clear it.
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    set_lesson_date(db, assignment_id, EARLIER)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit",
        assignment_form(),
    )

    assert response.status_code == 303
    assert lesson_date(db, assignment_id) == EARLIER


@pytest.mark.parametrize(
    "typed",
    # Not a date; not the date input's shape (fromisoformat takes the last two);
    # a year that is a typo.
    ["2026-13-40", "18.12.2026.", "sutra", "20261221", "2026-W51-1", "0226-12-21"],
)
def test_an_invalid_date_is_a_form_error(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection, typed: str
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    set_lesson_date(db, assignment_id, EARLIER)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit",
        assignment_form(title="Novi naslov", lesson_date=typed),
    )
    body = response.get_data(as_text=True)

    assert response.status_code == 400
    assert "Datum časa nije ispravan" in body and 'href="#datum-casa"' in body
    assert f'value="{typed}"' in body  # what was typed stays in the box
    row = db.execute(
        "SELECT title, lesson_date FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row == ("Zbir", EARLIER)  # nothing was saved


# --- a copy -----------------------------------------------------------------------------


def test_a_copy_starts_without_a_lesson_date(db: psycopg.Connection) -> None:
    teacher_id = seed_teacher(db)
    class_id = seed_class(db, teacher_id)
    other_class = seed_class(db, teacher_id, code="OTHER00001")
    source = seed_assignment(db, class_id)
    set_lesson_date(db, source, EARLIER)

    copy_id = copy_assignment(db, source, other_class)
    db.commit()

    assert copy_id is not None
    assert lesson_date(db, copy_id) is None
    assert lesson_date(db, source) == EARLIER
