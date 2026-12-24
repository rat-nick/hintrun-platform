"""FR-68: activity per day, recent activity, never-logged-in and languages on the admin
dashboard.

Timestamps are derived from the school's day in SQL (noon of "n days ago"), so the
tests do not depend on the clock: not near midnight, on DST days or at a month's end.
"""

import datetime
from decimal import Decimal

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask.testing import FlaskClient
from staff_helpers import (
    add_hint,
    enroll,
    make_admin,
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, seed_class, seed_student, seed_teacher

from hintrun.admin_db import (
    DailyActivity,
    get_daily_activity,
    get_language_outcomes,
    get_recent_activity,
)
from hintrun.admin_routes import language_rows, share_pct, unusual_days
from hintrun.config import load_settings
from hintrun.db_queue import INVALID_TEST_FILE

TZ = "Europe/Belgrade"
DAYS = 30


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


def school_time(
    db: psycopg.Connection, days_ago: int, at: str = "12:00"
) -> datetime.datetime:
    """`at` o'clock on the school's day `days_ago` days back, as a timestamptz."""
    row = db.execute(
        "SELECT ((now() AT TIME ZONE %s)::date - %s + %s::time) AT TIME ZONE %s",
        (TZ, days_ago, at, TZ),
    ).fetchone()
    assert row is not None
    result: datetime.datetime = row[0]
    return result


def local_day(db: psycopg.Connection, days_ago: int) -> datetime.date:
    row = db.execute(
        "SELECT (now() AT TIME ZONE %s)::date - %s", (TZ, days_ago)
    ).fetchone()
    assert row is not None
    result: datetime.date = row[0]
    return result


def submit(
    db: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    days_ago: int,
    outcomes: dict[str, str] | None = None,
    status: str = "done",
    wait_s: float | None = 1.0,
    error_reason: str | None = None,
    at: str = "12:00",
) -> int:
    submission_id = seed_submission(
        db, assignment_id, student_id, outcomes or {"visible one": "passed"}
    )
    created = school_time(db, days_ago, at)
    db.execute(
        "UPDATE submissions SET created_at = %(c)s, status = %(st)s, "
        "error_reason = %(er)s, "
        "started_at = CASE WHEN %(w)s::float8 IS NULL THEN NULL "
        "ELSE %(c)s + make_interval(secs => %(w)s::float8) END WHERE id = %(id)s",
        {
            "c": created,
            "st": status,
            "er": error_reason,
            "w": wait_s,
            "id": submission_id,
        },
    )
    db.commit()
    return submission_id


def hint_on(
    db: psycopg.Connection, submission_id: int, days_ago: int, cost: str
) -> None:
    hint_id = add_hint(db, submission_id, "shown")
    db.execute(
        "UPDATE hints SET created_at = %s, cost = %s, currency = 'USD' WHERE id = %s",
        (school_time(db, days_ago), Decimal(cost), hint_id),
    )
    db.commit()


def activity(db: psycopg.Connection) -> dict[datetime.date, DailyActivity]:
    return {d.day: d for d in get_daily_activity(db, TZ, DAYS)}


def activity_row(day: datetime.date, hints: int, cost: str) -> DailyActivity:
    return DailyActivity(
        day=day,
        students=0,
        submissions=0,
        wait_p95_s=None,
        failed=0,
        hints=hints,
        cost=Decimal(cost),
    )


# --- per day ---


def test_a_day_with_submissions_and_no_hint_is_listed(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit(db, assignment_id, student_id, days_ago=2)

    row = activity(db)[local_day(db, 2)]

    assert (row.submissions, row.students, row.hints, row.cost) == (1, 1, 0, Decimal(0))


def test_a_day_with_only_hints_is_listed(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    on_day_zero = submit(db, assignment_id, student_id, days_ago=0)
    hint_on(db, on_day_zero, days_ago=3, cost="0.25")

    row = activity(db)[local_day(db, 3)]

    assert (row.submissions, row.hints, row.cost) == (0, 1, Decimal("0.25"))
    assert row.wait_p95_s is None


def test_the_window_is_today_and_the_29_days_before(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit(db, assignment_id, student_id, days_ago=0)
    submit(db, assignment_id, student_id, days_ago=29)
    submit(db, assignment_id, student_id, days_ago=30)

    days = activity(db)

    assert set(days) == {local_day(db, 0), local_day(db, 29)}


def test_a_late_evening_submission_belongs_to_the_schools_day(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    # 23:30 in Belgrade is 22:30 or 21:30 UTC: still the same school day.
    submit(db, assignment_id, student_id, days_ago=5, at="23:30")
    submit(db, assignment_id, student_id, days_ago=4, at="00:30")

    days = activity(db)

    assert days[local_day(db, 5)].submissions == 1
    assert days[local_day(db, 4)].submissions == 1


def test_a_day_counts_students_submissions_waits_and_system_failures(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    other_student = seed_student(db, username="2526-1a-98")
    for wait in (1, 2, 3, 4, 5):
        submit(db, assignment_id, student_id, days_ago=1, wait_s=wait)
    submit(db, assignment_id, other_student, days_ago=1, wait_s=None)  # never started
    submit(db, assignment_id, student_id, days_ago=1, status="failed", wait_s=1)
    submit(
        db,
        assignment_id,
        student_id,
        days_ago=1,
        status="failed",
        error_reason=INVALID_TEST_FILE,
        wait_s=1,
    )

    row = activity(db)[local_day(db, 1)]

    assert row.submissions == 8
    assert row.students == 2
    assert row.failed == 1  # the teacher's broken test file is not the system's
    # The 7 waits that started: 1, 1, 1, 2, 3, 4, 5. 95th percentile, interpolated.
    assert row.wait_p95_s == pytest.approx(4.7)


def test_days_come_newest_first(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit(db, assignment_id, student_id, days_ago=6)
    submit(db, assignment_id, student_id, days_ago=1)

    days = [d.day for d in get_daily_activity(db, TZ, DAYS)]

    assert days == [local_day(db, 1), local_day(db, 6)]


# --- unusual cost ---


def test_days_without_hints_do_not_change_the_median_or_get_flagged() -> None:
    base = datetime.date(2026, 11, 20)
    with_hints = [
        activity_row(base, 5, "0.50"),
        activity_row(base - datetime.timedelta(days=1), 1, "0.10"),
        activity_row(base - datetime.timedelta(days=2), 1, "0.10"),
    ]
    only_submissions = [
        activity_row(base - datetime.timedelta(days=n), 0, "0") for n in range(3, 20)
    ]

    # Median of the days with hints is 0.10, so only the first is above 0.20. Seventeen
    # days with no hint would drag a median over all days down to 0.
    assert unusual_days(with_hints + only_submissions) == {base}
    assert unusual_days(only_submissions) == set()


# --- recent activity ---


def test_students_and_classes_in_7_and_30_days(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    other_class = seed_class(db, teacher_id=teacher_id_of(db, EMAIL), code="OTHER00001")
    other_assignment = seed_assignment(db, other_class)
    other_student = seed_student(db, username="2526-1a-98")
    submit(db, assignment_id, student_id, days_ago=6)  # in the 7 days
    submit(db, other_assignment, other_student, days_ago=7)  # only in the 30
    submit(db, other_assignment, other_student, days_ago=29)
    submit(db, other_assignment, other_student, days_ago=30)  # in neither

    result = get_recent_activity(db, TZ, 7, 30)

    assert (result.students_7d, result.classes_7d) == (1, 1)
    assert (result.students_30d, result.classes_30d) == (2, 2)


def test_never_logged_in_counts_students_of_active_classes_once(
    db: psycopg.Connection,
) -> None:
    teacher_id = seed_teacher(db)
    first = seed_class(db, teacher_id=teacher_id, code="CLASS00001")
    second = seed_class(db, teacher_id=teacher_id, code="CLASS00002")
    inactive = seed_class(db, teacher_id=teacher_id, code="CLASS00003")
    db.execute("UPDATE classes SET active = FALSE WHERE id = %s", (inactive,))
    in_two_classes = seed_student(db, username="2526-1a-01")
    logged_in = seed_student(db, username="2526-1a-02")
    only_in_inactive = seed_student(db, username="2526-1a-03")
    enroll(db, in_two_classes, first)
    enroll(db, in_two_classes, second)
    enroll(db, logged_in, first)
    enroll(db, only_in_inactive, inactive)
    db.execute("UPDATE students SET last_login = NOW() WHERE id = %s", (logged_in,))
    db.commit()

    result = get_recent_activity(db, TZ, 7, 30)

    assert (result.never_logged_in, result.enrolled_in_active) == (1, 2)


# --- languages ---


def set_language(db: psycopg.Connection, submission_id: int, name: str) -> None:
    db.execute(
        "UPDATE submissions SET language = %s WHERE id = %s", (name, submission_id)
    )
    db.commit()


@pytest.mark.parametrize(
    ("outcome", "field"),
    [
        ("compile_error", "with_compile_error"),
        ("tle", "with_timeout"),
        ("mle", "with_memory"),
        ("correct_mle", "with_memory"),
    ],
)
def test_each_outcome_kind_is_counted_once_per_submission(
    db: psycopg.Connection, assignment: tuple[int, int], outcome: str, field: str
) -> None:
    assignment_id, student_id = assignment
    # Two cases hit by the same kind: still one submission.
    submit(
        db,
        assignment_id,
        student_id,
        days_ago=1,
        outcomes={"a": outcome, "b": outcome, "c": "passed"},
    )
    submit(db, assignment_id, student_id, days_ago=1)  # clean

    (row,) = get_language_outcomes(db, TZ, DAYS)

    assert (row.submissions, row.checked) == (2, 2)
    assert getattr(row, field) == 1
    others = {"with_compile_error", "with_timeout", "with_memory"} - {field}
    assert all(getattr(row, other) == 0 for other in others)


@pytest.mark.parametrize(
    ("outcome", "field"), [("tle", "with_timeout"), ("mle", "with_memory")]
)
def test_a_submission_whose_container_was_stopped_counts(
    db: psycopg.Connection, assignment: tuple[int, int], outcome: str, field: str
) -> None:
    # The sandbox stores every case it got no result for with 0 ms, the case that
    # caused the stop included (sandbox._unfinished_result).
    submission_id = submit(
        db, *assignment, days_ago=1, outcomes={"a": outcome, "b": outcome}
    )
    db.execute(
        "UPDATE test_results SET duration_ms = 0 WHERE submission_id = %s",
        (submission_id,),
    )
    db.commit()

    (row,) = get_language_outcomes(db, TZ, DAYS)

    assert getattr(row, field) == 1


def test_failed_submissions_have_no_outcomes_and_only_system_failures_count(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit(db, assignment_id, student_id, days_ago=1, status="failed")
    submit(
        db,
        assignment_id,
        student_id,
        days_ago=1,
        status="failed",
        error_reason=INVALID_TEST_FILE,
    )
    submit(db, assignment_id, student_id, days_ago=40)  # outside the 30 days

    (row,) = get_language_outcomes(db, TZ, DAYS)

    assert (row.submissions, row.failed, row.checked) == (2, 1, 0)


def test_languages_are_listed_separately_and_the_most_used_first(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit(db, assignment_id, student_id, days_ago=1)
    for _ in range(2):
        nasm = submit(db, assignment_id, student_id, days_ago=1)
        set_language(db, nasm, "nasm")

    rows = get_language_outcomes(db, TZ, DAYS)

    assert [(r.language, r.submissions) for r in rows] == [("nasm", 2), ("python", 1)]


def test_a_language_no_longer_configured_is_still_listed(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    old = submit(db, assignment_id, student_id, days_ago=1)
    set_language(db, old, "cobol")

    rows = language_rows(db, load_settings(REPO_CONFIG), TZ)

    assert len(rows) == 1
    assert "cobol" in rows[0].label.lower()


def test_with_one_language_no_language_rows(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit(db, assignment_id, student_id, days_ago=1)
    settings = load_settings(REPO_CONFIG)
    python_only = settings.model_copy(
        update={"languages": {"python": settings.languages["python"]}}
    )

    assert language_rows(db, python_only, TZ) == []


@pytest.mark.parametrize(
    ("part", "whole", "expected"),
    [(1, 3, 33), (2, 3, 66), (3, 3, 100), (0, 5, 0), (0, 0, None)],
)
def test_shares_round_down_and_are_none_without_a_denominator(
    part: int, whole: int, expected: int | None
) -> None:
    assert share_pct(part, whole) == expected


# --- the page ---


def test_the_page_shows_days_languages_and_activity_without_student_names(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submission_id = submit(
        db, assignment_id, student_id, days_ago=1, outcomes={"a": "compile_error"}
    )
    hint_on(db, submission_id, days_ago=1, cost="0.0100")

    page = admin.get("/admin/statistika").data.decode()

    assert "Po danima" in page
    assert local_day(db, 1).strftime("%d. %m. %Y.") in page
    assert "Po jezicima" in page
    for section_id in ("dan-h", "po-jezicima"):  # ticket 153: on Statistika
        assert f'id="{section_id}"' in page
    assert "100% (1)" in page  # compile errors, python row
    assert "Ko koristi sistem" in page
    assert "0.0100" in page
    assert "2526-1a-99" not in page
    assert "Student One" not in page


def test_only_the_admin_sees_the_activity(
    logged_in_teacher: FlaskClient,
) -> None:
    assert logged_in_teacher.get("/admin/").status_code == 404


def test_without_any_data_the_page_renders_with_dashes(admin: FlaskClient) -> None:
    response = admin.get("/admin/statistika")
    page = response.data.decode()

    assert response.status_code == 200
    assert "Nema predaja ni saveta u poslednjih 30 dana." in page
    assert "Po jezicima" not in page  # no submissions, so no rows
    assert "Ko koristi sistem" in page
    assert "od 0 učenika u aktivnim kursevima" in page


def test_a_language_with_nothing_checked_shows_dashes_not_zero_percent(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    submit(db, assignment_id, student_id, days_ago=1, status="failed")

    page = admin.get("/admin/statistika").data.decode()

    assert "Po jezicima" in page
    assert "0% (0)" not in page
    assert 'data-label="Greška pri prevođenju" class="hr-num">\N{EN DASH}' in page
