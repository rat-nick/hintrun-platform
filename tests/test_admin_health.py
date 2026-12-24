"""FR-111: the admin's health tiles on Pregled, their thresholds and Danas."""

import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    add_hint,
    make_admin,
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from test_admin_hint_service import request_hint
from web_helpers import EMAIL

from hintrun.admin_db import (
    CheckTile,
    HintTile,
    get_check_tile,
    get_hint_tile,
    get_today_counts,
)
from hintrun.admin_health import (
    HINTS_OFF,
    OK,
    PROBLEM,
    UNDER_CAP,
    WARN,
    cap_reached_on,
    check_status,
    check_tile,
    cost_status,
    cost_tile,
    hint_tile,
    thresholds_line,
)
from hintrun.config import load_settings

TZ = "Europe/Belgrade"
TIMEOUT_S = 60
CONFIG = load_settings().admin


@pytest.fixture
def admin(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> FlaskClient:
    make_admin(db, teacher_id_of(db, EMAIL))
    return logged_in_teacher


@pytest.fixture
def assignment(admin: FlaskClient, db: psycopg.Connection) -> tuple[int, int]:
    """(assignment_id, student_id), the student named Test Ucenik by the helper."""
    class_id, student_id = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "2526-1a-99"
    )
    return seed_assignment(db, class_id), student_id


def hint_state(db: psycopg.Connection) -> HintTile:
    return get_hint_tile(
        db,
        TZ,
        TIMEOUT_S,
        CONFIG.hint_wait_problem_s,
        CONFIG.hint_problem_window_s,
    )


# --- Provera predaja ---


@pytest.mark.parametrize(
    ("waiting_s", "expected"),
    [
        (None, OK),
        (CONFIG.check_wait_warn_s, OK),
        (CONFIG.check_wait_warn_s + 0.1, WARN),
        (CONFIG.check_wait_problem_s, WARN),
        (CONFIG.check_wait_problem_s + 0.1, PROBLEM),
    ],
)
def test_the_queue_status_changes_just_above_each_threshold(
    waiting_s: float | None, expected: object
) -> None:
    assert check_status(waiting_s, CONFIG) == expected


def test_the_check_tile_counts_the_queue_and_the_last_hour(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    queued = seed_submission(db, *assignment)
    done = seed_submission(db, *assignment, {"t": "passed"})
    db.execute(
        "UPDATE submissions SET created_at = NOW() - INTERVAL '30 seconds' WHERE id = %s",
        (queued,),
    )
    db.execute(
        "UPDATE submissions SET created_at = NOW() - INTERVAL '10 seconds', "
        "finished_at = NOW() - INTERVAL '4 seconds' WHERE id = %s",
        (done,),
    )
    db.commit()

    tile = get_check_tile(db)

    assert tile.queued == 1
    assert tile.oldest_queued_s is not None and 29 < tile.oldest_queued_s < 40
    assert tile.median_s_1h == pytest.approx(6, abs=0.5)
    assert (
        tile.since_last_finished_s is not None and 3 < tile.since_last_finished_s < 10
    )


# --- Saveti ---


def test_a_request_from_this_morning_is_not_a_problem(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    request_hint(db, *assignment, "5 hours")

    tile = hint_state(db)

    assert tile.unanswered_today >= 0
    assert tile.stalled == 0
    assert hint_tile(tile, CONFIG, 0).status == OK


@pytest.mark.parametrize(
    ("asked_ago", "stalled"),
    [
        ("4 minutes 50 seconds", 0),  # not yet waiting longer than 5 min
        ("5 minutes 10 seconds", 1),
        ("29 minutes", 1),
        ("31 minutes", 0),  # outside the 30 min window
    ],
)
def test_a_hint_request_is_a_problem_only_inside_the_window_and_past_the_wait(
    db: psycopg.Connection,
    assignment: tuple[int, int],
    asked_ago: str,
    stalled: int,
) -> None:
    request_hint(db, *assignment, asked_ago)

    tile = hint_state(db)

    assert tile.stalled == stalled
    expected = PROBLEM if stalled else OK
    assert hint_tile(tile, CONFIG, 0).status == expected


def test_the_hint_tile_reports_the_oldest_request_and_the_last_hint(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    # "Today" starts at local midnight: a request hours old is yesterday's before dawn
    # (this test failed at 00:19). Three minutes is past the page's 60 s wait.
    if datetime.datetime.now(ZoneInfo(TZ)).time() < datetime.time(0, 5):
        pytest.skip("too close to midnight for a request of today minutes old")
    request_hint(db, *assignment, "3 minutes")
    answered = request_hint(db, *assignment, "10 seconds")
    add_hint(db, answered, "shown")
    db.execute("UPDATE hints SET created_at = NOW() - INTERVAL '4 seconds'")
    db.commit()

    tile = hint_state(db)

    assert tile.unanswered_today == 1
    assert tile.oldest_unanswered_s is not None and tile.oldest_unanswered_s > 170
    assert tile.wait_median_s == pytest.approx(6, abs=0.5)
    assert tile.since_last_hint_s is not None and tile.since_last_hint_s < 10


# --- AI trošak ---

CAP = Decimal(10)


@pytest.mark.parametrize(
    ("spent", "expected"),
    [
        (Decimal("7.9"), UNDER_CAP),
        (Decimal(8), UNDER_CAP),
        (Decimal("8.1"), WARN),
        (Decimal(10), WARN),
    ],
)
def test_the_cost_status_changes_above_the_warning_share(
    spent: Decimal, expected: object
) -> None:
    assert cost_status(spent, CAP, CONFIG) == expected


def test_a_cap_of_zero_says_hints_are_off() -> None:
    tile = cost_tile(Decimal(0), Decimal(0), "USD", datetime.date(2026, 12, 10), CONFIG)

    assert tile.status == HINTS_OFF
    assert "isključeni" in tile.big_note
    assert tile.share is None


def test_the_cap_is_projected_at_the_months_average_daily_rate() -> None:
    day = datetime.date(2026, 12, 10)

    assert cap_reached_on(Decimal(5), CAP, day) == datetime.date(2026, 12, 20)
    # 10 days gave 1: the cap would come on day 100, not this month.
    assert cap_reached_on(Decimal(1), CAP, day) is None
    assert cap_reached_on(Decimal(0), CAP, day) is None


def test_the_cost_tile_has_a_bar_and_the_rule_for_the_cap() -> None:
    tile = cost_tile(Decimal(5), CAP, "USD", datetime.date(2026, 12, 10), CONFIG)

    assert tile.share == 50
    assert "20. decembra" in tile.lines[0]
    assert "Na limitu se saveti isključuju do 1. u mesecu" in tile.lines[1]


# --- the page ---


def test_the_thresholds_line_states_the_configured_values() -> None:
    line = thresholds_line(CONFIG)

    for value in ("5 min", "60 s", "80%", "15 s"):
        assert value in line


def test_every_status_is_an_icon_and_a_word(admin: FlaskClient) -> None:
    html = admin.get("/admin/").get_data(as_text=True)

    assert html.count("hr-health__tile ") == 3
    assert "Radi normalno" in html
    assert "Ispod limita" in html or "Isključeno" in html
    assert 'class="hr-icon i i-circle-check" aria-hidden="true"' in html
    assert "Problem: savet čeka duže od" in html


def test_pregled_has_no_student_name_or_username(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    db.execute(
        "UPDATE students SET name = 'Zlatomir Qvistling' WHERE id = %s",
        (assignment[1],),
    )
    db.commit()
    row = db.execute(
        "SELECT username, name FROM students WHERE id = %s", (assignment[1],)
    ).fetchone()
    assert row is not None
    request_hint(db, *assignment, "6 minutes")
    submission = seed_submission(db, *assignment, {"t": "failed"})
    add_hint(db, submission, "shown")

    for path in ("/admin/", "/admin/pregled/stanje"):
        html = admin.get(path).get_data(as_text=True)
        assert row[0] not in html
        for part in str(row[1]).split():
            assert part not in html


def test_pregled_refreshes_itself_and_its_fragment_is_the_body(
    admin: FlaskClient,
) -> None:
    page = admin.get("/admin/").get_data(as_text=True)
    fragment = admin.get("/admin/pregled/stanje").get_data(as_text=True)

    assert f'hx-trigger="every {CONFIG.refresh_s}s [document.visibilityState==' in page
    assert "Ažurirano u" in fragment
    assert "<html" not in fragment


# --- Danas ---


def test_danas_counts_today_in_active_courses_only(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    assignment_id, student_id = assignment
    shown = seed_submission(db, assignment_id, student_id, {"t": "failed"})
    seed_submission(db, assignment_id, student_id, {"t": "passed"})
    add_hint(db, shown, "shown")
    add_hint(
        db, seed_submission(db, assignment_id, student_id, {"t": "failed"}), "rejected"
    )
    old = seed_submission(db, assignment_id, student_id, {"t": "failed"})
    db.execute(
        "UPDATE submissions SET created_at = NOW() - INTERVAL '3 days' WHERE id = %s",
        (old,),
    )
    db.commit()

    today = get_today_counts(db, TZ)

    assert (today.students, today.students_in_courses) == (1, 1)
    assert today.submissions == 3
    assert today.hints_shown == 1
    assert (today.courses, today.active_courses) == (1, 1)

    db.execute("UPDATE classes SET active = FALSE")
    db.commit()
    closed = get_today_counts(db, TZ)
    assert (closed.submissions, closed.students, closed.active_courses) == (0, 0, 0)


def test_tiles_with_no_history_say_so_in_a_whole_sentence() -> None:
    checks = check_tile(CheckTile(0, None, None, None), CONFIG)
    hints = hint_tile(HintTile(0, None, None, None, 0), CONFIG, shown_today=0)
    assert "Još nijedna provera nije završena" in checks.lines
    assert "Još nijedan savet nije prikazan" in hints.lines
