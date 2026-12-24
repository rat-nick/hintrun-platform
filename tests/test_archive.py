"""Archiving assignments (FR-39, D50), confirmations of destructive actions (FR-40) and
the class page's assignment list (FR-46)."""

import datetime
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

import psycopg
import pytest
from db_helpers import insert_assignment, insert_submission
from flask import Flask
from flask.testing import FlaskClient
from staff_helpers import (
    OTHER_EMAIL,
    enroll,
    make_admin,
    seed_assignment,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import (
    EMAIL,
    PASSWORD,
    USERNAME,
    log_in,
    post_form,
    seed_class,
    seed_student,
    seed_teacher,
)
from werkzeug.test import TestResponse

from hintrun.db_assignments import set_assignment_open
from hintrun.db_queue import claim_job
from hintrun.list_params import read_list_params
from hintrun.passwords import verify_password
from hintrun.teacher_db import (
    CLASS_ASSIGNMENT_LIST_SPEC,
    list_class_assignments,
    set_assignment_archived,
)

NEW_PASSWORD = "brand new pass"


def archive_in_db(db: psycopg.Connection, assignment_id: int) -> None:
    db.execute(
        "UPDATE assignments SET archived_at = NOW(), open = FALSE WHERE id = %s",
        (assignment_id,),
    )
    db.commit()


def archive_state(db: psycopg.Connection, assignment_id: int) -> tuple[bool, bool]:
    """(archived, open) of the assignment, read fresh."""
    db.commit()  # a new snapshot: the routes wrote through their own connection
    row = db.execute(
        "SELECT archived_at IS NOT NULL, open FROM assignments WHERE id = %s",
        (assignment_id,),
    ).fetchone()
    assert row is not None
    return bool(row[0]), bool(row[1])


# --- students never see an archived assignment ------------------------------------------


@dataclass(frozen=True)
class StudentWorld:
    client: FlaskClient
    class_id: int
    assignment_id: int
    hinted: int  # a checked, failing submission with a shown hint (for rating)
    unhinted: int  # a checked, failing submission without a hint (for a request)


@pytest.fixture
def world(app: Flask, db: psycopg.Connection) -> StudentWorld:
    class_id = seed_class(db, seed_teacher(db))
    student = seed_student(db)
    enroll(db, student, class_id)
    assignment_id = seed_assignment(db, class_id)
    hinted = seed_submission(db, assignment_id, student, {"visible one": "failed"})
    unhinted = seed_submission(db, assignment_id, student, {"visible one": "failed"})
    db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "leak_check_passed, attempts) "
        "VALUES (%s, 'Pogledaj petlju.', 'visible one', 'v2', 'm', TRUE, 1)",
        (hinted,),
    )
    # Older than the submit cooldown (FR-12), so a new submission is allowed; finished,
    # so a hint may be requested.
    db.execute(
        "UPDATE submissions SET created_at = NOW() - interval '1 hour', "
        "finished_at = NOW() - interval '59 minutes'"
    )
    db.commit()
    client = app.test_client()
    assert log_in(client, USERNAME).status_code == 302
    return StudentWorld(client, class_id, assignment_id, hinted, unhinted)


StudentRequest = Callable[[StudentWorld], TestResponse]

# Every student route that reads an assignment or a submission, with its status when
# the assignment is not archived. Archived, each one must answer 404.
STUDENT_ROUTES: dict[str, tuple[StudentRequest, int]] = {
    "assignment page": (lambda w: w.client.get(f"/assignment/{w.assignment_id}"), 200),
    "assignment page with ?from": (
        lambda w: w.client.get(f"/assignment/{w.assignment_id}?from={w.hinted}"),
        200,
    ),
    "attempt history": (
        lambda w: w.client.get(f"/assignment/{w.assignment_id}/attempts"),
        200,
    ),
    "submit form": (
        lambda w: post_form(
            w.client, f"/assignment/{w.assignment_id}/submit", {"code": "print(1)"}
        ),
        303,
    ),
    "results page": (lambda w: w.client.get(f"/results/{w.hinted}"), 200),
    "hint request": (
        lambda w: post_form(w.client, f"/results/{w.unhinted}/hint"),
        303,
    ),
    "hint rating": (
        lambda w: post_form(
            w.client, f"/results/{w.hinted}/rating", {"rating": "helpful"}
        ),
        303,
    ),
}


def student_writes(db: psycopg.Connection) -> tuple[object, ...]:
    """Everything a student route could write: submissions, hint requests, ratings."""
    db.commit()
    row = db.execute(
        """
        SELECT (SELECT COUNT(*) FROM submissions),
               (SELECT COUNT(*) FROM submissions WHERE hint_requested_at IS NOT NULL),
               (SELECT COUNT(*) FROM hint_ratings)
        """
    ).fetchone()
    assert row is not None
    return tuple(row)


@pytest.mark.parametrize("route", STUDENT_ROUTES)
def test_student_route_works_while_the_assignment_is_not_archived(
    world: StudentWorld, route: str
) -> None:
    send, expected = STUDENT_ROUTES[route]
    assert send(world).status_code == expected


def deactivate_in_db(db: psycopg.Connection, class_id: int) -> None:
    db.execute("UPDATE classes SET active = FALSE WHERE id = %s", (class_id,))
    db.commit()


# The two ways an assignment leaves the student's view (STUDENT_CAN_SEE).
HIDE: dict[str, Callable[[psycopg.Connection, StudentWorld], None]] = {
    "archived assignment": lambda db, w: archive_in_db(db, w.assignment_id),
    "inactive class": lambda db, w: deactivate_in_db(db, w.class_id),
}


@pytest.mark.parametrize("hidden_by", HIDE)
@pytest.mark.parametrize("route", STUDENT_ROUTES)
def test_student_route_is_404_and_writes_nothing_once_hidden(
    world: StudentWorld, db: psycopg.Connection, route: str, hidden_by: str
) -> None:
    HIDE[hidden_by](db, world)
    before = student_writes(db)

    send, _ = STUDENT_ROUTES[route]

    assert send(world).status_code == 404
    assert student_writes(db) == before


def test_class_page_leaves_out_an_archived_assignment(
    world: StudentWorld, db: psycopg.Connection
) -> None:
    assert "Zbir" in world.client.get(f"/class/{world.class_id}").data.decode()

    archive_in_db(db, world.assignment_id)
    page = world.client.get(f"/class/{world.class_id}")

    assert page.status_code == 200
    assert "Zbir" not in page.data.decode()


def test_worker_still_claims_a_queued_submission_of_an_archived_assignment(
    conn: psycopg.Connection,
) -> None:
    # Archiving only hides it from students; a run already queued still finishes, so
    # the teacher's statistics stay true.
    submission_id, _ = insert_submission(conn)
    conn.execute("UPDATE assignments SET archived_at = NOW(), open = FALSE")

    job = claim_job(conn, 60, 3)

    assert job is not None and job.id == submission_id


# --- archive and restore by teachers ----------------------------------------------------


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def archive(client: FlaskClient, assignment_id: int, confirm: bool) -> TestResponse:
    data = {"confirm": "1"} if confirm else {}
    return post_form(client, f"/teacher/assignment/{assignment_id}/archive", data)


def restore(client: FlaskClient, assignment_id: int) -> TestResponse:
    return post_form(client, f"/teacher/assignment/{assignment_id}/restore")


def test_archive_without_confirmation_shows_the_confirmation_and_changes_nothing(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, seed_class(db, me))

    response = archive(logged_in_teacher, assignment_id, confirm=False)
    body = response.data.decode()

    assert response.status_code == 200
    assert "Arhivirati zadatak?" in body
    assert "Zbir" in body and "Test Class" in body  # names the target
    assert 'name="confirm" value="1"' in body
    assert 'name="csrf_token"' in body
    assert archive_state(db, assignment_id) == (False, True)


def test_confirmed_archive_closes_and_restore_leaves_it_closed(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, seed_class(db, me))

    response = archive(logged_in_teacher, assignment_id, confirm=True)

    assert response.status_code == 303
    assert archive_state(db, assignment_id) == (True, False)
    page = logged_in_teacher.get(response.headers["Location"]).data.decode()
    assert "Zadatak je arhiviran" in page
    assert "Vrati iz arhive" in page
    assert "Otvori za predaje" not in page

    response = restore(logged_in_teacher, assignment_id)

    assert response.status_code == 303
    assert archive_state(db, assignment_id) == (False, False)
    page = logged_in_teacher.get(response.headers["Location"]).data.decode()
    assert "Zadatak je vraćen iz arhive" in page
    assert "Otvori za predaje" in page


def test_opening_an_archived_assignment_is_refused(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, seed_class(db, me))
    archive_in_db(db, assignment_id)

    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/open", {"open": "1"}
    )

    assert response.status_code == 303
    assert archive_state(db, assignment_id) == (True, False)
    page = logged_in_teacher.get(response.headers["Location"]).data.decode()
    assert "Zadatak nije otvoren" in page and "vratite iz arhive" in page
    # The CLI goes through the same function.
    day = datetime.date(2026, 12, 18)
    assert set_assignment_open(db, assignment_id, True, day) is False


def test_an_archived_assignment_cannot_be_open_in_the_table(
    conn: psycopg.Connection,
) -> None:
    assignment_id = insert_assignment(conn)
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(
            "UPDATE assignments SET archived_at = NOW(), open = TRUE WHERE id = %s",
            (assignment_id,),
        )
    assert exc.value.diag.constraint_name == "assignments_archived_is_closed"


def test_repeated_archive_or_restore_changes_and_logs_nothing(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assignment_id = seed_assignment(db, seed_class(db, me))
    archive(logged_in_teacher, assignment_id, confirm=True)
    caplog.clear()  # only what follows counts

    with caplog.at_level(logging.INFO):
        archived_again = archive(logged_in_teacher, assignment_id, confirm=True)
        restore(logged_in_teacher, assignment_id)
        restored_again = restore(logged_in_teacher, assignment_id)

    events = [getattr(r, "event", None) for r in caplog.records]
    assert events.count("assignment_archived") == 0
    assert events.count("assignment_restored") == 1
    # A no-op goes back to the page without a success message.
    assert "promena" not in archived_again.headers["Location"]
    assert "promena" not in restored_again.headers["Location"]
    assert archive_state(db, assignment_id) == (False, False)


def test_another_teacher_cannot_archive_or_restore(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    theirs = seed_assignment(db, seed_class(db, seed_other_teacher(db)))

    # Not even the confirmation page: it would reveal the title.
    assert archive(logged_in_teacher, theirs, confirm=False).status_code == 404
    assert archive(logged_in_teacher, theirs, confirm=True).status_code == 404
    assert archive_state(db, theirs) == (False, True)

    archive_in_db(db, theirs)
    assert restore(logged_in_teacher, theirs).status_code == 404
    assert archive_state(db, theirs) == (True, False)


def test_admin_can_archive_and_restore_in_any_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    make_admin(db, me)
    theirs = seed_assignment(db, seed_class(db, seed_other_teacher(db)))

    assert archive(logged_in_teacher, theirs, confirm=True).status_code == 303
    assert archive_state(db, theirs) == (True, False)
    assert restore(logged_in_teacher, theirs).status_code == 303
    assert archive_state(db, theirs) == (False, False)


def test_students_cannot_archive(
    logged_in_student: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, seed_class(db, seed_other_teacher(db)))

    assert archive(logged_in_student, assignment_id, confirm=True).status_code == 404
    assert archive_state(db, assignment_id) == (False, True)


def test_the_access_rule_is_in_the_archive_sql(db: psycopg.Connection) -> None:
    owner = seed_teacher(db)
    stranger = seed_other_teacher(db)
    assignment_id = seed_assignment(db, seed_class(db, owner))

    assert not set_assignment_archived(db, assignment_id, True, stranger, False)
    assert set_assignment_archived(db, assignment_id, True, stranger, True)  # admin
    assert set_assignment_archived(db, assignment_id, False, owner, False)


def test_archived_assignment_keeps_its_teacher_statistics(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, me)
    student = seed_student(db)
    enroll(db, student, class_id)
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db, assignment_id, student, {"visible one": "passed"}
    )
    archive_in_db(db, assignment_id)

    stats = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}")
    listing = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}/submissions")
    one = logged_in_teacher.get(f"/teacher/submission/{submission_id}")

    assert (stats.status_code, listing.status_code, one.status_code) == (200, 200, 200)
    assert "Student One" in stats.data.decode()
    assert "Arhiviran" in stats.data.decode()


# --- confirmations of the other destructive actions (FR-40) ------------------------------


def test_deactivating_without_confirmation_asks_first(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, me)

    response = post_form(
        logged_in_teacher, f"/teacher/class/{class_id}/active", {"active": "0"}
    )
    body = response.data.decode()

    assert response.status_code == 200
    assert "Deaktivirati kurs?" in body and "Test Class" in body
    assert 'name="active" value="0"' in body and 'name="confirm" value="1"' in body
    db.commit()
    assert db.execute(
        "SELECT active FROM classes WHERE id = %s", (class_id,)
    ).fetchone() == (True,)


def test_reactivating_needs_no_confirmation(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, me)
    db.execute("UPDATE classes SET active = FALSE WHERE id = %s", (class_id,))
    db.commit()

    response = post_form(
        logged_in_teacher, f"/teacher/class/{class_id}/active", {"active": "1"}
    )

    assert response.status_code == 303
    db.commit()
    assert db.execute(
        "SELECT active FROM classes WHERE id = %s", (class_id,)
    ).fetchone() == (True,)


def password_hash(db: psycopg.Connection, table: str, row_id: int) -> str:
    db.commit()
    row = db.execute(
        f"SELECT password_hash FROM {table} WHERE id = %s",  # noqa: S608 - test constant
        (row_id,),
    ).fetchone()
    assert row is not None
    return str(row[0])


def test_teacher_reset_without_confirmation_changes_nothing_and_never_echoes(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, me)
    student = seed_student(db)
    enroll(db, student, class_id)
    before = password_hash(db, "students", student)

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/student/{student}/password",
        {"password": NEW_PASSWORD, "confirmation": NEW_PASSWORD},
    )
    body = response.data.decode()

    assert response.status_code == 200
    assert password_hash(db, "students", student) == before
    assert NEW_PASSWORD not in body
    assert "Student One" in body and USERNAME in body  # names the target
    assert 'name="confirm" value="1"' in body


@pytest.fixture
def admin(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> FlaskClient:
    make_admin(db, teacher_id_of(db, EMAIL))
    return logged_in_teacher


def test_admin_teacher_reset_without_confirmation_changes_nothing(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    other = seed_other_teacher(db)
    before = password_hash(db, "teachers", other)

    response = post_form(
        admin,
        f"/admin/teacher/{other}/password",
        {"password": NEW_PASSWORD, "confirmation": NEW_PASSWORD},
    )
    body = response.data.decode()

    assert response.status_code == 200
    assert password_hash(db, "teachers", other) == before
    assert NEW_PASSWORD not in body
    assert OTHER_EMAIL in body and 'name="confirm" value="1"' in body


def test_admin_student_reset_is_two_steps_and_never_echoes(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    student = seed_student(db)
    before = password_hash(db, "students", student)

    # Step 1: the dashboard posts only the username. Even a password sent along with
    # it is ignored and not echoed.
    first = post_form(
        admin,
        "/admin/student-password",
        {"username": USERNAME, "password": NEW_PASSWORD, "confirmation": NEW_PASSWORD},
    )
    body = first.data.decode()

    assert first.status_code == 200
    assert password_hash(db, "students", student) == before
    assert NEW_PASSWORD not in body
    assert "Student One" in body and USERNAME in body
    assert 'name="confirm" value="1"' in body
    assert f'name="username" value="{USERNAME}"' in body

    # Step 2: the confirmation page's own form.
    second = post_form(
        admin,
        "/admin/student-password",
        {
            "username": USERNAME,
            "password": NEW_PASSWORD,
            "confirmation": NEW_PASSWORD,
            "confirm": "1",
        },
    )

    assert second.status_code == 303
    assert verify_password(password_hash(db, "students", student), NEW_PASSWORD)


def test_admin_student_reset_refusal_stays_on_the_confirmation_page(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    student = seed_student(db)
    before = password_hash(db, "students", student)

    response = post_form(
        admin,
        "/admin/student-password",
        {
            "username": USERNAME,
            "password": "bad,comma!x",
            "confirmation": "bad,comma!x",
            "confirm": "1",
        },
    )
    body = response.data.decode()

    assert response.status_code == 400
    assert password_hash(db, "students", student) == before
    assert "bad,comma!x" not in body
    assert "is-broken" in body and USERNAME in body


# --- the class page's assignment list (FR-46) --------------------------------------------


def add_assignment(
    db: psycopg.Connection,
    class_id: int,
    title: str,
    *,
    is_open: bool,
    archived: bool = False,
    days_ago: int,
) -> int:
    row = db.execute(
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb, open, archived_at, created_at) "
        "VALUES (%s, %s, 'Opis.', 'cases: []', 1000, 128, %s, "
        "CASE WHEN %s THEN NOW() END, NOW() - make_interval(days => %s)) RETURNING id",
        (class_id, title, is_open, archived, days_ago),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


@pytest.fixture
def listed_class(me: int, db: psycopg.Connection) -> int:
    """Three assignments: Beta (open, oldest, 1 submission), Alfa (closed, 2
    submissions), Gama (archived, newest, 3 submissions)."""
    class_id = seed_class(db, me)
    student = seed_student(db)
    enroll(db, student, class_id)
    beta = add_assignment(db, class_id, "Zadatak Beta", is_open=True, days_ago=3)
    alfa = add_assignment(db, class_id, "Zadatak Alfa", is_open=False, days_ago=2)
    gama = add_assignment(
        db, class_id, "Zadatak Gama", is_open=False, archived=True, days_ago=1
    )
    for assignment_id, count in ((beta, 1), (alfa, 2), (gama, 3)):
        for _ in range(count):
            seed_submission(db, assignment_id, student)
    return class_id


def listed_titles(client: FlaskClient, class_id: int, query: str = "") -> list[str]:
    body = client.get(f"/teacher/class/{class_id}/zadaci{query}").data.decode()
    return re.findall(r">(Zadatak \w+)</a></th>", body)


@pytest.mark.parametrize(
    ("query", "titles"),
    [
        ("", ["Beta", "Alfa"]),  # default: open and closed, oldest first
        ("?state=open", ["Beta"]),
        ("?state=closed", ["Alfa"]),
        ("?state=archived", ["Gama"]),
        ("?state=bogus", ["Beta", "Alfa"]),  # unknown value: the default
        ("?sort=title", ["Alfa", "Beta"]),
        ("?sort=title&dir=desc", ["Beta", "Alfa"]),
        ("?sort=created&dir=desc", ["Alfa", "Beta"]),
        ("?sort=submissions", ["Alfa", "Beta"]),  # most first
        ("?sort=submissions&dir=asc", ["Beta", "Alfa"]),
        ("?sort=a.id;DROP", ["Beta", "Alfa"]),  # unknown sort: the default
    ],
)
def test_class_assignment_list_filters_and_sorts(
    logged_in_teacher: FlaskClient, listed_class: int, query: str, titles: list[str]
) -> None:
    listed = listed_titles(logged_in_teacher, listed_class, query)
    assert listed == [f"Zadatak {t}" for t in titles]


def test_class_page_counts_and_sort_links_keep_the_filter(
    logged_in_teacher: FlaskClient, listed_class: int
) -> None:
    body = logged_in_teacher.get(
        f"/teacher/class/{listed_class}/zadaci?state=archived"
    ).data.decode()

    assert "3 zadatka, 1 otvoren, 1 arhiviran" in body
    sort_links = re.findall(r'href="([^"]*sort=[^"]*)"', body)
    assert len(sort_links) == 3
    assert all("state=archived" in link for link in sort_links)


def test_class_page_says_when_every_assignment_is_archived(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, me)
    add_assignment(
        db, class_id, "Zadatak Gama", is_open=False, archived=True, days_ago=1
    )

    body = logged_in_teacher.get(f"/teacher/class/{class_id}/zadaci").data.decode()

    assert "Svi zadaci ovog kursa su arhivirani." in body
    assert "state=archived" in body


def test_class_list_query_applies_the_access_rule(
    db: psycopg.Connection,
) -> None:
    owner = seed_teacher(db)
    stranger = seed_teacher(db, email=OTHER_EMAIL, password=PASSWORD)
    class_id = seed_class(db, owner)
    add_assignment(db, class_id, "Zadatak Beta", is_open=True, days_ago=1)
    params = read_list_params(CLASS_ASSIGNMENT_LIST_SPEC, {})

    assert list_class_assignments(db, class_id, params, stranger, False) == []
    assert len(list_class_assignments(db, class_id, params, stranger, True)) == 1
    assert len(list_class_assignments(db, class_id, params, owner, False)) == 1
