"""FR-104 (ticket 135): the Napredak grid on the class page (T-2), its refresh fragment,
its sort and its refresh setting. FR-89: each cell opens the latest submission."""

import datetime
import re

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    TEST_FILE,
    enroll,
    make_admin,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, seed_class, seed_student

from hintrun.config import load_settings, school_today

PASSED = {"a": "passed", "b": "passed"}
HALF = {"a": "passed", "b": "failed"}
FAILED = {"a": "failed", "b": "failed"}


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def today() -> datetime.date:
    return school_today(load_settings())


def add_assignment(
    db: psycopg.Connection,
    class_id: int,
    title: str,
    lesson_date: datetime.date | None = None,
    archived: bool = False,
) -> int:
    row = db.execute(
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb, open, archived_at, lesson_date) "
        "VALUES (%s, %s, 'd', %s, 1000, 128, NOT %s, CASE WHEN %s THEN now() END, %s) "
        "RETURNING id",
        (class_id, title, TEST_FILE, archived, archived, lesson_date),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def add_student(db: psycopg.Connection, class_id: int, username: str, name: str) -> int:
    student_id = seed_student(db, username=username)
    db.execute("UPDATE students SET name = %s WHERE id = %s", (name, student_id))
    db.commit()
    enroll(db, student_id, class_id)
    return student_id


def grid_html(body: str) -> str:
    match = re.search(
        r'<section class="hr-grid-section" aria-labelledby="nap-h">.*?</aside>',
        body,
        re.DOTALL,
    )
    assert match, "no progress grid"
    return match.group(0)


def text_of(fragment: str) -> str:
    fragment = re.sub(r"<span class=\"hr-sr\">.*?</span>", "", fragment)
    return " ".join(re.sub(r"<[^>]+>", " ", fragment).split())


def grid_rows(body: str) -> dict[str, list[str]]:
    """Student name -> the text of each cell after the name, in the order shown."""
    rows = {}
    for row in re.findall(r"<tr>(.*?)</tr>", body, re.DOTALL):
        head = re.search(
            r'<th scope="row"[^>]*>.*?hr-nap__name">(.*?)</span>', row, re.DOTALL
        )
        if head:
            rows[text_of(head.group(1))] = [
                text_of(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)
            ]
    return rows


def test_todays_assignments_are_columns_and_older_ones_are_summed_up(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    first = add_assignment(db, class_id, "Prvi zadatak", today())
    add_assignment(db, class_id, "Drugi zadatak", today())
    old = add_assignment(db, class_id, "Stari zadatak", today() - datetime.timedelta(1))
    add_assignment(db, class_id, "Arhivirani zadatak", today(), archived=True)
    add_assignment(db, class_id, "Za sutra", today() + datetime.timedelta(1))
    ana = add_student(db, class_id, "2526-1a-01", "Ana Tried")
    add_student(db, class_id, "2526-1a-02", "Boris Idle")
    seed_submission(db, first, ana, HALF)
    seed_submission(db, old, ana, PASSED)

    body = logged_in_teacher.get(f"/teacher/class/{class_id}").data.decode()
    grid = grid_html(body)

    assert grid.index("Prvi zadatak") < grid.index("Drugi zadatak")
    for absent in ("Stari zadatak", "Arhivirani zadatak", "Za sutra"):
        assert absent not in grid
    rows = grid_rows(body)
    assert rows["Ana Tried"] == ["Radi 1 pok. 1/2", "Nije počeo", "rešeno 1 od 1"]
    assert rows["Boris Idle"] == ["Nije počeo", "Nije počeo", "rešeno 0 od 1"]
    assert "Napredak učenika" in grid and "Učenici ne vide ove oznake" in grid


def test_cells_link_to_the_latest_submission_and_headers_to_the_assignment(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    assignment = add_assignment(db, class_id, "Prvi zadatak", today())
    student = add_student(db, class_id, "2526-1a-01", "Ana Tried")
    add_student(db, class_id, "2526-1a-02", "Boris Idle")
    seed_submission(db, assignment, student, HALF)
    latest = seed_submission(db, assignment, student, PASSED)

    grid = grid_html(logged_in_teacher.get(f"/teacher/class/{class_id}").data.decode())

    assert f'href="/teacher/assignment/{assignment}"' in grid
    assert f'class="hr-nap__link" href="/teacher/submission/{latest}"' in grid
    assert grid.count("/teacher/submission/") == 1  # no link for the idle student
    assert "Rešeno" in text_of(grid) and "2 pok." in text_of(grid)


def test_cell_states_and_rail(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    task = add_assignment(db, class_id, "Prvi zadatak", today())
    hard = add_student(db, class_id, "2526-1a-01", "Muka Hard")
    stuck = add_student(db, class_id, "2526-1a-02", "Zapeo Stuck")
    add_student(db, class_id, "2526-1a-03", "Nista Nothing")
    for outcomes in (FAILED, FAILED, FAILED, PASSED):
        seed_submission(db, task, hard, outcomes)
    for _ in range(3):
        seed_submission(db, task, stuck, FAILED)

    body = logged_in_teacher.get(f"/teacher/class/{class_id}").data.decode()
    rows = grid_rows(body)

    assert rows["Muka Hard"][0] == "Rešeno 4 pok. 2/2"
    assert "hr-nap__cell--solved_hard" in body
    assert rows["Zapeo Stuck"][0] == "Zapeo 3 pok. 0/2"
    assert "3 pokušaja" in text_of(grid_html(body))  # the "Zapeli sada" list
    assert "poslednji pre 0 min" in text_of(grid_html(body))
    assert re.search(r"Zapelo sada\s*</dt><dd>1</dd>", body)
    assert re.search(r"Rešilo sve današnje\s*</dt><dd>1</dd>", body)
    assert re.search(r"Još ništa nije predalo\s*</dt><dd>1</dd>", body)


def test_no_assignment_today_says_so_and_shows_ranije_only(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    old = add_assignment(db, class_id, "Stari zadatak")
    ana = add_student(db, class_id, "2526-1a-01", "Ana Tried")
    seed_submission(db, old, ana, PASSED)

    body = logged_in_teacher.get(f"/teacher/class/{class_id}").data.decode()

    assert "Nijedan zadatak nema današnji datum časa" in body
    assert grid_rows(body)["Ana Tried"] == ["rešeno 1 od 1"]
    assert "Stari zadatak" not in grid_html(body)


def names_in_order(body: str) -> list[str]:
    return list(grid_rows(body))


def test_default_sort_is_by_surname_and_stuck_first_orders_by_attempts(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    task = add_assignment(db, class_id, "Prvi zadatak", today())
    add_student(db, class_id, "2526-1a-01", "Zoran Aaa")
    few = add_student(db, class_id, "2526-1a-02", "Ana Mmm")
    many = add_student(db, class_id, "2526-1a-03", "Boris Zzz")
    add_student(db, class_id, "2526-1a-04", "Cara Bbb")
    for _ in range(3):
        seed_submission(db, task, few, FAILED)
    for _ in range(5):
        seed_submission(db, task, many, FAILED)

    plain = logged_in_teacher.get(f"/teacher/class/{class_id}").data.decode()
    stuck = logged_in_teacher.get(f"/teacher/class/{class_id}?redosled=zapeli").data
    stuck_body = stuck.decode()

    assert names_in_order(plain) == ["Zoran Aaa", "Cara Bbb", "Ana Mmm", "Boris Zzz"]
    assert names_in_order(stuck_body) == [
        "Boris Zzz",
        "Ana Mmm",
        "Zoran Aaa",
        "Cara Bbb",
    ]
    assert 'role="switch" aria-checked="true"' in stuck_body
    fragment = logged_in_teacher.get(
        f"/teacher/class/{class_id}/napredak?redosled=zapeli"
    )
    assert names_in_order(fragment.data.decode())[0] == "Boris Zzz"


def test_fragment_is_only_the_grid_with_the_visible_only_trigger(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    add_assignment(db, class_id, "Prvi zadatak", today())
    add_student(db, class_id, "2526-1a-01", "Ana Tried")

    response = logged_in_teacher.get(f"/teacher/class/{class_id}/napredak")
    body = response.data.decode()

    assert response.status_code == 200
    assert "<html" not in body and 'id="napredak-live"' in body
    assert (
        f'hx-get="/teacher/class/{class_id}/napredak" '
        "hx-trigger=\"every 30s [document.visibilityState=='visible']\"" in body
    )
    assert 'id="nap-status"' in body and 'hx-swap-oob="true"' in body
    assert response.headers["Cache-Control"] == "no-store"


def test_refresh_choice_is_remembered_in_a_cookie_and_off_means_no_polling(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    add_assignment(db, class_id, "Prvi zadatak", today())
    add_student(db, class_id, "2526-1a-01", "Ana Tried")
    url = f"/teacher/class/{class_id}"

    default = logged_in_teacher.get(url).data.decode()
    assert "every 30s" in default
    assert '<noscript><meta http-equiv="refresh" content="30"></noscript>' in default

    chosen = logged_in_teacher.get(f"{url}?osvezavanje=60")
    assert "every 60s" in chosen.data.decode()
    assert "napredak_osvezavanje=60" in chosen.headers["Set-Cookie"]
    assert "every 60s" in logged_in_teacher.get(url).data.decode()
    fragment = logged_in_teacher.get(f"{url}/napredak").data.decode()
    assert "every 60s" in fragment

    off = logged_in_teacher.get(f"{url}?osvezavanje=0").data.decode()
    assert "hx-trigger" not in off and "http-equiv" not in off
    assert "Osvežavanje je isključeno" in off

    logged_in_teacher.get(f"{url}?osvezavanje=7")  # not one of the choices
    assert "hx-trigger" not in logged_in_teacher.get(url).data.decode()  # still off


def test_three_equal_partial_attempts_are_zapeo(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    task = add_assignment(db, class_id, "Prvi zadatak", today())
    student = add_student(db, class_id, "2526-1a-01", "Pola Half")
    for _ in range(3):
        seed_submission(db, task, student, HALF)

    body = logged_in_teacher.get(f"/teacher/class/{class_id}").data.decode()

    assert grid_rows(body)["Pola Half"][0] == "Zapeo 3 pok. 1/2"


def test_no_grid_without_students_or_without_assignments(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    only_students = seed_class(db, teacher_id=me, code="STUDENTSKK")
    add_student(db, only_students, "2526-1a-01", "Ana Tried")
    only_assignments = seed_class(db, teacher_id=me, code="ASSIGNKKKK")
    add_assignment(db, only_assignments, "Prvi zadatak")
    archived_only = seed_class(db, teacher_id=me, code="ARCHIVEDKK")
    add_student(db, archived_only, "2526-1a-02", "Boris Idle")
    add_assignment(db, archived_only, "Stari", archived=True)

    for class_id in (only_students, only_assignments, archived_only):
        response = logged_in_teacher.get(f"/teacher/class/{class_id}")
        assert response.status_code == 200
        assert "hr-nap-head" not in response.data.decode()
    # The tab says why there is no grid and where to go (FR-105).
    no_students = logged_in_teacher.get(f"/teacher/class/{only_assignments}").data
    assert "Napredak se vidi kad u kursu ima učenika." in no_students.decode()
    no_assignments = logged_in_teacher.get(f"/teacher/class/{only_students}").data
    assert "Napredak se vidi kad kurs ima zadatak." in no_assignments.decode()
    students_tab = logged_in_teacher.get(f"/teacher/class/{only_assignments}/ucenici")
    assert "Nijedan učenik još nije u kursu." in students_tab.data.decode()


def test_another_teachers_class_is_404_on_page_and_fragment_but_an_admin_sees_it(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    other = seed_other_teacher(db)
    theirs = seed_class(db, teacher_id=other, code="THEIRSKKKK")
    add_assignment(db, theirs, "Tudji zadatak", today())
    add_student(db, theirs, "2526-1a-01", "Ana Tried")

    assert logged_in_teacher.get(f"/teacher/class/{theirs}").status_code == 404
    assert logged_in_teacher.get(f"/teacher/class/{theirs}/napredak").status_code == 404
    make_admin(db, me)
    body = logged_in_teacher.get(f"/teacher/class/{theirs}").data.decode()
    assert "Tudji zadatak" in grid_html(body)
    assert logged_in_teacher.get(f"/teacher/class/{theirs}/napredak").status_code == 200


def seed_grid(db: psycopg.Connection, teacher: int, students: int, tasks: int) -> int:
    class_id = seed_class(
        db, teacher_id=teacher, code="SMALLGRIDK" if students < 10 else "LARGEGRIDK"
    )
    assignments = [
        add_assignment(db, class_id, f"Zadatak {i}", today()) for i in range(tasks)
    ]
    for n in range(students):
        student = add_student(db, class_id, f"s{students}-{n:02d}", f"Ucenik {n}")
        for assignment in assignments[: n % (tasks + 1)]:
            seed_submission(db, assignment, student, HALF)
    return class_id


def test_the_grid_uses_the_same_number_of_queries_for_any_class_size(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    small = seed_grid(db, me, 2, 2)
    large = seed_grid(db, me, 30, 12)
    counted: list[str] = []
    original = psycopg.Cursor.execute

    def counting(self, query, *args, **kwargs):  # type: ignore[no-untyped-def]
        counted.append(str(query))
        return original(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", counting)

    logged_in_teacher.get(f"/teacher/class/{small}")
    small_count = len(counted)
    counted.clear()
    body = logged_in_teacher.get(f"/teacher/class/{large}").data.decode()

    assert len(grid_rows(body)) == 30
    assert len(counted) == small_count
