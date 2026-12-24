"""Moji predmeti and the predmet page: Nastavi, groups, statuses, privacy (FR-108)."""

import datetime
import re
from zoneinfo import ZoneInfo

import psycopg
from conftest import REPO_CONFIG
from flask.testing import FlaskClient
from web_helpers import post_form, seed_student

from hintrun.config import load_settings
from hintrun.config import school_today as _school_today
from hintrun.student_courses import (
    CourseAssignment,
    ago_parts,
    continue_assignment,
    course_progress,
    get_course_assignments,
    group_assignments,
)

ZONE = ZoneInfo("Europe/Belgrade")
NOON = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=ZONE)
TODAY = NOON.date()


def row(
    id: int,
    *,
    open: bool = True,
    minutes_ago: int | None = None,
    draft_minutes_ago: int | None = None,
    solved: bool = False,
    lesson_date: datetime.date | None = None,
    created_at: datetime.datetime = NOON,
) -> CourseAssignment:
    latest = (
        None if minutes_ago is None else NOON - datetime.timedelta(minutes=minutes_ago)
    )
    return CourseAssignment(
        id=id,
        class_id=1,
        title=f"Zadatak {id}",
        open=open,
        lesson_date=lesson_date,
        created_at=created_at,
        attempts=0 if latest is None else 1,
        latest_status=None if latest is None else "done",
        latest_at=latest,
        latest_id=None if latest is None else id,
        latest_passed=1,
        latest_total=2,
        solved_attempt=1 if solved else None,
        solved_total=2 if solved else None,
        draft_at=(
            None
            if draft_minutes_ago is None
            else NOON - datetime.timedelta(minutes=draft_minutes_ago)
        ),
    )


# --- the Nastavi rule, without a database ---


def test_nastavi_is_the_open_unsolved_assignment_with_the_newest_submission() -> None:
    rows = [row(1, minutes_ago=30), row(2, minutes_ago=5), row(3, minutes_ago=90)]

    chosen = continue_assignment(rows)

    assert chosen is not None and chosen.id == 2


def test_nastavi_skips_solved_closed_and_never_attempted() -> None:
    rows = [
        row(1, minutes_ago=1, solved=True),
        row(2, minutes_ago=2, open=False),
        row(3),
        row(4, minutes_ago=50),
    ]

    chosen = continue_assignment(rows)

    assert chosen is not None and chosen.id == 4


def test_nastavi_is_hidden_when_nothing_qualifies() -> None:
    assert continue_assignment([]) is None
    assert continue_assignment([row(1, solved=True, minutes_ago=3), row(2)]) is None


def test_nastavi_counts_a_newer_draft_and_a_draft_alone() -> None:
    rows = [
        row(1, minutes_ago=30),
        row(2, minutes_ago=50, draft_minutes_ago=2),
        row(3, draft_minutes_ago=10),
        row(4, minutes_ago=1, draft_minutes_ago=20),
    ]

    chosen = continue_assignment(rows)

    assert chosen is not None and chosen.id == 4  # its submission is the newest
    assert continue_assignment(rows[:3]) is rows[1]
    assert rows[1].draft_is_newer and not rows[3].draft_is_newer
    assert rows[2].draft_only and not rows[1].draft_only
    solved_with_draft = row(5, draft_minutes_ago=1, solved=True)
    assert continue_assignment([solved_with_draft]) is None
    assert continue_assignment([row(6, draft_minutes_ago=1, open=False)]) is None


def test_ago_changes_unit() -> None:
    assert ago_parts(5) == ("min", 5)
    assert ago_parts(180) == ("h", 3)
    assert ago_parts(3000) == ("d", 2)


def test_groups_follow_the_lesson_date_and_fall_back_to_the_creation_day() -> None:
    day = datetime.timedelta(days=1)
    rows = [
        row(1, lesson_date=TODAY, solved=True),
        row(2, lesson_date=TODAY - day),
        row(3, lesson_date=TODAY - 5 * day),
        row(4, created_at=NOON - 3 * day),  # no lesson date: by creation day
        row(5, lesson_date=TODAY - 2 * day, solved=True),
    ]

    groups = group_assignments(rows, TODAY, ZONE)

    assert [r.id for r in groups.today] == [1]
    assert [r.id for r in groups.earlier_unsolved] == [2, 4, 3]  # newest lesson first
    assert [r.id for r in groups.solved_earlier] == [5]
    progress = course_progress(rows, TODAY)
    assert (progress.solved, progress.total, progress.unsolved_today) == (2, 5, 0)


def test_closed_unsolved_assignments_get_their_own_group() -> None:
    day = datetime.timedelta(days=1)
    rows = [
        row(1, lesson_date=TODAY, open=False),  # closed today: Zatvoreni, not Danas
        row(2, lesson_date=TODAY - day),  # open, unsolved
        row(3, lesson_date=TODAY - 3 * day, open=False),
        row(4, lesson_date=TODAY - 2 * day, open=False, solved=True),
        row(5, lesson_date=TODAY - 4 * day, solved=True),
        row(6, lesson_date=TODAY),
    ]

    groups = group_assignments(rows, TODAY, ZONE)

    assert [r.id for r in groups.today] == [6]
    assert [r.id for r in groups.earlier_unsolved] == [2]
    assert [r.id for r in groups.closed_unsolved] == [1, 3]  # newest lesson first
    assert [r.id for r in groups.solved_earlier] == [4, 5]


# --- the query ---


def _seed(db: psycopg.Connection, code: str, title: str, **fields: object) -> int:
    lesson_date = fields.get("lesson_date")
    row = db.execute(
        """
        INSERT INTO assignments (class_id, title, description, test_file,
            reference_solution, time_limit_ms, memory_limit_mb, open, lesson_date,
            archived_at, first_opened_at)
        SELECT id, %s, 'd', 't', 's', 1000, 64, %s, %s, %s, NOW() FROM classes
        WHERE class_code = %s RETURNING id
        """,
        (
            title,
            fields.get("open", True),
            lesson_date,
            fields.get("archived_at"),
            code,
        ),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def _attempt(
    db: psycopg.Connection,
    assignment_id: int,
    student: int,
    outcomes: list[str],
    minutes_ago: int = 5,
    status: str = "done",
) -> int:
    row = db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status, created_at) "
        "VALUES (%s, %s, '', %s, NOW() - make_interval(mins => %s)) RETURNING id",
        (assignment_id, student, status, minutes_ago),
    ).fetchone()
    assert row is not None
    for i, outcome in enumerate(outcomes):
        db.execute(
            "INSERT INTO test_results (submission_id, test_name, outcome, output, "
            "duration_ms, stderr_tail, hidden) VALUES (%s, %s, %s, '', 1, '', FALSE)",
            (row[0], f"t{i}", outcome),
        )
    db.commit()
    return int(row[0])


def _join(client: FlaskClient, code: str) -> None:
    assert post_form(client, "/join-class", {"class_code": code}).status_code == 302


def _class_id(db: psycopg.Connection, code: str) -> int:
    row = db.execute("SELECT id FROM classes WHERE class_code = %s", (code,)).fetchone()
    assert row is not None
    return int(row[0])


def test_the_query_counts_only_the_students_own_attempts_and_skips_archived(
    logged_in_student: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    other = seed_student(db, username="drugi.ucenik")
    _join(logged_in_student, valid_class_code)
    a = _seed(db, valid_class_code, "Prvi")
    _seed(
        db,
        valid_class_code,
        "Arhiviran",
        open=False,
        archived_at=datetime.datetime.now(ZONE),
    )
    _attempt(db, a, student_id, ["failed", "passed"], minutes_ago=30)
    _attempt(db, a, student_id, ["passed", "passed"], minutes_ago=20)
    _attempt(db, a, student_id, ["failed", "failed"], minutes_ago=10)
    _attempt(db, a, other, ["passed", "passed"], minutes_ago=1)

    rows = get_course_assignments(db, student_id)

    assert [r.title for r in rows] == ["Prvi"]
    only = rows[0]
    assert only.attempts == 3
    assert (only.latest_passed, only.latest_total) == (0, 2)
    assert (only.solved_attempt, only.solved_total) == (2, 2)
    assert continue_assignment(rows) is None  # solved once, so nothing to continue


# --- the pages ---


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def _page(client: FlaskClient, class_id: int) -> str:
    response = client.get(f"/class/{class_id}")
    assert response.status_code == 200
    return str(response.data.decode())


def test_predmet_page_groups_and_row_statuses(
    logged_in_student: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    today = _school_today(load_settings(REPO_CONFIG))
    earlier = today - datetime.timedelta(days=2)
    _join(logged_in_student, valid_class_code)
    working = _seed(db, valid_class_code, "Radni", lesson_date=today)
    solved_today = _seed(db, valid_class_code, "Rešen danas", lesson_date=today)
    untouched = _seed(db, valid_class_code, "Netaknut", lesson_date=earlier)
    closed = _seed(
        db, valid_class_code, "Zatvoren zadatak", open=False, lesson_date=earlier
    )
    old_solved = _seed(db, valid_class_code, "Davno rešen", lesson_date=earlier)
    _attempt(db, working, student_id, ["passed", "failed", "failed"], minutes_ago=7)
    _attempt(db, solved_today, student_id, ["failed"], minutes_ago=40)
    _attempt(db, solved_today, student_id, ["passed", "passed"], minutes_ago=30)
    _attempt(db, closed, student_id, ["passed", "failed"], minutes_ago=100)
    _attempt(db, old_solved, student_id, ["passed"], minutes_ago=5000)

    html = _page(logged_in_student, _class_id(db, valid_class_code))
    text = _text(html)

    assert "Nastavnik: Teacher One" in text
    assert "2 od 5 zadataka rešeno" in text
    today_part, rest = html.split('id="ranije-h"')
    earlier_part, solved_part = rest.split("Rešeni ranije")
    assert 'id="danas-h"' in today_part and "Radni" in today_part
    assert "Rešen danas" in today_part
    assert "Netaknut" in earlier_part and "Zatvoren zadatak" in earlier_part
    assert "Davno rešen" in solved_part and "(1)" in _text(solved_part)
    assert "<details" in html
    # statuses
    assert "1 od 3 testova" in text
    assert "rešeno u 2. pokušaju · 2 od 2 testova" in text
    assert "Nije predato" in text
    assert "čas " in text
    assert "nastavnik je zatvorio predaje; rezultat i dalje vidiš" in text
    assert "Zatvoren" in text
    assert "1 zadatak danas još nije rešen" not in text  # the one unsolved is open: 1
    for assignment in (working, untouched, closed):
        assert f'href="/assignment/{assignment}"' in html
    # Nastavi: the most recent unsolved open submission is "Radni", 1. pokušaj
    nastavi = _text(html.split('id="nastavi-h"')[1].split("</section>")[0])
    assert "Radni" in nastavi and "1. pokušaj" in nastavi and "pre 7 min" in nastavi
    assert "1 od 3 testova" in nastavi
    assert "Nastavi" in nastavi


def test_nastavi_is_hidden_without_a_candidate(
    logged_in_student: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    _join(logged_in_student, valid_class_code)
    _seed(db, valid_class_code, "Nijedan pokušaj")

    html = _page(logged_in_student, _class_id(db, valid_class_code))

    assert "Nastavi gde si stao" not in html


def test_predmet_page_shows_nothing_about_other_students(
    logged_in_student: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    other = seed_student(db, username="drugi.ucenik")
    db.execute("UPDATE students SET name = 'Tudja Osoba' WHERE id = %s", (other,))
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
        (other, _class_id(db, valid_class_code)),
    )
    db.commit()
    _join(logged_in_student, valid_class_code)
    a = _seed(db, valid_class_code, "Zajednicki")
    for minutes in (50, 40, 30, 20):
        _attempt(db, a, other, ["failed", "failed", "failed"], minutes_ago=minutes)
    _attempt(db, a, student_id, ["passed", "failed"], minutes_ago=5)

    class_id = _class_id(db, valid_class_code)
    pages = [
        _page(logged_in_student, class_id),
        logged_in_student.get("/dashboard", follow_redirects=True).data.decode(),
    ]

    for page in pages:
        text = _text(page)
        assert "Tudja" not in page and "drugi.ucenik" not in page
        assert "Zapeo" not in text and "uz muku" not in text
        assert "4. pokušaj" not in text and "0 od 3" not in text
        assert "1. pokušaj" in text


def test_not_enrolled_or_inactive_predmet_is_404(
    logged_in_student: FlaskClient,
    valid_class_code: str,
    db: psycopg.Connection,
) -> None:
    class_id = _class_id(db, valid_class_code)
    assert logged_in_student.get(f"/class/{class_id}").status_code == 404

    _join(logged_in_student, valid_class_code)
    db.execute("UPDATE classes SET active = FALSE")
    db.commit()

    assert logged_in_student.get(f"/class/{class_id}").status_code == 404


def test_moji_predmeti_with_two_predmets_shows_cards_progress_and_nastavi(
    logged_in_student: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    today = _school_today(load_settings(REPO_CONFIG))
    teacher = db.execute("SELECT id FROM teachers").fetchone()
    assert teacher is not None
    db.execute(
        "INSERT INTO classes (teacher_id, name, class_code) "
        "VALUES (%s, 'Drugi predmet', 'ABCDE12345')",
        (teacher[0],),
    )
    db.commit()
    _join(logged_in_student, valid_class_code)
    _join(logged_in_student, "ABCDE12345")
    a = _seed(db, valid_class_code, "Prvi zadatak", lesson_date=today)
    b = _seed(db, valid_class_code, "Drugi zadatak", lesson_date=today)
    _seed(db, "ABCDE12345", "U drugom")
    _attempt(db, a, student_id, ["passed", "passed"], minutes_ago=60)
    _attempt(db, b, student_id, ["passed", "failed"], minutes_ago=3)

    response = logged_in_student.get("/dashboard")
    text = _text(response.data.decode())

    assert response.status_code == 200
    assert "Moji predmeti" in text
    assert "Teacher One" in text and "<span>JOINC</span>" in response.data.decode()
    assert "1 od 2 zadataka rešeno" in text
    assert "1 zadatak danas još nije rešen" in text
    assert "0 od 1 zadataka rešeno" in text
    assert "nema novih zadataka" in text
    nastavi = _text(
        response.data.decode().split('id="nastavi-h"')[1].split("</section>")[0]
    )
    assert "Drugi zadatak" in nastavi and "Test Class" in nastavi
    assert "pre 3 min" in nastavi
    assert "Upiši se u novi predmet" in text


def test_a_wrong_code_says_the_likely_cause_and_keeps_the_typed_code(
    logged_in_student: FlaskClient, valid_class_code: str
) -> None:
    response = post_form(logged_in_student, "/join-class", {"class_code": "abc"})

    body = response.data.decode()
    assert response.status_code == 400
    assert "pitaj nastavnika da li je predmet aktivan" in body
    assert 'value="abc"' in body.split('name="class_code"')[1].split(">")[0]


def _draft(db: psycopg.Connection, assignment: int, student: int, seconds: int) -> None:
    db.execute(
        "INSERT INTO code_drafts (student_id, assignment_id, language, code, updated_at)"
        " VALUES (%s, %s, 'python', 'x = 1', NOW() - make_interval(secs => %s))",
        (student, assignment, seconds),
    )
    db.commit()


def test_a_draft_shows_on_the_row_and_the_nastavi_card_and_only_for_its_owner(
    logged_in_student: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    other = seed_student(db, username="drugi.ucenik")
    _join(logged_in_student, valid_class_code)
    started = _seed(db, valid_class_code, "Samo nacrt")
    theirs = _seed(db, valid_class_code, "Tudji nacrt")
    _draft(db, started, student_id, 20)
    _draft(db, theirs, other, 5)

    rows = get_course_assignments(db, student_id)
    html = _page(logged_in_student, _class_id(db, valid_class_code))
    text = _text(html)

    by_title = {r.title: r for r in rows}
    assert by_title["Samo nacrt"].draft_only
    assert by_title["Tudji nacrt"].draft_at is None
    assert text.count("Nacrt, nije predato") == 2  # the row's tag and the card
    assert re.search(r"nacrt sačuvan \d+\. \d+\. u \d\d:\d\d", text)
    nastavi = _text(html.split('id="nastavi-h"')[1].split("</section>")[0])
    assert "Samo nacrt" in nastavi and "nacrt sačuvan pre 2" in nastavi
    assert "Tudji" not in nastavi
