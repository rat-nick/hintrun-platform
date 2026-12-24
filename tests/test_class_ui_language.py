"""FR-85 (ticket 073, D64): a class's language, set on the class page, decides the
language of its students' pages."""

import psycopg
import pytest
from flask import Flask, session
from flask.testing import FlaskClient
from fresh_db import DOWN_MARKER, MIGRATIONS_DIR, read_up_sql
from staff_helpers import make_admin
from web_helpers import (
    EMAIL,
    USERNAME,
    log_in,
    post_form,
    seed_class,
    seed_student,
    seed_teacher,
)

from hintrun.db_hints import get_hint_context
from hintrun.i18n import requested_language

MIGRATION = MIGRATIONS_DIR / "20261202120000_add_class_ui_language.sql"
TEST_FILE = 'cases:\n  - name: prvi\n    input: "1\\n"\n    expected_output: "1\\n"\n'
ENGLISH = '<html lang="en">'
SERBIAN = '<html lang="sr-Latn">'


def one_value(db: psycopg.Connection, query: str, *params: object) -> object:
    row = db.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def set_ui_language(db: psycopg.Connection, class_id: int, ui_language: str) -> None:
    db.execute(
        "UPDATE classes SET ui_language = %s WHERE id = %s", (ui_language, class_id)
    )
    db.commit()


def enroll(db: psycopg.Connection, student_id: int, class_id: int) -> None:
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
        (student_id, class_id),
    )
    db.commit()


def insert_id(db: psycopg.Connection, query: str, *params: object) -> int:
    row = db.execute(query, params).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def seed_assignment(db: psycopg.Connection, class_id: int) -> int:
    return insert_id(
        db,
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb, open) "
        "VALUES (%s, 'Zbir', 'Saberi.', %s, 1000, 64, TRUE) RETURNING id",
        class_id,
        TEST_FILE,
    )


def seed_submission(db: psycopg.Connection, assignment_id: int, student_id: int) -> int:
    return insert_id(
        db,
        "INSERT INTO submissions (assignment_id, student_id, code, status, "
        "finished_at) VALUES (%s, %s, 'print(1)', 'done', NOW()) RETURNING id",
        assignment_id,
        student_id,
    )


@pytest.fixture
def teacher_id(db: psycopg.Connection) -> int:
    return seed_teacher(db)


@pytest.fixture
def class_id(db: psycopg.Connection, teacher_id: int) -> int:
    return seed_class(db, teacher_id)


@pytest.fixture
def student(db: psycopg.Connection) -> int:
    return seed_student(db)


@pytest.fixture
def student_client(anon_client: FlaskClient, student: int) -> FlaskClient:
    assert log_in(anon_client, USERNAME).status_code == 302
    return anon_client


@pytest.fixture
def teacher_client(anon_client: FlaskClient, class_id: int) -> FlaskClient:
    assert log_in(anon_client, EMAIL).status_code == 302
    return anon_client


# --- migration ---------------------------------------------------------------------------


def test_the_migration_makes_existing_classes_serbian_and_rolls_back(
    conn: psycopg.Connection,
) -> None:
    # Inside the test's transaction, which is rolled back: DDL is transactional.
    conn.execute(MIGRATION.read_text().split(DOWN_MARKER, 1)[1])
    teacher = one_value(
        conn,
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES ('m@example.com', 'M', 'x') RETURNING id",
    )
    conn.execute(
        "INSERT INTO classes (teacher_id, name, class_code) "
        "VALUES (%s, 'Stari', 'OLDCLASS01')",
        (teacher,),
    )
    columns = conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'classes' AND column_name = 'ui_language'"
    ).fetchall()
    assert columns == []

    conn.execute(read_up_sql(MIGRATION))

    stored = one_value(
        conn, "SELECT ui_language FROM classes WHERE class_code = 'OLDCLASS01'"
    )
    assert stored == "sr"
    conn.execute(
        "UPDATE classes SET ui_language = 'en' WHERE class_code = 'OLDCLASS01'"
    )
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        conn.execute(
            "UPDATE classes SET ui_language = 'de' WHERE class_code = 'OLDCLASS01'"
        )
    assert exc.value.diag.constraint_name == "classes_ui_language_known"


# --- the class page setting ------------------------------------------------------------


def test_the_class_page_shows_the_setting_at_serbian(
    teacher_client: FlaskClient, class_id: int
) -> None:
    page = teacher_client.get(f"/teacher/class/{class_id}/podesavanja").get_data(
        as_text=True
    )
    assert 'id="jezik-h"' in page
    assert 'name="ui_language" value="sr" checked' in page
    assert 'name="ui_language" value="en">' in page


def test_the_teacher_sets_the_class_to_english_and_back(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    url = f"/teacher/class/{class_id}/ui-language"
    response = post_form(teacher_client, url, {"ui_language": "en"})

    assert response.status_code == 303
    assert (
        one_value(db, "SELECT ui_language FROM classes WHERE id = %s", class_id) == "en"
    )
    page = teacher_client.get(response.headers["Location"]).get_data(as_text=True)
    assert "Jezik kursa je sačuvan" in page
    assert "stranice ovog kursa na engleskom" in page
    assert 'name="ui_language" value="en" checked' in page

    post_form(teacher_client, url, {"ui_language": "sr"})
    assert (
        one_value(db, "SELECT ui_language FROM classes WHERE id = %s", class_id) == "sr"
    )


@pytest.mark.parametrize("sent", [{"ui_language": "de"}, {"ui_language": ""}, {}])
def test_an_unknown_language_is_refused_and_nothing_changes(
    teacher_client: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    sent: dict[str, str],
) -> None:
    response = post_form(teacher_client, f"/teacher/class/{class_id}/ui-language", sent)

    assert response.status_code == 400
    assert (
        one_value(db, "SELECT ui_language FROM classes WHERE id = %s", class_id) == "sr"
    )


def test_another_teacher_cannot_set_the_class_language(
    anon_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    seed_teacher(db, email="drugi@example.com")
    log_in(anon_client, "drugi@example.com")

    response = post_form(
        anon_client, f"/teacher/class/{class_id}/ui-language", {"ui_language": "en"}
    )

    assert response.status_code == 404
    assert (
        one_value(db, "SELECT ui_language FROM classes WHERE id = %s", class_id) == "sr"
    )


def test_a_student_cannot_set_the_class_language(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        student_client, f"/teacher/class/{class_id}/ui-language", {"ui_language": "en"}
    )

    assert response.status_code == 404
    assert (
        one_value(db, "SELECT ui_language FROM classes WHERE id = %s", class_id) == "sr"
    )


def test_an_admin_sets_the_language_of_any_class(
    anon_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    make_admin(db, seed_teacher(db, email="admin@example.com"))
    log_in(anon_client, "admin@example.com")

    response = post_form(
        anon_client, f"/teacher/class/{class_id}/ui-language", {"ui_language": "en"}
    )

    assert response.status_code == 303
    assert (
        one_value(db, "SELECT ui_language FROM classes WHERE id = %s", class_id) == "en"
    )


# --- the student's language --------------------------------------------------------------


def student_language(app: Flask, student_id: int, path: str) -> str:
    """requested_language() for this student on this path, without running the view."""
    with app.test_request_context(path):
        session["user_id"] = student_id
        session["user_role"] = "student"
        return requested_language()


def test_pages_about_an_english_class_are_english(
    student_client: FlaskClient, student: int, class_id: int, db: psycopg.Connection
) -> None:
    enroll(db, student, class_id)
    set_ui_language(db, class_id, "en")
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(db, assignment_id, student)

    for path in (
        f"/class/{class_id}",
        f"/assignment/{assignment_id}",
        f"/results/{submission_id}",
    ):
        response = student_client.get(path)
        assert response.status_code == 200, path
        assert ENGLISH in response.get_data(as_text=True), path


def test_each_class_page_follows_its_own_class(
    app: Flask, student: int, teacher_id: int, db: psycopg.Connection
) -> None:
    english = seed_class(db, teacher_id, "English", "ENGLISH001")
    serbian = seed_class(db, teacher_id, "Srpski", "SRPSKI0001")
    set_ui_language(db, english, "en")
    for class_id in (english, serbian):
        enroll(db, student, class_id)
    english_assignment = seed_assignment(db, english)
    serbian_assignment = seed_assignment(db, serbian)
    english_submission = seed_submission(db, english_assignment, student)
    serbian_submission = seed_submission(db, serbian_assignment, student)

    assert student_language(app, student, f"/class/{english}") == "en"
    assert student_language(app, student, f"/assignment/{english_assignment}") == "en"
    assert student_language(app, student, f"/results/{english_submission}/poll") == "en"
    assert student_language(app, student, f"/class/{serbian}") == "sr"
    assert student_language(app, student, f"/assignment/{serbian_assignment}") == "sr"
    assert student_language(app, student, f"/results/{serbian_submission}") == "sr"
    # The classes disagree, so a page with no class is Serbian.
    assert student_language(app, student, "/dashboard") == "sr"
    assert student_language(app, student, "/password") == "sr"


def test_pages_with_no_class_are_english_when_every_class_is(
    student_client: FlaskClient, student: int, teacher_id: int, db: psycopg.Connection
) -> None:
    for code in ("ENGLISH001", "ENGLISH002"):
        class_id = seed_class(db, teacher_id, code, code)
        set_ui_language(db, class_id, "en")
        enroll(db, student, class_id)

    for path in ("/dashboard", "/password"):
        page = student_client.get(path).get_data(as_text=True)
        assert ENGLISH in page, path
        assert "Log out" in page, path


def test_an_inactive_class_does_not_count(
    app: Flask, student: int, teacher_id: int, db: psycopg.Connection
) -> None:
    english = seed_class(db, teacher_id, "English", "ENGLISH001")
    old = seed_class(db, teacher_id, "Lane", "OLDSERBIAN")
    set_ui_language(db, english, "en")
    db.execute("UPDATE classes SET active = FALSE WHERE id = %s", (old,))
    db.commit()
    for class_id in (english, old):
        enroll(db, student, class_id)

    assert student_language(app, student, "/dashboard") == "en"


def test_a_student_with_no_class_gets_serbian(
    student_client: FlaskClient, app: Flask, student: int
) -> None:
    assert student_language(app, student, "/dashboard") == "sr"
    page = student_client.get("/dashboard").get_data(as_text=True)
    assert SERBIAN in page


def test_a_class_that_is_not_the_students_does_not_decide(
    app: Flask, student: int, teacher_id: int, db: psycopg.Connection
) -> None:
    # The student's own class is Serbian; someone else's English class must not show
    # through the language of a page the student is refused.
    own = seed_class(db, teacher_id, "Moj", "MOJKURS001")
    enroll(db, student, own)
    foreign = seed_class(db, teacher_id, "Tudji", "TUDJIKURS1")
    set_ui_language(db, foreign, "en")
    foreign_assignment = seed_assignment(db, foreign)
    other = seed_student(db, username="2024-1a-02")
    enroll(db, other, foreign)
    foreign_submission = seed_submission(db, foreign_assignment, other)

    assert student_language(app, student, f"/class/{foreign}") == "sr"
    assert student_language(app, student, f"/assignment/{foreign_assignment}") == "sr"
    assert student_language(app, student, f"/results/{foreign_submission}") == "sr"


def test_a_student_ignores_the_switch_cookie(
    student_client: FlaskClient, student: int, class_id: int, db: psycopg.Connection
) -> None:
    enroll(db, student, class_id)
    student_client.set_cookie("lang", "en")
    assert SERBIAN in student_client.get("/dashboard", follow_redirects=True).get_data(
        as_text=True
    )


def test_the_hint_step_loads_the_class_language(
    db: psycopg.Connection, class_id: int
) -> None:
    assignment_id = seed_assignment(db, class_id)
    set_ui_language(db, class_id, "en")

    context = get_hint_context(db, assignment_id)

    assert context is not None
    assert context.ui_language == "en"


def test_english_pages_say_course_never_subject(
    student_client: FlaskClient, student: int, teacher_id: int, db: psycopg.Connection
) -> None:
    """Predmet is "course" in English everywhere (ticket 152)."""
    pages = [student_client.get("/dashboard").get_data(as_text=True)]
    for code in ("ENGLISH001", "ENGLISH002"):
        class_id = seed_class(db, teacher_id, code, code)
        set_ui_language(db, class_id, "en")
        enroll(db, student, class_id)
        pages.append(student_client.get(f"/class/{class_id}").get_data(as_text=True))
    english_dashboard = student_client.get("/dashboard").get_data(as_text=True)
    assert "My courses" in english_dashboard
    assert "Join a new course" in english_dashboard
    pages.append(english_dashboard)
    for page in pages[1:]:
        assert "subject" not in page.lower()
    assert "My classes" not in english_dashboard
