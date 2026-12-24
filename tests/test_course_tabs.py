"""FR-105 (ticket 136): the course page is five tabs, each its own page."""

import datetime
import re

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import make_admin, seed_other_teacher, teacher_id_of
from test_class_progress_grid import add_assignment, add_student, today
from web_helpers import EMAIL, post_form, seed_class

# Each tab: its path and a text only it shows.
TABS = {
    "": "Legenda",
    "/predaje": "Poslednje predaje",
    "/zadaci": "Prikaži",
    "/ucenici": "Korisničko ime",
    "/podesavanja": "Kraj školske godine",
}


@pytest.fixture
def full_class(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    me = teacher_id_of(db, EMAIL)
    class_id = seed_class(db, teacher_id=me, code="TABSCLASSK")
    add_assignment(db, class_id, "Prvi zadatak", today())
    add_student(db, class_id, "2526-1a-01", "Ana Tried")
    return class_id


@pytest.mark.parametrize("path", list(TABS))
def test_each_tab_shows_only_its_own_text(
    logged_in_teacher: FlaskClient, full_class: int, path: str
) -> None:
    body = logged_in_teacher.get(f"/teacher/class/{full_class}{path}").data.decode()

    assert TABS[path] in body
    for other, text in TABS.items():
        if other != path:
            assert text not in body, (path, other)
    # The head is on every tab.
    assert "TABSC" in body
    assert "Novi zadatak" in body and "Kod predmeta" in body


def test_the_tab_row_is_links_and_marks_the_current_one(
    logged_in_teacher: FlaskClient, full_class: int
) -> None:
    for path in TABS:
        body = logged_in_teacher.get(f"/teacher/class/{full_class}{path}").data.decode()
        row = body.split('class="hr-coursetabs"')[1].split("</nav>")[0]
        links = re.findall(r'<a href="([^"]+)"( aria-current="page")?>', row)

        assert [href for href, _ in links] == [
            f"/teacher/class/{full_class}{tab}" for tab in TABS
        ]
        assert [href for href, current in links if current] == [
            f"/teacher/class/{full_class}{path}"
        ]


@pytest.mark.parametrize("path", list(TABS))
def test_a_tab_is_404_for_another_teacher_and_open_to_an_admin(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, path: str
) -> None:
    theirs = seed_class(db, teacher_id=seed_other_teacher(db), code="THEIRSKKKK")

    assert logged_in_teacher.get(f"/teacher/class/{theirs}{path}").status_code == 404
    make_admin(db, teacher_id_of(db, EMAIL))
    assert logged_in_teacher.get(f"/teacher/class/{theirs}{path}").status_code == 200


def test_zadaci_links_stay_on_the_zadaci_tab(
    logged_in_teacher: FlaskClient, full_class: int
) -> None:
    body = logged_in_teacher.get(f"/teacher/class/{full_class}/zadaci").data.decode()

    assert f'action="/teacher/class/{full_class}/zadaci"' in body
    sort_links = re.findall(r'href="([^"]*sort=[^"]*)"', body)
    assert sort_links
    for link in sort_links:
        assert link.startswith(f"/teacher/class/{full_class}/zadaci?")
    assert "#zad-h" not in body


def test_the_napredak_earlier_link_goes_to_zadaci(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=teacher_id_of(db, EMAIL), code="EARLIERKKK")
    add_assignment(db, class_id, "Danas", today())
    add_assignment(db, class_id, "Staro", today() - datetime.timedelta(days=9))
    add_student(db, class_id, "2526-1a-01", "Ana Tried")

    body = logged_in_teacher.get(f"/teacher/class/{class_id}").data.decode()

    assert f'href="/teacher/class/{class_id}/zadaci">Prikaži 1 zadatak' in body


def test_the_settings_posts_return_to_the_settings_tab(
    logged_in_teacher: FlaskClient, full_class: int
) -> None:
    base = f"/teacher/class/{full_class}"
    language = post_form(
        logged_in_teacher, f"{base}/ui-language", {"ui_language": "en"}
    )
    languages = post_form(
        logged_in_teacher, f"{base}/languages", {"language": "python"}
    )
    confirm = post_form(logged_in_teacher, f"{base}/active", {"active": "0"})
    off = post_form(
        logged_in_teacher, f"{base}/active", {"active": "0", "confirm": "1"}
    )
    on = post_form(logged_in_teacher, f"{base}/active", {"active": "1"})

    assert language.headers["Location"].startswith(f"{base}/podesavanja?promena=jezik")
    assert languages.headers["Location"].startswith(
        f"{base}/podesavanja?promena=jezici"
    )
    assert off.headers["Location"] == f"{base}/podesavanja?promena=deaktiviran"
    assert on.headers["Location"] == f"{base}/podesavanja?promena=aktiviran"
    assert f'href="{base}/podesavanja"' in confirm.data.decode()


def test_the_password_page_goes_back_to_ucenici(
    logged_in_teacher: FlaskClient, full_class: int, db: psycopg.Connection
) -> None:
    student = db.execute("SELECT student_id FROM enrollments").fetchone()
    assert student is not None
    page = logged_in_teacher.get(
        f"/teacher/class/{full_class}/student/{student[0]}/password"
    ).data.decode()

    assert f'href="/teacher/class/{full_class}/ucenici"' in page


def test_napredak_without_a_grid_says_why_and_links_on(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = teacher_id_of(db, EMAIL)
    empty = seed_class(db, teacher_id=me, code="EMPTYKKKKK")
    only_students = seed_class(db, teacher_id=me, code="ONLYSTUDKK")
    add_student(db, only_students, "2526-1a-01", "Ana Tried")

    no_students = logged_in_teacher.get(f"/teacher/class/{empty}").data.decode()
    no_tasks = logged_in_teacher.get(f"/teacher/class/{only_students}").data.decode()

    assert "Napredak se vidi kad u kursu ima učenika." in no_students
    assert "Napredak se vidi kad kurs ima zadatak." in no_tasks
    assert f"/teacher/class/{only_students}/assignments/new" in no_tasks
