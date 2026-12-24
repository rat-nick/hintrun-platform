"""FR-67: the admin dashboard shows all-time totals of real use."""

import datetime

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    add_hint,
    make_admin,
    rate,
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, seed_student

from hintrun.admin_db import (
    AllTimeTotals,
    get_all_time_totals,
    get_language_counts,
)
from hintrun.db_queue import INVALID_TEST_FILE

TZ = "Europe/Belgrade"
# Fixed instants, so the tests do not depend on the clock. 23:30 UTC on the 14th is
# 00:30 on the 15th in Belgrade: it checks that days use the school's timezone.
MORNING = "2026-03-10 08:00:00+00"
LATE_EVENING_UTC = "2026-03-14 23:30:00+00"


@pytest.fixture
def admin(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> FlaskClient:
    make_admin(db, teacher_id_of(db, EMAIL))
    return logged_in_teacher


@pytest.fixture
def assignment(admin: FlaskClient, db: psycopg.Connection) -> tuple[int, int]:
    """(assignment_id, student_id) of the admin's own class."""
    class_id, student_id = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "2526-1a-99"
    )
    return seed_assignment(db, class_id), student_id


def totals(db: psycopg.Connection) -> AllTimeTotals:
    return get_all_time_totals(db, TZ)


def stamp(
    db: psycopg.Connection,
    submission_id: int,
    created: str,
    took_s: float | None,
    status: str | None = None,
) -> None:
    db.execute(
        "UPDATE submissions SET created_at = %(c)s::timestamptz, "
        "finished_at = CASE WHEN %(s)s::float8 IS NULL THEN NULL "
        "ELSE %(c)s::timestamptz + make_interval(secs => %(s)s::float8) END, "
        "status = COALESCE(%(st)s, status) WHERE id = %(id)s",
        {"c": created, "s": took_s, "st": status, "id": submission_id},
    )
    db.commit()


def submit_at(
    db: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    created: str,
    took_s: float | None = 1.0,
    status: str = "done",
) -> int:
    submission_id = seed_submission(
        db, assignment_id, student_id, {"visible one": "passed"}
    )
    stamp(db, submission_id, created, took_s, status)
    return submission_id


# --- usage ---


def test_a_registered_student_who_never_submitted_is_not_counted(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    seed_student(db, username="2526-1a-98")
    submit_at(db, assignment_id, student_id, MORNING)
    submit_at(db, assignment_id, student_id, MORNING)

    result = totals(db)

    assert result.students_submitted == 1
    assert result.students_registered == 2


def test_classes_and_assignments_without_submissions_are_not_counted(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    row = db.execute(
        "SELECT class_id FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row is not None
    seed_assignment(db, row[0])  # a second assignment nobody submitted to
    other_class, _ = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000002", "2526-1a-97"
    )
    seed_assignment(db, other_class)
    submit_at(db, assignment_id, student_id, MORNING)

    result = totals(db)

    assert (result.teachers, result.classes, result.assignments) == (1, 1, 1)


def test_archived_assignments_still_count(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit_at(db, assignment_id, student_id, MORNING)
    db.execute(
        "UPDATE assignments SET open = FALSE, archived_at = NOW() WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    assert totals(db).assignments == 1


def test_first_submission_and_days_use_the_school_timezone(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit_at(db, assignment_id, student_id, LATE_EVENING_UTC)
    submit_at(db, assignment_id, student_id, "2026-03-15 10:00:00+00")
    submit_at(db, assignment_id, student_id, "2026-03-20 10:00:00+00")

    result = totals(db)

    # 23:30 UTC on the 14th is already the 15th in Belgrade: two days, not three.
    assert result.first_submission == datetime.date(2026, 3, 15)
    assert result.days_with_submissions == 2


# --- volume ---


def test_test_cases_run_leave_out_what_did_not_run(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit_at(db, assignment_id, student_id, MORNING)
    built = seed_submission(
        db,
        assignment_id,
        student_id,
        {"visible one": "failed", "SECRET_HIDDEN_CASE": "passed"},
    )
    stamp(db, built, MORNING, 1.0)
    broken = seed_submission(
        db, assignment_id, student_id, {"visible one": "compile_error"}
    )
    stamp(db, broken, MORNING, 1.0)
    seed_submission(db, assignment_id, student_id)  # still queued: not checked

    result = totals(db)

    assert result.submissions_checked == 3
    assert result.test_cases_run == 3  # 1 + 2; the compile error is not a case run


def test_submissions_are_counted_per_language(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit_at(db, assignment_id, student_id, MORNING)
    nasm = submit_at(db, assignment_id, student_id, MORNING)
    other = submit_at(db, assignment_id, student_id, MORNING)
    db.execute(
        "UPDATE submissions SET language = 'nasm' WHERE id IN (%s, %s)", (nasm, other)
    )
    db.commit()

    counts = [(c.language, c.submissions) for c in get_language_counts(db)]

    assert counts == [("nasm", 2), ("python", 1)]


def test_the_page_names_languages_when_there_is_a_choice(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit_at(db, assignment_id, student_id, MORNING)

    page = admin.get("/admin/statistika").data.decode()

    # The repo config has Python and NASM.
    assert "Proverenih predaja po jeziku" in page
    assert "Python: 1" in page


# --- load ---


def test_busiest_day_and_minute(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    for created in (
        "2026-03-10 08:00:10+00",
        "2026-03-10 08:00:50+00",
        "2026-03-10 08:01:05+00",
        "2026-03-11 08:00:00+00",
    ):
        submit_at(db, assignment_id, student_id, created)

    result = totals(db)

    assert result.busiest_day == datetime.date(2026, 3, 10)
    assert result.busiest_day_submissions == 3
    assert result.busiest_minute_submissions == 2


def test_turnaround_median_and_p95_count_only_checked_submissions(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    for took in (1, 2, 3, 4, 5):
        submit_at(db, assignment_id, student_id, MORNING, took_s=took)
    submit_at(db, assignment_id, student_id, MORNING, took_s=500, status="failed")

    result = totals(db)

    assert result.turnaround_median_s == 3
    assert result.turnaround_p95_s == pytest.approx(4.8)


# --- reliability ---


def test_share_checked_is_rounded_down_so_100_means_no_failure(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    first = submit_at(db, assignment_id, student_id, MORNING)
    # 998 copies in one statement: inserting them one by one took 6 seconds.
    db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status, "
        "created_at, started_at, finished_at) "
        "SELECT assignment_id, student_id, code, status, created_at, started_at, "
        "finished_at FROM submissions, generate_series(1, 998) WHERE id = %s",
        (first,),
    )
    db.commit()
    assert totals(db).checked_share_permille == 1000

    submit_at(db, assignment_id, student_id, MORNING, status="failed")

    result = totals(db)
    assert result.failed_submissions == 1
    assert result.checked_share_permille == 999
    submit_at(db, assignment_id, student_id, MORNING)
    submit_at(db, assignment_id, student_id, MORNING)
    # 1001 of 1002 is 99.9002%; never rounded up.
    assert totals(db).checked_share_permille == 999
    assert "99.9%" in admin.get("/admin/statistika").data.decode()


def test_a_teachers_broken_test_file_is_not_a_system_failure(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit_at(db, assignment_id, student_id, MORNING)
    broken = submit_at(db, assignment_id, student_id, MORNING, status="failed")
    db.execute(
        "UPDATE submissions SET error_reason = %s WHERE id = %s",
        (INVALID_TEST_FILE, broken),
    )
    db.commit()

    result = totals(db)

    assert result.failed_submissions == 0
    assert result.checked_share_permille == 1000


def test_a_case_the_container_never_reached_was_not_run(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    killed = seed_submission(
        db, *assignment, {"visible one": "tle", "SECRET_HIDDEN_CASE": "tle"}
    )
    db.execute(
        "UPDATE test_results SET duration_ms = 0 "
        "WHERE submission_id = %s AND test_name = 'SECRET_HIDDEN_CASE'",
        (killed,),
    )
    db.commit()

    assert totals(db).test_cases_run == 1


# --- hints ---


def test_hints_by_outcome_ratings_and_cost(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    # A submission has at most one hint.
    ids = [submit_at(db, assignment_id, student_id, MORNING) for _ in range(4)]
    shown = add_hint(db, ids[0], "shown")
    other = add_hint(db, ids[1], "shown")
    add_hint(db, ids[2], "rejected")
    add_hint(db, ids[3], "failed")
    db.execute(
        "UPDATE hints SET cost = 0.0125, currency = 'EUR' WHERE id IN (%s, %s)",
        (shown, other),
    )
    db.commit()
    rate(db, shown, student_id, "helpful")
    rate(db, other, student_id, "not_helpful")
    third = seed_student(db, username="2526-1a-96")
    rate(db, other, third, "not_helpful")

    result = totals(db)

    assert (result.hints_shown, result.hints_blocked, result.hints_failed) == (2, 1, 1)
    assert (result.ratings_helpful, result.ratings_total) == (1, 3)
    assert result.helpful_share_pct == 33
    assert float(result.hint_cost) == pytest.approx(0.025)


# --- the page ---


def test_the_page_shows_the_section_and_no_student_name_or_username(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit_at(db, assignment_id, student_id, MORNING)
    row = db.execute(
        "SELECT name FROM students WHERE id = %s", (student_id,)
    ).fetchone()
    assert row is not None

    page = admin.get("/admin/statistika").data.decode()

    assert "Od početka rada (10. 03. 2026.)" in page
    assert "Učenika koji su predali" in page
    assert "2526-1a-99" not in page
    assert str(row[0]) not in page


def test_a_teacher_who_is_not_admin_does_not_get_it(
    logged_in_teacher: FlaskClient,
) -> None:
    assert logged_in_teacher.get("/admin/").status_code == 404


def test_with_no_data_the_page_renders_with_dashes(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    result = totals(db)
    response = admin.get("/admin/statistika")
    page = response.data.decode()

    assert response.status_code == 200
    assert result.checked_share_permille is None
    assert result.helpful_share_pct is None
    assert result.turnaround_median_s is None
    assert result.busiest_day is None
    assert result.first_submission is None
    assert "Od početka rada</h2>" in page
    assert 'Provereno bez greške sistema</dt><dd class="hr-metric__value">–' in page  # noqa: RUF001 - the page shows an en dash
