import datetime
import re
from decimal import Decimal

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask.testing import FlaskClient
from staff_helpers import (
    add_hint,
    make_admin,
    rate,
    seed_assignment,
    seed_class_with_student,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, log_in, post_form

from hintrun.admin_db import DailyActivity, get_teacher_contributions
from hintrun.admin_routes import prompt_versions, unusual_days
from hintrun.config import load_settings
from hintrun.passwords import verify_password

NEW_PASSWORD = "brand new pass"


@pytest.fixture
def admin(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> FlaskClient:
    make_admin(db, teacher_id_of(db, EMAIL))
    return logged_in_teacher


def password_hash(db: psycopg.Connection, table: str, row_id: int) -> str:
    row = db.execute(
        f"SELECT password_hash FROM {table} WHERE id = %s",  # noqa: S608 - test constant
        (row_id,),
    ).fetchone()
    assert row is not None
    return str(row[0])


# --- access ---


def test_teacher_without_the_flag_gets_404(logged_in_teacher: FlaskClient) -> None:
    assert logged_in_teacher.get("/admin/").status_code == 404


def test_student_gets_404(logged_in_student: FlaskClient) -> None:
    assert logged_in_student.get("/admin/").status_code == 404


def test_anonymous_is_sent_to_login(anon_client: FlaskClient) -> None:
    assert anon_client.get("/admin/").status_code == 302


def test_admin_gets_the_dashboard(admin: FlaskClient) -> None:
    assert admin.get("/admin/").status_code == 200


def test_the_dashboard_shows_each_languages_prompt_version(admin: FlaskClient) -> None:
    # FR-56: the prompt is per language, so the dashboard names each one's version.
    page = admin.get("/admin/statistika").data.decode()

    # FR-85: Python's English prompt next to its Serbian one.
    assert "upit v7 / python-en-v3 (Python), nasm-v2 (NASM)" in page


def test_one_language_shows_its_prompt_version_without_naming_it() -> None:
    settings = load_settings(REPO_CONFIG)
    python = settings.languages["python"]
    python_only = settings.model_copy(update={"languages": {"python": python}})
    serbian_only = settings.model_copy(
        update={
            "languages": {"python": python.model_copy(update={"hint_prompt_en": ""})}
        }
    )

    assert prompt_versions(python_only) == "v7 / python-en-v3"
    assert prompt_versions(serbian_only) == "v7"


def test_removing_the_flag_takes_effect_on_the_next_request(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    # The flag is read from the database on every request, never kept in the session.
    db.execute("UPDATE teachers SET is_admin = FALSE")
    db.commit()
    assert admin.get("/admin/").status_code == 404


def test_admin_link_is_shown_only_to_the_admin(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assert "/admin/" not in logged_in_teacher.get("/teacher/").data.decode()
    make_admin(db, teacher_id_of(db, EMAIL))
    assert "/admin/" in logged_in_teacher.get("/teacher/").data.decode()


# --- metrics ---


def test_dashboard_shows_spend_outcomes_and_queue(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "2526-1a-99"
    )
    assignment_id = seed_assignment(db, class_id)
    shown = seed_submission(db, assignment_id, student_id, {"visible one": "failed"})
    rejected = seed_submission(db, assignment_id, student_id, {"visible one": "failed"})
    seed_submission(db, assignment_id, student_id)  # still queued
    db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "leak_check_passed, leak_check_reason, cost, currency, attempts) VALUES "
        "(%s, 'a', 'visible one', 'v2', 'm', TRUE, NULL, 0.0012, 'USD', 1), "
        "(%s, 'b', 'visible one', 'v2', 'm', FALSE, 'code_block', 0.0010, 'USD', 1)",
        (shown, rejected),
    )
    db.commit()

    body = admin.get("/admin/statistika").data.decode()

    assert "0.0022" in body  # month spend
    assert "Prikazan" in body and "Odbijen" in body
    assert "blok koda" in body
    assert "50%" in body  # one of two hints shown
    # Aggregates only: no student usernames or names on the admin page.
    assert "2526-1a-99" not in body
    assert "Student One" not in body


def day(offset: int, hints: int, cost: str) -> DailyActivity:
    return DailyActivity(
        day=datetime.date(2026, 11, 20) - datetime.timedelta(days=offset),
        students=0,
        submissions=0,
        wait_p95_s=None,
        failed=0,
        hints=hints,
        cost=Decimal(cost),
    )


def test_unusual_day_is_more_than_twice_the_median() -> None:
    days = [day(0, 5, "0.50"), day(1, 1, "0.10"), day(2, 1, "0.10"), day(3, 2, "0.20")]
    # Median cost is 0.15, so the limit is 0.30: only the first day is above it.
    assert unusual_days(days) == {days[0].day}


def test_exactly_twice_the_median_is_not_unusual() -> None:
    days = [day(0, 2, "0.20"), day(1, 1, "0.10"), day(2, 1, "0.10")]
    assert unusual_days(days) == set()


def test_no_days_means_no_unusual_day() -> None:
    assert unusual_days([]) == set()


def seed_hint_days(db: psycopg.Connection, hints_per_day: list[int]) -> None:
    class_id, student_id = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "2526-1a-99"
    )
    assignment_id = seed_assignment(db, class_id)
    for days_ago, count in enumerate(hints_per_day):
        for _ in range(count):
            # hints.submission_id is unique: one submission per hint
            submission_id = seed_submission(
                db, assignment_id, student_id, {"visible one": "failed"}
            )
            db.execute(
                "INSERT INTO hints (submission_id, text, target_test, prompt_version, "
                "model, leak_check_passed, cost, currency, attempts, created_at) "
                "VALUES (%s, 'a', 'visible one', 'v2', 'm', TRUE, 0.01, 'USD', 1, "
                "NOW() - make_interval(days => %s, hours => 1))",
                (submission_id, days_ago + 1),
            )
    db.commit()


def test_dashboard_marks_the_unusual_day(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    seed_hint_days(db, [1, 1, 8, 1, 1])

    body = admin.get("/admin/statistika").data.decode()

    assert body.count('class="is-alert"') == 1
    assert "neuobičajeno" in body


def test_dashboard_marks_no_day_when_they_are_alike(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    seed_hint_days(db, [2, 2, 3, 2])

    body = admin.get("/admin/statistika").data.decode()

    assert "is-alert" not in body
    assert "neuobičajeno" not in body


# --- the stuck alarm ---


def seed_running_submission(db: psycopg.Connection, lease: str) -> None:
    class_id, student_id = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "2526-1a-99"
    )
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(db, assignment_id, student_id)
    db.execute(
        "UPDATE submissions SET status = 'running', "
        "locked_until = NOW() + %s::interval WHERE id = %s",
        (lease, submission_id),
    )
    db.commit()


def test_stuck_alarm_is_shown_when_a_lease_ran_out(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    seed_running_submission(db, "-5 minutes")

    body = admin.get("/admin/statistika").data.decode()

    assert "Red za proveru je zaglavljen" in body
    assert "hr-metric--alarm" in body


def test_no_stuck_alarm_while_a_submission_is_running_normally(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    seed_running_submission(db, "5 minutes")

    body = admin.get("/admin/statistika").data.decode()

    assert "zaglavljen" not in body
    assert "hr-metric--alarm" not in body


def test_no_stuck_alarm_on_an_empty_system(admin: FlaskClient) -> None:
    body = admin.get("/admin/statistika").data.decode()

    assert "zaglavljen" not in body
    assert "hr-metric--alarm" not in body


# --- privacy ---


def test_dashboard_shows_no_student_name_or_username(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    seed_hint_days(db, [1, 2])
    db.execute(
        "UPDATE submissions SET status = 'running', "
        "locked_until = NOW() - INTERVAL '1 minute'"
    )
    db.commit()

    body = admin.get("/admin/statistika").data.decode()

    assert "2526-1a-99" not in body
    assert "Student One" not in body


def test_add_single_student_button_is_not_offered(admin: FlaskClient) -> None:
    assert "Dodaj jednog učenika" not in admin.get("/admin/").data.decode()


# --- teacher accounts ---


def teacher_form(**overrides: str) -> dict[str, str]:
    form = {
        "name": "Nova Nastavnica",
        "email": "nova@example.com",
        "password": NEW_PASSWORD,
        "confirmation": NEW_PASSWORD,
    }
    form.update(overrides)
    return form


def test_create_teacher_who_can_then_log_in(
    admin: FlaskClient, db: psycopg.Connection, anon_client: FlaskClient
) -> None:
    response = post_form(admin, "/admin/teachers", teacher_form())

    assert response.status_code == 303
    row = db.execute(
        "SELECT name, is_admin FROM teachers WHERE email = 'nova@example.com'"
    ).fetchone()
    assert row == ("Nova Nastavnica", False)
    post_form(admin, "/logout")
    assert log_in(admin, "nova@example.com", NEW_PASSWORD).status_code == 302


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"email": ""}, "Unesite email."),
        ({"email": "no-at-sign"}, "mora imati @"),
        ({"email": EMAIL.upper()}, "već postoji"),  # emails are unique ignoring case
        ({"name": "  "}, "Unesite ime."),
        ({"confirmation": "something else"}, "ne poklapaju"),
        ({"password": "short", "confirmation": "short"}, "najmanje 8"),
    ],
)
def test_invalid_teacher_is_not_created(
    admin: FlaskClient,
    db: psycopg.Connection,
    overrides: dict[str, str],
    message: str,
) -> None:
    response = post_form(admin, "/admin/teachers", teacher_form(**overrides))

    assert response.status_code == 400
    assert message in response.data.decode()
    row = db.execute("SELECT COUNT(*) FROM teachers").fetchone()
    assert row == (1,)


def test_reset_teacher_password(admin: FlaskClient, db: psycopg.Connection) -> None:
    post_form(admin, "/admin/teachers", teacher_form())
    teacher_id = teacher_id_of(db, "nova@example.com")

    response = post_form(
        admin,
        f"/admin/teacher/{teacher_id}/password",
        {"password": "another pass", "confirmation": "another pass", "confirm": "1"},
    )

    assert response.status_code == 200
    assert verify_password(password_hash(db, "teachers", teacher_id), "another pass")


# --- any student's password ---


def test_admin_resets_any_student_by_username(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    # The student is in a class the admin does not own; the admin may still reset it.
    other = db.execute(
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES ('o@example.com', 'O', 'x') RETURNING id"
    ).fetchone()
    assert other is not None
    _, student_id = seed_class_with_student(db, other[0], "THEIRS0001", "2526-2b-03")

    response = post_form(
        admin,
        "/admin/student-password",
        {
            "username": "2526-2B-03",  # usernames match ignoring case
            "password": NEW_PASSWORD,
            "confirmation": NEW_PASSWORD,
            "confirm": "1",
        },
    )

    assert response.status_code == 303
    assert verify_password(password_hash(db, "students", student_id), NEW_PASSWORD)


def test_unknown_student_is_reported(admin: FlaskClient) -> None:
    response = post_form(
        admin,
        "/admin/student-password",
        {"username": "nobody", "password": NEW_PASSWORD, "confirmation": NEW_PASSWORD},
    )
    assert response.status_code == 400
    assert "Nema učenika" in response.data.decode()


def test_refused_forms_keep_the_typed_names_but_never_the_password(
    admin: FlaskClient,
) -> None:
    student = post_form(
        admin,
        "/admin/student-password",
        {
            "username": "nobody-0",
            "password": NEW_PASSWORD,
            "confirmation": NEW_PASSWORD,
        },
    ).data.decode()
    teacher = post_form(
        admin, "/admin/teachers", teacher_form(email="no-at-sign")
    ).data.decode()

    assert 'value="nobody-0"' in student
    assert 'value="no-at-sign"' in teacher and 'value="Nova Nastavnica"' in teacher
    assert NEW_PASSWORD not in student and NEW_PASSWORD not in teacher
    assert "Greška: " in student.split("<title>")[1].split("</title>")[0]


def test_non_admin_cannot_reset_any_student(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    _, student_id = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "2526-1a-01"
    )
    before = password_hash(db, "students", student_id)

    response = post_form(
        logged_in_teacher,
        "/admin/student-password",
        {
            "username": "2526-1a-01",
            "password": NEW_PASSWORD,
            "confirmation": NEW_PASSWORD,
        },
    )

    assert response.status_code == 404
    assert password_hash(db, "students", student_id) == before


# --- teacher contribution (FR-65) ---


def seed_better_hint(
    db: psycopg.Connection, hint_id: int, teacher_id: int, days_ago: int = 0
) -> None:
    db.execute(
        "INSERT INTO teacher_hints (hint_id, teacher_id, text, created_at) "
        "VALUES (%s, %s, 'Bolje.', NOW() - make_interval(days => %s))",
        (hint_id, teacher_id, days_ago),
    )
    db.commit()


def test_dashboard_counts_better_hints_per_teacher(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    me = teacher_id_of(db, EMAIL)
    idle = seed_other_teacher(db)
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "2526-1a-99")
    assignment_id = seed_assignment(db, class_id)
    hints = []
    for _ in range(3):
        submission = seed_submission(db, assignment_id, student_id)
        hints.append(add_hint(db, submission, "shown"))
    rate(db, hints[0], student_id, "not_helpful")
    rate(db, hints[1], student_id, "helpful")
    seed_better_hint(db, hints[0], me)  # recent, for a not-helpful hint
    seed_better_hint(db, hints[1], me, days_ago=45)  # old
    seed_better_hint(db, hints[2], me, days_ago=40)  # old

    rows = {c.id: c for c in get_teacher_contributions(db, 30)}
    assert (rows[me].total, rows[me].recent, rows[me].for_not_helpful) == (3, 1, 1)
    assert (rows[idle].total, rows[idle].recent, rows[idle].for_not_helpful) == (
        0,
        0,
        0,
    )

    body = admin.get("/admin/nalozi").data.decode()
    assert "Bolji saveti nastavnika" in body
    # Rendered columns, in order: total, recent, for not-helpful hints.
    mine = body[body.index("Bolji saveti nastavnika") :]
    mine_row = mine[mine.index("Nastavnik", mine.index("<tbody>")) :]
    cells = re.findall(r'class="hr-num">(\d+)<', mine_row)
    assert cells[:3] == ["3", "1", "1"]


def test_a_hint_rated_not_helpful_by_two_students_counts_once(
    db: psycopg.Connection,
) -> None:
    me = seed_other_teacher(db)
    class_id, first = seed_class_with_student(db, me, "TWO0000001", "2526-1a-98")
    second = seed_class_with_student(db, me, "TWO0000002", "2526-1a-97")[1]
    submission = seed_submission(db, seed_assignment(db, class_id), first)
    hint = add_hint(db, submission, "shown")
    rate(db, hint, first, "not_helpful")
    rate(db, hint, second, "not_helpful")
    seed_better_hint(db, hint, me)

    row = next(c for c in get_teacher_contributions(db, 30) if c.id == me)
    assert (row.total, row.for_not_helpful) == (1, 1)


def test_contribution_section_is_not_shown_to_a_teacher_or_student(
    logged_in_teacher: FlaskClient, logged_in_student: FlaskClient
) -> None:
    # The whole dashboard is admin-only (404), so the section is too.
    for client in (logged_in_teacher, logged_in_student):
        response = client.get("/admin/")
        assert response.status_code == 404
        assert "Bolji saveti nastavnika" not in response.data.decode()
