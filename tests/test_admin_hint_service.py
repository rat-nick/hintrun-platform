"""FR-66: the admin dashboard shows unanswered hint requests, the hint wait, and this
month's ratings."""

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
from web_helpers import EMAIL

from hintrun.admin_db import HintService, get_hint_service, get_rating_counts

TZ = "Europe/Belgrade"
TIMEOUT_S = 60
ALARM = 'hr-metric--alarm" id="bez-odgovora-danas"'


@pytest.fixture
def admin(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> FlaskClient:
    make_admin(db, teacher_id_of(db, EMAIL))
    return logged_in_teacher


@pytest.fixture
def assignment(admin: FlaskClient, db: psycopg.Connection) -> tuple[int, int]:
    """(assignment_id, student_id)."""
    class_id, student_id = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "2526-1a-99"
    )
    return seed_assignment(db, class_id), student_id


def request_hint(
    db: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    asked_ago: str,
) -> int:
    """A failing submission whose hint was requested `asked_ago` ago (a SQL interval)."""
    submission_id = seed_submission(
        db, assignment_id, student_id, {"visible one": "failed"}
    )
    db.execute(
        "UPDATE submissions SET finished_at = NOW(), "
        "hint_requested_at = NOW() - %s::interval WHERE id = %s",
        (asked_ago, submission_id),
    )
    db.commit()
    return submission_id


def solve(
    db: psycopg.Connection, assignment_id: int, student_id: int, finished_ago: str
) -> None:
    """A passing submission that finished `finished_ago` ago (a SQL interval)."""
    submission_id = seed_submission(
        db, assignment_id, student_id, {"visible one": "passed"}
    )
    db.execute(
        "UPDATE submissions SET finished_at = NOW() - %s::interval WHERE id = %s",
        (finished_ago, submission_id),
    )
    db.commit()


def service(db: psycopg.Connection) -> HintService:
    return get_hint_service(db, TZ, TIMEOUT_S)


# --- unanswered requests ---


def test_an_old_request_without_a_hint_is_counted_today_and_in_seven_days(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    request_hint(db, *assignment, "2 minutes")

    result = service(db)

    assert (result.unanswered_today, result.unanswered_7d) == (1, 1)


def test_a_request_from_two_days_ago_counts_only_in_the_seven_days(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    request_hint(db, *assignment, "50 hours")
    request_hint(db, *assignment, "8 days")  # outside the window

    result = service(db)

    assert result.unanswered_today == 0
    assert result.unanswered_7d == 1


def test_a_request_still_inside_the_timeout_is_not_counted(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    request_hint(db, *assignment, "10 seconds")

    result = service(db)

    assert (result.unanswered_today, result.unanswered_7d) == (0, 0)


def test_a_request_moot_because_the_student_solved_it_is_not_counted(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    request_hint(db, assignment_id, student_id, "5 minutes")
    solve(db, assignment_id, student_id, "4 minutes 30 seconds")

    assert service(db).unanswered_7d == 0


def test_a_request_is_unanswered_even_if_the_student_solved_it_after_the_wait(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    request_hint(db, assignment_id, student_id, "30 minutes")
    solve(db, assignment_id, student_id, "10 minutes")

    assert service(db).unanswered_7d == 1


def test_a_request_with_a_hint_row_is_answered_even_when_the_hint_failed(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    shown = request_hint(db, *assignment, "5 minutes")
    failed = request_hint(db, *assignment, "5 minutes")
    add_hint(db, shown, "shown")
    add_hint(db, failed, "failed")

    assert service(db).unanswered_7d == 0


def test_a_request_whose_hint_is_being_generated_is_not_counted(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    generating = request_hint(db, *assignment, "2 minutes")
    abandoned = request_hint(db, *assignment, "2 minutes")  # its thread died
    for submission_id, lease in (
        (generating, "10 seconds"),
        (abandoned, "-10 seconds"),
    ):
        db.execute(
            "UPDATE submissions SET hint_locked_until = NOW() + %s::interval "
            "WHERE id = %s",
            (lease, submission_id),
        )
    db.commit()

    assert service(db).unanswered_7d == 1


def test_a_submission_nobody_asked_a_hint_for_is_not_counted(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    seed_submission(db, *assignment, {"visible one": "failed"})

    assert service(db).unanswered_7d == 0


# --- wait ---


def test_wait_is_request_to_stored_hint_and_skips_hints_without_a_request_time(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    for wait_s in (2, 4, 6):
        submission_id = request_hint(db, *assignment, "1 hour")
        hint_id = add_hint(db, submission_id, "shown")
        db.execute(
            "UPDATE hints SET created_at = "
            "(SELECT hint_requested_at FROM submissions WHERE id = %s) "
            "+ make_interval(secs => %s) WHERE id = %s",
            (submission_id, wait_s, hint_id),
        )
    # A hint from before D47: no request time, so no wait.
    old = seed_submission(db, *assignment, {"visible one": "failed"})
    add_hint(db, old, "shown")
    db.commit()

    result = service(db)

    assert result.wait_median_s == pytest.approx(4)
    assert result.wait_p95_s == pytest.approx(5.8)


def test_no_data_means_zero_counts_and_no_wait(db: psycopg.Connection) -> None:
    result = service(db)

    assert (result.unanswered_today, result.unanswered_7d) == (0, 0)
    assert result.wait_median_s is None
    assert result.wait_p95_s is None


# --- ratings of this month ---


def test_ratings_count_only_hints_of_this_month_and_give_the_rated_share(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    hints = []
    for _ in range(4):
        submission_id = seed_submission(
            db, assignment_id, student_id, {"visible one": "failed"}
        )
        hints.append(add_hint(db, submission_id, "shown"))
    rate(db, hints[0], student_id, "helpful")
    rate(db, hints[1], student_id, "not_helpful")
    rate(db, hints[3], student_id, "helpful")  # this hint is from an earlier month
    db.execute(
        "UPDATE hints SET created_at = NOW() - INTERVAL '70 days' WHERE id = %s",
        (hints[3],),
    )
    db.commit()

    counts = get_rating_counts(db, TZ)

    assert (counts.helpful, counts.not_helpful) == (1, 1)
    assert (counts.shown_hints, counts.rated_hints) == (3, 2)


# --- the page ---


def test_the_page_marks_unanswered_requests_today_and_names_no_student(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    request_hint(db, *assignment, "2 minutes")

    body = admin.get("/admin/statistika").data.decode()

    assert ALARM in body
    assert "2526-1a-99" not in body
    assert "Student One" not in body


def test_the_page_has_no_alarm_when_nothing_is_unanswered(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    request_hint(db, *assignment, "10 seconds")

    body = admin.get("/admin/statistika").data.decode()

    assert "Zahtevi za savet" in body
    assert ALARM not in body


def test_an_empty_system_renders_with_no_share_and_no_wait(admin: FlaskClient) -> None:
    response = admin.get("/admin/statistika")
    body = response.data.decode()

    assert response.status_code == 200
    assert "Čekanje na savet, medijana" in body
    assert "nema prikazanih saveta" in body


def test_only_the_admin_gets_the_section(
    logged_in_teacher: FlaskClient, logged_in_student: FlaskClient
) -> None:
    for client in (logged_in_teacher, logged_in_student):
        response = client.get("/admin/")
        assert response.status_code == 404
        assert "Zahtevi za savet" not in response.data.decode()
