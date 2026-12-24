"""FR-111: Greške sistema and the Problem banner on Pregled."""

import datetime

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
from web_helpers import EMAIL

from hintrun.admin_db import get_error_groups, get_error_times
from hintrun.admin_health import error_run, problem_banner, when_text
from hintrun.config import load_settings

CONFIG = load_settings().admin
GAP = CONFIG.error_run_gap_s
DAYS = CONFIG.errors_days
NOW = datetime.datetime(2026, 12, 21, 11, 5, tzinfo=datetime.UTC)


@pytest.fixture
def admin(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> FlaskClient:
    make_admin(db, teacher_id_of(db, EMAIL))
    return logged_in_teacher


@pytest.fixture
def assignment(admin: FlaskClient, db: psycopg.Connection) -> tuple[int, int]:
    class_id, student_id = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "2526-1a-99"
    )
    return seed_assignment(db, class_id), student_id


def failed_hint(db: psycopg.Connection, assignment: tuple[int, int], ago: str) -> None:
    submission = seed_submission(db, *assignment, {"t": "failed"})
    hint_id = add_hint(db, submission, "failed")
    db.execute(
        "UPDATE hints SET created_at = NOW() - %s::interval WHERE id = %s",
        (ago, hint_id),
    )
    db.commit()


def failed_check(
    db: psycopg.Connection, assignment: tuple[int, int], reason: str, ago: str
) -> None:
    submission = seed_submission(db, *assignment)
    db.execute(
        "UPDATE submissions SET status = 'failed', error_reason = %s, "
        "finished_at = NOW() - %s::interval WHERE id = %s",
        (reason, ago, submission),
    )
    db.commit()


def test_identical_errors_are_one_row_with_first_last_and_count(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    failed_hint(db, assignment, "3 hours")
    failed_hint(db, assignment, "1 hour")
    failed_hint(db, assignment, "2 hours")
    failed_check(db, assignment, "max attempts reached", "30 minutes")

    groups = get_error_groups(db, DAYS)

    assert [(g.place, g.reason, g.count) for g in groups] == [
        ("check", "max attempts reached", 1),
        ("hint", "timeout", 3),
    ]
    hint = groups[1]
    span = hint.last_at - hint.first_at
    assert abs(span - datetime.timedelta(hours=2)) < datetime.timedelta(seconds=1)


def test_only_the_last_seven_days_count_and_the_teachers_test_file_is_not_an_error(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    failed_check(db, assignment, "max attempts reached", f"{DAYS} days 1 minute")
    failed_check(db, assignment, "max attempts reached", f"{DAYS} days - 1 minute")
    failed_check(db, assignment, "invalid test file", "1 hour")

    groups = get_error_groups(db, DAYS)

    assert [(g.reason, g.count) for g in groups] == [("max attempts reached", 1)]


def test_without_errors_the_list_is_empty_and_the_page_says_so(
    admin: FlaskClient, db: psycopg.Connection
) -> None:
    assert get_error_groups(db, DAYS) == []
    html = admin.get("/admin/").get_data(as_text=True)
    assert "Nema grešaka" in html
    assert "Šta da proverite" not in html


def test_the_page_lists_errors_in_words_newest_first(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    failed_check(db, assignment, "max attempts reached", "2 days")
    failed_hint(db, assignment, "2 hours")

    html = admin.get("/admin/pregled/stanje").get_data(as_text=True)

    assert "Greške sistema" in html
    assert html.index("Savet") < html.index("provera je prekinuta posle svih pokušaja")
    assert "AI je vratio" not in html


def test_a_run_counts_back_to_the_first_error_without_a_gap() -> None:
    minute = datetime.timedelta(minutes=1)
    times = [(NOW - minute * m, "provider_error") for m in (1, 3, 6, 9, 30)]

    run = error_run(times, NOW, GAP)

    assert run is not None
    assert run.count == 4
    assert run.start == NOW - minute * 9
    assert run.last == NOW - minute


def test_a_run_ends_after_the_gap_without_an_error() -> None:
    times = [(NOW - datetime.timedelta(seconds=GAP), "timeout")]
    assert error_run(times, NOW, GAP) is not None
    times = [(NOW - datetime.timedelta(seconds=GAP + 1), "timeout")]
    assert error_run(times, NOW, GAP) is None
    assert error_run([], NOW, GAP) is None


def test_the_banner_names_what_broke_since_when_and_what_to_check() -> None:
    run = error_run(
        [
            (NOW - datetime.timedelta(minutes=1), "provider_error"),
            (NOW - datetime.timedelta(minutes=23), "provider_error"),
        ],
        NOW,
        GAP,
    )
    # Two errors 22 minutes apart are two runs: only the last counts.
    assert run is not None and run.count == 1

    banner = problem_banner("hint", False, run, NOW, CONFIG)

    assert banner is not None
    assert banner.title == "Saveti ne stižu od 11:04"
    assert "1 put" in banner.lead and "pre 60 s" in banner.lead
    assert "rezultate testova" in banner.lead
    assert banner.steps[0].link == CONFIG.provider_status_url
    assert banner.steps[2].code == 'journalctl -u hintrun-worker --since "11:04"'


def test_a_problem_tile_alone_shows_the_banner_and_no_error_means_no_banner() -> None:
    assert problem_banner("check", False, None, NOW, CONFIG) is None
    banner = problem_banner("check", True, None, NOW, CONFIG)
    assert banner is not None
    assert banner.title == "Provera predaja ne radi"
    assert [s.code for s in banner.steps] == [
        'journalctl -u hintrun-worker --since "10:05"',
        "docker ps",
    ]


def test_when_text_says_today_one_moment_and_spans() -> None:
    today = NOW.date()
    early = NOW - datetime.timedelta(minutes=22)
    assert when_text(early, NOW, today) == "danas, 10:43 do 11:05"
    assert when_text(NOW, NOW, today) == "danas u 11:05"
    old = NOW - datetime.timedelta(days=6)
    assert when_text(old, old, today) == "15. 12. u 11:05"


def test_the_page_shows_the_banner_while_errors_are_fresh_and_clears_after_the_gap(
    admin: FlaskClient, db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    failed_hint(db, assignment, "2 minutes")
    failed_hint(db, assignment, "1 minute")

    html = admin.get("/admin/").get_data(as_text=True)
    assert "Saveti ne stižu od" in html
    assert "Šta da proverite" in html
    assert "journalctl -u hintrun-worker" in html
    assert html.index("Saveti ne stižu") < html.index("hr-health__tile")

    db.execute("UPDATE hints SET created_at = created_at - INTERVAL '10 minutes'")
    db.commit()
    html = admin.get("/admin/").get_data(as_text=True)
    assert "Saveti ne stižu" not in html
    assert "Greške sistema" in html


def test_error_times_are_newest_first(
    db: psycopg.Connection, assignment: tuple[int, int]
) -> None:
    failed_hint(db, assignment, "2 hours")
    failed_hint(db, assignment, "1 hour")
    times = [at for at, _ in get_error_times(db, "hint", DAYS)]
    assert times == sorted(times, reverse=True)
    assert len(times) == 2
