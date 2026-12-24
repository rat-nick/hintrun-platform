"""FR-107 (ticket 142): the Uživo tab's stat strip, student list, filters and refresh."""

import re

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    enroll,
    make_admin,
    seed_assignment,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, seed_class, seed_student

PASSED = {"visible one": "passed", "SECRET_HIDDEN_CASE": "passed"}
HALF = {"visible one": "passed", "SECRET_HIDDEN_CASE": "failed"}
FAILED = {"visible one": "failed", "SECRET_HIDDEN_CASE": "failed"}


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def add_student(db: psycopg.Connection, class_id: int, username: str, name: str) -> int:
    student_id = seed_student(db, username=username)
    db.execute("UPDATE students SET name = %s WHERE id = %s", (name, student_id))
    db.commit()
    enroll(db, student_id, class_id)
    return student_id


def seed_live(db: psycopg.Connection, me: int) -> tuple[int, dict[str, int]]:
    """One of each state: Zapeo, Radi, Nije počeo, Rešeno, Rešeno uz muku, and one whose
    only attempt is still queued (Radi)."""
    class_id = seed_class(db, teacher_id=me)
    assignment_id = seed_assignment(db, class_id)
    ids = {
        "stuck": add_student(db, class_id, "u-1", "Sara Zapeli"),
        "working": add_student(db, class_id, "u-2", "Pera Radi"),
        "idle": add_student(db, class_id, "u-3", "Mika Nijepoceo"),
        "easy": add_student(db, class_id, "u-4", "Ana Resila"),
        "hard": add_student(db, class_id, "u-5", "Boris Muka"),
        "queued": add_student(db, class_id, "u-6", "Cvetko Red"),
    }
    # Three attempts in a row without a new best (the first one set it): Zapeo.
    for _ in range(4):
        seed_submission(db, assignment_id, ids["stuck"], HALF)
    seed_submission(db, assignment_id, ids["working"], FAILED)
    seed_submission(db, assignment_id, ids["working"], HALF)
    seed_submission(db, assignment_id, ids["easy"], FAILED)
    seed_submission(db, assignment_id, ids["easy"], PASSED)
    for _ in range(3):
        seed_submission(db, assignment_id, ids["hard"], FAILED)
    seed_submission(db, assignment_id, ids["hard"], PASSED)
    seed_submission(db, assignment_id, ids["queued"], None)
    return assignment_id, ids


def names_in_order(body: str) -> list[str]:
    return re.findall(r'hr-live__name">(.*?)</span>', body)


def strip_values(body: str) -> dict[str, str]:
    """Strip label -> its value text."""
    found = {}
    for label, value in re.findall(
        r"<dt>(.*?)</dt><dd class=\"hr-metric__value\">(.*?)</dd>", body, re.DOTALL
    ):
        found[label] = " ".join(re.sub(r"<[^>]+>", " ", value).split())
    return found


def test_the_strip_counts_enrolled_students(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    assignment_id, _ = seed_live(db, me)

    body = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}").data.decode()

    values = strip_values(body)
    assert values["Predalo"] == "5 od 6"
    assert values["Rešilo"] == "2 od 6"
    assert values["Zapelo sada"] == "1"
    # Solved in attempts 2 and 4: the median is 3.
    assert values["Pokušaja do rešenja"] == "3"


def test_the_median_is_a_dash_when_nobody_solved(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    assignment_id = seed_assignment(db, class_id)
    add_student(db, class_id, "u-1", "Ana Tried")

    body = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}").data.decode()

    assert strip_values(body)["Pokušaja do rešenja"] == "–"  # noqa: RUF001
    assert strip_values(body)["Predalo"] == "0 od 1"


def test_the_list_is_ordered_zapeo_radi_nije_poceo_resheno_then_surname(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    assignment_id, _ = seed_live(db, me)

    body = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}").data.decode()

    assert names_in_order(body) == [
        "Sara Zapeli",  # Zapeo
        "Pera Radi",  # Radi: surname Radi before Red
        "Cvetko Red",  # Radi, still queued
        "Mika Nijepoceo",  # Nije počeo
        "Boris Muka",  # Rešeno uz muku: Muka before Resila
        "Ana Resila",  # Rešeno
    ]


def row_of(body: str, name: str) -> str:
    match = re.search(
        rf'<li class="hr-live__row(?:(?!</li>).)*?{name}(?:(?!</li>).)*</li>',
        body,
        re.DOTALL,
    )
    assert match
    return " ".join(re.sub(r"<[^>]+>", " ", match.group(0)).split())


def test_rows_say_state_attempts_and_best_result(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    assignment_id, _ = seed_live(db, me)

    body = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}").data.decode()

    assert "Zapeo" in row_of(body, "Sara Zapeli")
    assert "4 pok. · poslednji pre 0 min" in row_of(body, "Sara Zapeli")
    assert "1/2" in row_of(body, "Sara Zapeli")
    assert "Radi" in row_of(body, "Cvetko Red")
    assert "Nije počeo" in row_of(body, "Mika Nijepoceo")
    assert "nije predao" in row_of(body, "Mika Nijepoceo")
    assert "uz muku" in row_of(body, "Boris Muka")
    assert "Rešeno" in row_of(body, "Boris Muka")
    assert "uz muku" not in row_of(body, "Ana Resila")
    assert "2/2" in row_of(body, "Ana Resila")
    assert "Korisničko ime" not in body and "u-1" not in body


def test_a_student_links_to_the_latest_submission_when_there_is_one(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    assignment_id = seed_assignment(db, class_id)
    ana = add_student(db, class_id, "u-1", "Ana Tried")
    add_student(db, class_id, "u-2", "Boris Idle")
    seed_submission(db, assignment_id, ana, FAILED)
    latest = seed_submission(db, assignment_id, ana, HALF)

    body = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}").data.decode()

    assert f'href="/teacher/submission/{latest}"' in body
    assert body.count('href="/teacher/submission/') == 1


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("zapeli", ["Sara Zapeli"]),
        ("rade", ["Pera Radi", "Cvetko Red"]),
        ("nisu-poceli", ["Mika Nijepoceo"]),
        ("resili", ["Boris Muka", "Ana Resila"]),
        ("svi", 6),
        ("nesto-drugo", 6),
    ],
)
def test_each_filter_keeps_its_students_and_counts_stay_whole(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    value: str,
    expected: list[str] | int,
) -> None:
    assignment_id, _ = seed_live(db, me)

    body = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}?ucenici={value}"
    ).data.decode()

    names = names_in_order(body)
    if isinstance(expected, int):
        assert len(names) == expected
    else:
        assert names == expected
    # The counts do not change with the filter, and the links are plain GETs.
    for label, count in (("Svi", 6), ("Zapeli", 1), ("Rade", 2), ("Nisu počeli", 1)):
        assert re.search(rf">\s*{label} <span class=\"hr-live__count\">{count}<", body)
    assert re.search(r'>\s*Rešili <span class="hr-live__count">2<', body)
    assert f'href="/teacher/assignment/{assignment_id}?ucenici=zapeli"' in body


def test_the_fragment_is_the_strip_and_list_with_the_visible_only_trigger(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    assignment_id, _ = seed_live(db, me)
    url = f"/teacher/assignment/{assignment_id}/uzivo"

    response = logged_in_teacher.get(f"{url}?ucenici=zapeli")
    body = response.data.decode()

    assert response.status_code == 200
    assert "<html" not in body and 'id="assignment-live"' in body
    assert (
        f'hx-get="{url}?ucenici=zapeli" '
        "hx-trigger=\"every 30s [document.visibilityState=='visible']\"" in body
    )
    assert 'id="nap-status"' in body and 'hx-swap-oob="true"' in body
    assert names_in_order(body) == ["Sara Zapeli"]
    assert strip_values(body)["Predalo"] == "5 od 6"
    assert response.headers["Cache-Control"] == "no-store"


def test_refresh_choice_is_napredaks_cookie_and_off_means_no_polling(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    assignment_id, _ = seed_live(db, me)
    url = f"/teacher/assignment/{assignment_id}"

    assert "every 30s" in logged_in_teacher.get(url).data.decode()
    chosen = logged_in_teacher.get(f"{url}?osvezavanje=10")
    assert "every 10s" in chosen.data.decode()
    assert "napredak_osvezavanje=10" in chosen.headers["Set-Cookie"]
    assert "every 10s" in logged_in_teacher.get(f"{url}/uzivo").data.decode()

    off = logged_in_teacher.get(f"{url}?osvezavanje=0").data.decode()
    assert "hx-trigger" not in off and "http-equiv" not in off
    assert "Osvežavanje je isključeno" in off


def test_a_closed_assignment_says_so_and_still_refreshes(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    assignment_id, _ = seed_live(db, me)
    url = f"/teacher/assignment/{assignment_id}"
    assert "nove predaje se ne primaju" not in logged_in_teacher.get(url).data.decode()
    db.execute("UPDATE assignments SET open = FALSE WHERE id = %s", (assignment_id,))
    db.commit()

    body = logged_in_teacher.get(url).data.decode()
    fragment = logged_in_teacher.get(f"{url}/uzivo").data.decode()

    assert "Zatvoren</strong>" in body and "nove predaje se ne primaju" in body
    assert "nove predaje se ne primaju" in fragment
    assert "every 30s" in fragment


def test_the_fragment_of_another_teachers_assignment_is_404_but_an_admin_sees_it(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    other = seed_other_teacher(db)
    class_id = seed_class(db, teacher_id=other, code="OTHER00001")
    assignment_id = seed_assignment(db, class_id)
    url = f"/teacher/assignment/{assignment_id}/uzivo"

    assert logged_in_teacher.get(url).status_code == 404
    make_admin(db, me)
    assert logged_in_teacher.get(url).status_code == 200
