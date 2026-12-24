"""FR-108 (ticket 184): students do not see an assignment until it is first opened. The
first opening sets first_opened_at; closing and reopening never change it, so a closed
assignment that was opened once stays visible under Zatvoreni. The migration backfills
it, a copy starts without it, restoring from the archive keeps it."""

import datetime

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from fresh_db import DOWN_MARKER, MIGRATIONS_DIR, read_up_sql
from staff_helpers import enroll, seed_assignment, teacher_id_of
from step_helpers import start_assignment, step_url
from test_archive import STUDENT_ROUTES, StudentWorld, world
from web_helpers import (
    EMAIL,
    USERNAME,
    log_in,
    post_form,
    seed_class,
    seed_student,
    seed_teacher,
)

from hintrun.db_assignments import set_assignment_open
from hintrun.teacher_db import copy_assignment, set_assignment_archived

__all__ = ["world"]  # the fixture, used by name below

MIGRATION = MIGRATIONS_DIR / "20261223120000_add_assignment_first_opened_at.sql"
TODAY = datetime.date(2026, 12, 23)
NEVER_OPENED_TEXT = "Učenici ne vide zadatak dok ga prvi put ne otvorite"
OPENED_BEFORE_TEXT = "Zadatak je već bio otvoren, pa ga učenici vide i zatvorenog"


def first_opened(
    db: psycopg.Connection, assignment_id: int
) -> datetime.datetime | None:
    row = db.execute(
        "SELECT first_opened_at FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    db.commit()
    assert row is not None
    return row[0]  # type: ignore[no-any-return]


def make_never_opened(db: psycopg.Connection, assignment_id: int) -> None:
    """A closed assignment as a first save or a draft leaves it: never opened."""
    db.execute(
        "UPDATE assignments SET open = FALSE, first_opened_at = NULL WHERE id = %s",
        (assignment_id,),
    )
    db.commit()


def open_in_db(db: psycopg.Connection, assignment_id: int, is_open: bool) -> None:
    assert set_assignment_open(db, assignment_id, is_open, TODAY)
    db.commit()


# --- opening sets it once -------------------------------------------------------------


def test_the_first_opening_sets_it_and_closing_or_reopening_never_changes_it(
    db: psycopg.Connection,
) -> None:
    class_id = seed_class(db, seed_teacher(db))
    assignment_id = seed_assignment(db, class_id)
    make_never_opened(db, assignment_id)
    open_in_db(db, assignment_id, False)
    assert first_opened(db, assignment_id) is None  # closing a closed one sets nothing

    open_in_db(db, assignment_id, True)
    stamped = first_opened(db, assignment_id)
    assert stamped is not None

    open_in_db(db, assignment_id, False)
    assert first_opened(db, assignment_id) == stamped
    open_in_db(db, assignment_id, True)
    open_in_db(db, assignment_id, True)
    assert first_opened(db, assignment_id) == stamped


def test_closing_an_open_but_unstamped_one_stamps_it(db: psycopg.Connection) -> None:
    """Opened by the old app during a deploy, or by SQL: closing must not hide it."""
    class_id = seed_class(db, seed_teacher(db))
    assignment_id = seed_assignment(db, class_id)
    db.execute(
        "UPDATE assignments SET open = TRUE, first_opened_at = NULL WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    open_in_db(db, assignment_id, False)

    assert first_opened(db, assignment_id) is not None


def test_the_teachers_open_button_sets_it(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id_of(db, EMAIL))
    assignment_id = seed_assignment(db, class_id)
    make_never_opened(db, assignment_id)

    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/open", {"open": "1"}
    )

    assert response.status_code in (302, 303), response.get_data(as_text=True)[:300]
    assert first_opened(db, assignment_id) is not None


# --- students do not see a never-opened assignment ------------------------------------


@pytest.mark.parametrize("route", STUDENT_ROUTES)
def test_every_student_route_is_404_for_a_never_opened_assignment(
    world: StudentWorld, db: psycopg.Connection, route: str
) -> None:
    make_never_opened(db, world.assignment_id)
    send, _ = STUDENT_ROUTES[route]

    assert send(world).status_code == 404


@pytest.mark.parametrize("route", STUDENT_ROUTES)
def test_a_closed_assignment_opened_once_still_answers_its_student_routes(
    world: StudentWorld, db: psycopg.Connection, route: str
) -> None:
    make_never_opened(db, world.assignment_id)
    open_in_db(db, world.assignment_id, True)
    open_in_db(db, world.assignment_id, False)
    send, expected = STUDENT_ROUTES[route]

    status = send(world).status_code

    # Closed: the submit form refuses with its own answer, never 404 (not "missing").
    if route == "submit form":
        assert status != 404
    else:
        assert status == expected


@pytest.fixture
def student_client(app: Flask, db: psycopg.Connection) -> tuple[FlaskClient, int, int]:
    """A logged-in student in a class with one never-opened assignment, "Zbir"."""
    class_id = seed_class(db, seed_teacher(db))
    enroll(db, seed_student(db), class_id)
    assignment_id = seed_assignment(db, class_id)
    make_never_opened(db, assignment_id)
    client = app.test_client()
    assert log_in(client, USERNAME).status_code == 302
    return client, class_id, assignment_id


def zatvoreni(page: str) -> str:
    return page.split('id="zatvoreni-h"', 1)[1].split("</details>", 1)[0]


def test_the_predmet_page_hides_it_until_opened_then_shows_it_under_zatvoreni(
    student_client: tuple[FlaskClient, int, int], db: psycopg.Connection
) -> None:
    client, class_id, assignment_id = student_client
    assert "Zbir" not in client.get(f"/class/{class_id}").get_data(as_text=True)

    open_in_db(db, assignment_id, True)
    assert "Zbir" in client.get(f"/class/{class_id}").get_data(as_text=True)

    open_in_db(db, assignment_id, False)
    page = client.get(f"/class/{class_id}").get_data(as_text=True)
    assert "Zbir" in zatvoreni(page)


def test_moji_predmeti_does_not_count_a_never_opened_assignment(
    student_client: tuple[FlaskClient, int, int], db: psycopg.Connection
) -> None:
    client, class_id, assignment_id = student_client
    # A second class, so Moji predmeti does not go straight to the only predmet.
    other = seed_class(
        db, seed_teacher(db, email="drugi@example.com"), code="DRUGI00001"
    )
    student = db.execute("SELECT id FROM students").fetchone()
    assert student is not None
    enroll(db, int(student[0]), other)
    seed_assignment(db, class_id)  # an open one, counted

    page = client.get("/dashboard").get_data(as_text=True)
    assert "0 od 1 zadataka rešeno" in page

    open_in_db(db, assignment_id, True)
    open_in_db(db, assignment_id, False)
    page = client.get("/dashboard").get_data(as_text=True)
    assert "0 od 2 zadataka rešeno" in page


# --- copy and archive ------------------------------------------------------------------


def test_a_copy_starts_never_opened(db: psycopg.Connection) -> None:
    teacher_id = seed_teacher(db)
    class_id = seed_class(db, teacher_id)
    other_class = seed_class(db, teacher_id, code="OTHER00001")
    source = seed_assignment(db, class_id)
    open_in_db(db, source, True)

    copy_id = copy_assignment(db, source, other_class)
    db.commit()

    assert copy_id is not None
    assert first_opened(db, copy_id) is None
    assert first_opened(db, source) is not None


@pytest.mark.parametrize("was_opened", [True, False])
def test_archive_and_restore_keep_the_value_it_had(
    db: psycopg.Connection, was_opened: bool
) -> None:
    teacher_id = seed_teacher(db)
    class_id = seed_class(db, teacher_id)
    assignment_id = seed_assignment(db, class_id)
    make_never_opened(db, assignment_id)
    if was_opened:
        open_in_db(db, assignment_id, True)
    before = first_opened(db, assignment_id)

    assert set_assignment_archived(db, assignment_id, True, teacher_id, False)
    assert set_assignment_archived(db, assignment_id, False, teacher_id, False)
    db.commit()

    assert first_opened(db, assignment_id) == before
    assert (before is not None) is was_opened


def test_archiving_an_open_but_unstamped_one_stamps_it(db: psycopg.Connection) -> None:
    teacher_id = seed_teacher(db)
    class_id = seed_class(db, teacher_id)
    assignment_id = seed_assignment(db, class_id)
    db.execute(
        "UPDATE assignments SET open = TRUE, first_opened_at = NULL WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    assert set_assignment_archived(db, assignment_id, True, teacher_id, False)
    db.commit()

    assert first_opened(db, assignment_id) is not None


# --- the teacher's texts ---------------------------------------------------------------


def test_step_3_says_students_do_not_see_it_until_first_opened(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id_of(db, EMAIL))
    assignment_id = start_assignment(logged_in_teacher, class_id, go="podesavanja")

    page = logged_in_teacher.get(step_url(assignment_id, "podesavanja"))
    text = page.get_data(as_text=True)

    assert page.status_code == 200
    assert NEVER_OPENED_TEXT in text
    assert "posle toga ga vide i kad je zatvoren" in text
    assert OPENED_BEFORE_TEXT not in text
    assert "Zatvoren zadatak učenici vide" not in text


def test_step_3_of_a_closed_assignment_opened_before_says_students_see_it(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id_of(db, EMAIL))
    assignment_id = start_assignment(logged_in_teacher, class_id, go="podesavanja")
    open_in_db(db, assignment_id, True)
    open_in_db(db, assignment_id, False)

    text = logged_in_teacher.get(step_url(assignment_id, "podesavanja")).get_data(
        as_text=True
    )

    assert OPENED_BEFORE_TEXT in text
    assert NEVER_OPENED_TEXT not in text


@pytest.mark.parametrize("was_opened", [True, False])
def test_the_archived_assignments_restore_text_follows_whether_it_was_opened(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, was_opened: bool
) -> None:
    teacher_id = teacher_id_of(db, EMAIL)
    class_id = seed_class(db, teacher_id)
    assignment_id = seed_assignment(db, class_id)
    make_never_opened(db, assignment_id)
    if was_opened:
        open_in_db(db, assignment_id, True)
    assert set_assignment_archived(db, assignment_id, True, teacher_id, False)
    db.commit()

    text = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}/tekst").get_data(
        as_text=True
    )

    assert ("učenici ga opet vide" in text) is was_opened
    assert ("Nikad nije bio otvoren" in text) is not was_opened


# --- the migration ---------------------------------------------------------------------


def _insert_id(conn: psycopg.Connection, query: str, *params: object) -> int:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return int(row[0])


def _old_assignment(conn: psycopg.Connection, class_id: int, is_open: bool) -> int:
    return _insert_id(
        conn,
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb, open, created_at) "
        "VALUES (%s, 'Zbir', 'Saberi.', 'cases: []', 1000, 64, %s, "
        "'2026-10-01 08:00+00') RETURNING id",
        class_id,
        is_open,
    )


def _column_exists(conn: psycopg.Connection) -> bool:
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'assignments' AND column_name = 'first_opened_at')"
    ).fetchone()
    assert row is not None
    return bool(row[0])


def test_the_migration_backfills_each_case_and_rolls_back(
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
    open_with_work = _old_assignment(conn, class_id, True)
    open_without = _old_assignment(conn, class_id, True)
    closed_submitted = _old_assignment(conn, class_id, False)
    closed_draft_only = _old_assignment(conn, class_id, False)
    closed_nothing = _old_assignment(conn, class_id, False)
    for assignment_id, moment in [
        (open_with_work, "2026-11-05 09:00+00"),
        (open_with_work, "2026-11-03 09:00+00"),
        (closed_submitted, "2026-10-10 10:00+00"),
    ]:
        conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code, created_at) "
            "VALUES (%s, %s, 'print(1)', %s)",
            (assignment_id, student, moment),
        )
    conn.execute(
        "INSERT INTO code_drafts (student_id, assignment_id, language, code, updated_at) "
        "VALUES (%s, %s, 'python', 'print(2)', '2026-11-01 09:00+00'), "
        "(%s, %s, 'python', 'print(3)', '2026-10-20 07:00+00')",
        (student, open_with_work, student, closed_draft_only),
    )
    now_row = conn.execute("SELECT NOW()").fetchone()
    assert now_row is not None

    conn.execute(read_up_sql(MIGRATION))

    def stored(assignment_id: int) -> object:
        row = conn.execute(
            "SELECT first_opened_at FROM assignments WHERE id = %s", (assignment_id,)
        ).fetchone()
        assert row is not None
        return row[0]

    utc = datetime.UTC
    assert stored(open_with_work) == datetime.datetime(2026, 11, 1, 9, tzinfo=utc)
    assert stored(open_without) == now_row[0]  # NOW() is the transaction's start
    assert stored(closed_submitted) == datetime.datetime(2026, 10, 10, 10, tzinfo=utc)
    assert stored(closed_draft_only) == datetime.datetime(2026, 10, 20, 7, tzinfo=utc)
    assert stored(closed_nothing) is None

    conn.execute(MIGRATION.read_text().split(DOWN_MARKER, 1)[1])
    assert _column_exists(conn) is False
    conn.execute(read_up_sql(MIGRATION))
    assert _column_exists(conn) is True


@pytest.mark.parametrize("was_opened", [True, False])
def test_the_restore_notice_follows_whether_it_was_opened(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, was_opened: bool
) -> None:
    teacher_id = teacher_id_of(db, EMAIL)
    class_id = seed_class(db, teacher_id)
    assignment_id = seed_assignment(db, class_id)
    make_never_opened(db, assignment_id)
    if was_opened:
        open_in_db(db, assignment_id, True)
    assert set_assignment_archived(db, assignment_id, True, teacher_id, False)
    db.commit()

    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/restore"
    )
    assert response.status_code in (302, 303)
    text = logged_in_teacher.get(response.location).get_data(as_text=True)

    assert "Zadatak je vraćen iz arhive" in text
    assert ("Učenici ga opet vide, ali je zatvoren" in text) is was_opened
    assert ("ne vide dok ga prvi put ne otvorite" in text) is not was_opened
