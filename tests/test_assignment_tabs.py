"""The teacher's assignment page: one head, four tabs, the Više menu and Poništi
(FR-107, T-4)."""

import datetime
import logging

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    make_admin,
    seed_assignment,
    seed_class_with_student,
    seed_other_teacher,
    teacher_id_of,
)
from web_helpers import EMAIL, post_form

TAB_PATHS = {
    "uzivo": "",
    "tekst": "/tekst",
    "submissions": "/submissions",
    "hints": "/hints",
}
TAB_LABELS = {
    "uzivo": "Uživo",
    "tekst": "Tekst i testovi",
    "submissions": "Sve predaje",
    "hints": "Saveti",
}


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


@pytest.fixture
def assignment_id(me: int, db: psycopg.Connection) -> int:
    class_id, _ = seed_class_with_student(db, me, "TABS000001", "s-1")
    return seed_assignment(db, class_id)


def _get(client: FlaskClient, assignment_id: int, tab: str) -> str:
    response = client.get(f"/teacher/assignment/{assignment_id}{TAB_PATHS[tab]}")
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _fields(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, object]]:
    return [
        r.fields  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == event
    ]


@pytest.mark.parametrize("tab", list(TAB_PATHS))
def test_every_tab_has_the_same_head_and_marks_itself(
    logged_in_teacher: FlaskClient, assignment_id: int, tab: str
) -> None:
    page = _get(logged_in_teacher, assignment_id, tab)

    assert "<h1" in page and "Zbir" in page
    assert "Otvoren" in page
    assert "2 testa (1 vidljiv, 1 skriven)" in page
    assert "1000 ms po testu" in page and "128 MB memorije" in page
    for label in TAB_LABELS.values():
        assert f">{label}</a>" in page
    assert f'aria-current="page">{TAB_LABELS[tab]}</a>' in page


def test_each_tab_shows_its_own_content_and_not_the_others(
    logged_in_teacher: FlaskClient, assignment_id: int
) -> None:
    pages = {tab: _get(logged_in_teacher, assignment_id, tab) for tab in TAB_PATHS}

    assert "Gde razred zapinje" in pages["uzivo"]
    assert "Tekst zadatka" not in pages["uzivo"]
    assert "Arhiviraj zadatak" not in pages["uzivo"]
    assert "Tekst zadatka" in pages["tekst"]
    assert "Arhiviraj zadatak" in pages["tekst"]
    assert "Gde razred zapinje" not in pages["tekst"]
    assert "Gde razred zapinje" not in pages["submissions"]
    assert "Tekst zadatka" not in pages["hints"]


def test_the_text_tab_lists_every_test_with_input_output_and_visibility(
    logged_in_teacher: FlaskClient, assignment_id: int
) -> None:
    page = _get(logged_in_teacher, assignment_id, "tekst")

    assert "SECRET_HIDDEN_CASE" in page and "visible one" in page
    assert "Skriven" in page and "Vidljiv" in page
    assert "Očekivani izlaz" in page and "Ulaz" in page


@pytest.mark.parametrize("tab", list(TAB_PATHS))
def test_another_teachers_assignment_is_a_404_on_every_tab(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, tab: str
) -> None:
    other = seed_other_teacher(db)
    class_id, _ = seed_class_with_student(db, other, "OTHER00001", "o-1")
    foreign = seed_assignment(db, class_id)

    response = logged_in_teacher.get(f"/teacher/assignment/{foreign}{TAB_PATHS[tab]}")

    assert response.status_code == 404


def test_an_admin_sees_every_tab_of_another_teachers_assignment(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    other = seed_other_teacher(db)
    class_id, _ = seed_class_with_student(db, other, "OTHER00002", "o-2")
    foreign = seed_assignment(db, class_id)
    make_admin(db, me)

    for tab in TAB_PATHS:
        assert _get(logged_in_teacher, foreign, tab)


def test_the_menu_is_a_details_with_the_three_actions(
    logged_in_teacher: FlaskClient, assignment_id: int
) -> None:
    page = _get(logged_in_teacher, assignment_id, "uzivo")

    assert "<details" in page and "data-menu" in page
    assert "Izmeni zadatak" in page
    assert "Kopiraj u drugi kurs" in page
    assert "Zatvori za predaje" in page and "Otvori za predaje" not in page


def test_a_closed_assignment_offers_to_open_and_an_archived_one_neither(
    logged_in_teacher: FlaskClient, assignment_id: int, db: psycopg.Connection
) -> None:
    db.execute("UPDATE assignments SET open = FALSE WHERE id = %s", (assignment_id,))
    db.commit()
    closed = _get(logged_in_teacher, assignment_id, "uzivo")
    assert "Otvori za predaje" in closed and "Zatvori za predaje" not in closed
    assert "Zatvoren" in closed

    db.execute(
        "UPDATE assignments SET archived_at = now() WHERE id = %s", (assignment_id,)
    )
    db.commit()
    archived = _get(logged_in_teacher, assignment_id, "uzivo")
    assert "Otvori za predaje" not in archived and "Zatvori za predaje" not in archived
    assert "Izmeni zadatak" not in archived


def test_the_meta_line_names_the_lesson_date(
    logged_in_teacher: FlaskClient, assignment_id: int, db: psycopg.Connection
) -> None:
    assert "Čas:" not in _get(logged_in_teacher, assignment_id, "uzivo")
    db.execute(
        "UPDATE assignments SET lesson_date = %s WHERE id = %s",
        (datetime.date(2020, 3, 5), assignment_id),
    )
    db.commit()

    assert "Čas: 5. 3. 2020." in _get(logged_in_teacher, assignment_id, "uzivo")


@pytest.mark.parametrize("tab", list(TAB_PATHS))
def test_closing_returns_to_the_same_tab_with_the_notice_and_undo(
    logged_in_teacher: FlaskClient,
    assignment_id: int,
    me: int,
    caplog: pytest.LogCaptureFixture,
    tab: str,
) -> None:
    with caplog.at_level(logging.INFO):
        response = post_form(
            logged_in_teacher,
            f"/teacher/assignment/{assignment_id}/open",
            {"open": "0", "tab": tab},
        )
    assert response.status_code == 303
    location = response.headers["Location"]
    assert location.split("?")[0].endswith(
        f"/teacher/assignment/{assignment_id}{TAB_PATHS[tab]}"
    )
    assert _fields(caplog, "assignment_closed") == [
        {"assignment_id": assignment_id, "actor_id": me}
    ]

    page = logged_in_teacher.get(location).get_data(as_text=True)
    assert "Zadatak je zatvoren. Učenici više ne mogu da predaju." in page
    assert "Poništi" in page and 'name="ponisti"' in page
    assert "Zatvoren" in page


def test_undo_reopens_logs_the_undo_and_keeps_the_lesson_date(
    logged_in_teacher: FlaskClient,
    assignment_id: int,
    db: psycopg.Connection,
    me: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db.execute(
        "UPDATE assignments SET open = FALSE, lesson_date = %s WHERE id = %s",
        (datetime.date(2020, 3, 5), assignment_id),
    )
    db.commit()

    with caplog.at_level(logging.INFO):
        response = post_form(
            logged_in_teacher,
            f"/teacher/assignment/{assignment_id}/open",
            {"open": "1", "ponisti": "1", "tab": "tekst"},
        )

    assert response.headers["Location"].endswith(
        f"/teacher/assignment/{assignment_id}/tekst"
    )
    row = db.execute(
        "SELECT open, lesson_date FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row == (True, datetime.date(2020, 3, 5))
    assert _fields(caplog, "assignment_close_undone") == [
        {"assignment_id": assignment_id, "actor_id": me}
    ]
    assert _fields(caplog, "assignment_opened") == []


def test_a_forged_tab_field_lands_on_the_default_tab(
    logged_in_teacher: FlaskClient, assignment_id: int
) -> None:
    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/open",
        {"open": "0", "tab": "http://evil.example/"},
    )

    assert (
        response.headers["Location"]
        .split("?")[0]
        .endswith(f"/teacher/assignment/{assignment_id}")
    )


def test_archive_and_restore_land_on_the_text_tab(
    logged_in_teacher: FlaskClient, assignment_id: int
) -> None:
    archived = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/archive",
        {"confirm": "1"},
    )
    assert "/tekst" in archived.headers["Location"]
    restored = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/restore"
    )
    assert "/tekst" in restored.headers["Location"]
