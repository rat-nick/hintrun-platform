"""Teacher class pages T-1, T-2 and T-5, and deactivating a class (FR-1, FR-2c, FR-4)."""

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from staff_helpers import (
    OTHER_EMAIL,
    enroll,
    make_admin,
    seed_assignment,
    seed_class_with_student,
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
)

from hintrun.db_assignments import get_assignment_for_student
from hintrun.db_classes import find_active_class_id_by_code, set_class_active
from hintrun.db_submissions import get_submission_summary
from hintrun.teacher_routes import sr_plural


def chip(code: str) -> str:
    """How a class code is drawn: two groups of five, split in the markup only."""
    return f"<span>{code[:5]}</span><span>{code[5:]}</span>"


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def is_active(db: psycopg.Connection, class_id: int) -> bool:
    row = db.execute("SELECT active FROM classes WHERE id = %s", (class_id,)).fetchone()
    assert row is not None
    return bool(row[0])


def course_tabs(client: FlaskClient, class_id: int) -> str:
    """The text of every tab of the course page, one after the other (FR-105)."""
    return "".join(
        client.get(f"/teacher/class/{class_id}{tab}").data.decode()
        for tab in ("", "/zadaci", "/ucenici", "/podesavanja")
    )


def deactivate(client: FlaskClient, class_id: int) -> int:
    response = post_form(
        client, f"/teacher/class/{class_id}/active", {"active": "0", "confirm": "1"}
    )
    return response.status_code


# --- plural forms ---


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, "many"),
        (1, "one"),
        (2, "few"),
        (4, "few"),
        (5, "many"),
        (11, "many"),
        (12, "many"),
        (21, "one"),
        (24, "few"),
    ],
)
def test_serbian_plural_form(count: int, expected: str) -> None:
    assert sr_plural(count, "one", "few", "many") == expected


# --- T-1 ---


def test_home_shows_code_state_and_counts_per_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    active_id, _ = seed_class_with_student(db, me, "ACTIVE0001", "s-1")
    seed_assignment(db, active_id)
    seed_class(db, me, name="Old class", code="OLDCLASS01")
    db.execute("UPDATE classes SET active = FALSE WHERE class_code = 'OLDCLASS01'")
    db.commit()

    body = logged_in_teacher.get("/teacher/").data.decode()

    assert chip("ACTIVE0001") in body
    assert chip("OLDCLASS01") in body
    assert "Aktivan" in body
    assert "Neaktivan" in body
    assert "2 kursa, 1 aktivan" in body
    # A teacher does not get the owner's name; that is for the admin.
    assert "Demo Nastavnik ·" not in body


def test_admin_home_names_the_owner(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    make_admin(db, me)
    other = seed_other_teacher(db)
    seed_class(db, other, code="THEIRS0001")
    row = db.execute("SELECT name FROM teachers WHERE id = %s", (other,)).fetchone()
    assert row is not None

    body = logged_in_teacher.get("/teacher/").data.decode()

    assert f"{row[0]} ·" in body
    assert chip("THEIRS0001") in body


def test_home_without_classes_shows_the_empty_state(
    logged_in_teacher: FlaskClient,
) -> None:
    body = logged_in_teacher.get("/teacher/").data.decode()

    assert "Još nemate nijedan kurs" in body
    assert "Napravi kurs" in body


def test_too_long_class_name_keeps_the_text_and_says_how_long_it_is(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    name = "k" * 130

    response = post_form(logged_in_teacher, "/teacher/classes", {"name": name})
    body = response.data.decode()

    assert response.status_code == 400
    assert f'value="{name}"' in body
    assert "Naziv ima 130 znakova" in body
    assert "<title>Greška: " in body


def test_missing_class_name_is_refused_with_a_message(
    logged_in_teacher: FlaskClient,
) -> None:
    response = post_form(logged_in_teacher, "/teacher/classes", {"name": " "})

    assert response.status_code == 400
    assert "Unesite naziv kursa." in response.data.decode()


# --- T-2 ---


def test_class_page_shows_the_big_code_tables_and_counts(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "2526-1a-07")
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student_id, {"visible one": "passed"})

    body = course_tabs(logged_in_teacher, class_id)

    assert "Kod predmeta" in body
    assert chip("MINE000001") in body
    assert "Zbir" in body
    assert "1 od 1" in body  # students who submitted out of the class
    assert "2526-1a-07" in body
    assert "nikad" in body  # the seeded student has never logged in
    assert "Deaktiviraj kurs" in body
    assert "Aktiviraj kurs" not in body


def test_class_page_without_assignments_or_students_shows_both_empty_states(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, me, code="EMPTY00001")

    body = course_tabs(logged_in_teacher, class_id)

    assert "Još nema zadataka" in body
    assert "Nijedan učenik još nije u kursu" in body


def test_inactive_class_page_says_so_and_offers_reactivation(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    seed_assignment(db, class_id)
    set_class_active(db, class_id, False)
    db.commit()

    body = course_tabs(logged_in_teacher, class_id)

    # The teacher still sees everything.
    assert "Zbir" in body
    assert "hr-codechip--inactive" in body
    assert "Neaktivan" in body
    assert "Aktiviraj kurs" in body
    assert "Deaktiviraj kurs" not in body


# --- FR-4: deactivate and reactivate ---


def test_teacher_deactivates_and_reactivates_their_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, me, code="MINE000001")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/active",
        {"active": "0", "confirm": "1"},
    )

    assert response.status_code == 303
    assert not is_active(db, class_id)
    assert find_active_class_id_by_code(db, "MINE000001") is None  # joining is refused
    page = logged_in_teacher.get(response.headers["Location"]).data.decode()
    assert "Kurs je deaktiviran" in page

    response = post_form(
        logged_in_teacher, f"/teacher/class/{class_id}/active", {"active": "1"}
    )

    assert response.status_code == 303
    assert is_active(db, class_id)
    assert find_active_class_id_by_code(db, "MINE000001") == class_id
    page = logged_in_teacher.get(response.headers["Location"]).data.decode()
    assert "Kurs je ponovo aktivan" in page


def test_teacher_cannot_deactivate_another_teachers_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    their_class = seed_class(db, seed_other_teacher(db), code="THEIRS0001")

    assert deactivate(logged_in_teacher, their_class) == 404
    assert is_active(db, their_class)


def test_admin_can_deactivate_any_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    make_admin(db, me)
    their_class = seed_class(db, seed_other_teacher(db), code="THEIRS0001")

    assert deactivate(logged_in_teacher, their_class) == 303
    assert not is_active(db, their_class)


def test_deactivating_without_a_csrf_token_is_refused(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, me)

    response = logged_in_teacher.post(
        f"/teacher/class/{class_id}/active", data={"active": "0"}
    )

    assert response.status_code == 400
    assert is_active(db, class_id)


def test_student_cannot_deactivate_a_class(
    logged_in_student: FlaskClient, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, seed_other_teacher(db))

    assert deactivate(logged_in_student, class_id) == 404
    assert is_active(db, class_id)


# --- FR-4: what a student sees of an inactive class ---


def test_student_pages_of_an_inactive_class_are_404(
    app: Flask, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, seed_other_teacher(db), code="MINE000001")
    student = seed_student(db)
    enroll(db, student, class_id)
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db, assignment_id, student, {"visible one": "passed"}
    )
    student_client = app.test_client()
    assert log_in(student_client, USERNAME).status_code == 302
    pages = (
        f"/class/{class_id}",
        f"/assignment/{assignment_id}",
        f"/assignment/{assignment_id}/attempts",
        f"/results/{submission_id}",
    )
    for url in pages:
        assert student_client.get(url).status_code == 200, url

    # The teacher deactivates through the real route.
    teacher_client = app.test_client()
    assert log_in(teacher_client, OTHER_EMAIL, PASSWORD).status_code == 302
    assert deactivate(teacher_client, class_id) == 303

    for url in pages:
        assert student_client.get(url).status_code == 404, url
    submit = post_form(
        student_client, f"/assignment/{assignment_id}/submit", {"code": "print(1)"}
    )
    assert submit.status_code == 404
    hint = post_form(student_client, f"/results/{submission_id}/hint")
    assert hint.status_code == 404
    assert chip("MINE000001") not in student_client.get("/dashboard").data.decode()
    # The refused POST stored nothing; the old attempt is untouched.
    assert db.execute("SELECT COUNT(*) FROM submissions").fetchone() == (1,)

    # The teacher still sees the class, its assignment and the student's work.
    teacher_page = teacher_client.get(f"/teacher/class/{class_id}/zadaci").data.decode()
    assert "Zbir" in teacher_page
    submission_page = teacher_client.get(f"/teacher/submission/{submission_id}")
    assert submission_page.status_code == 200

    # Reactivating brings everything back.
    post_form(teacher_client, f"/teacher/class/{class_id}/active", {"active": "1"})
    for url in pages:
        assert student_client.get(url).status_code == 200, url


def test_db_lookups_for_students_ignore_an_inactive_class(
    db: psycopg.Connection,
) -> None:
    class_id = seed_class(db, seed_other_teacher(db))
    student = seed_student(db)
    enroll(db, student, class_id)
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db, assignment_id, student, {"visible one": "passed"}
    )
    assert get_assignment_for_student(db, assignment_id, student) is not None
    assert get_submission_summary(db, student, submission_id) is not None

    set_class_active(db, class_id, False)
    db.commit()

    assert get_assignment_for_student(db, assignment_id, student) is None
    assert get_submission_summary(db, student, submission_id) is None


# --- T-5 ---


def test_password_page_uses_the_teacher_wording_and_hides_the_password(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "2526-1a-07")

    body = logged_in_teacher.get(
        f"/teacher/class/{class_id}/student/{student_id}/password"
    ).data.decode()

    assert "Nova lozinka za učenika" in body
    assert "2526-1a-07" in body
    assert "Lozinka mora da:" in body
    assert "Najlakše se pamti" not in body  # advice for the student, not the teacher
    assert "Ponovite lozinku" in body


def test_refused_password_marks_the_rule_and_does_not_echo_the_password(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/student/{student_id}/password",
        {"password": "bad,comma!x", "confirmation": "bad,comma!x", "confirm": "1"},
    )
    body = response.data.decode()

    assert response.status_code == 400
    assert "is-broken" in body
    assert "<title>Greška: " in body
    assert "bad,comma!x" not in body


def test_password_success_says_the_student_chooses_their_own(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/student/{student_id}/password",
        {
            "password": "brand new pass",
            "confirmation": "brand new pass",
            "confirm": "1",
        },
    )
    body = response.data.decode()

    assert response.status_code == 200
    assert "Lozinka je postavljena" in body
    assert "brand new pass" not in body
