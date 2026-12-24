"""Ticket 153: the admin page is four tabs, each at its own address (T11)."""

import re
from collections.abc import Iterator

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import make_admin, teacher_id_of
from web_helpers import EMAIL, post_form

ADDRESSES = ["/admin/", "/admin/statistika", "/admin/nalozi", "/admin/waitlist"]
STATISTICS_IDS = [
    "aktivnost",
    "od-pocetka",
    "ai-h",
    "usl-h",
    "red-h",
]


@pytest.fixture
def admin(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> FlaskClient:
    make_admin(db, teacher_id_of(db, EMAIL))
    return logged_in_teacher


def page(client: FlaskClient, url: str) -> str:
    return client.get(url).get_data(as_text=True)


def current_tab(html: str) -> str:
    match = re.search(
        r"coursetabs.*?<a href=\"([^\"]+)\" aria-current=\"page\"", html, re.DOTALL
    )
    assert match
    return match.group(1)


@pytest.mark.parametrize("url", ADDRESSES)
def test_every_tab_has_the_head_and_the_four_tab_links(
    admin: FlaskClient, url: str
) -> None:
    html = page(admin, url)
    assert "Administracija" in html
    assert "Ova stranica ne prikazuje imena ni korisnička imena učenika." in html
    for address in ADDRESSES[:3]:
        assert f'<a href="{address}"' in html
    assert re.search(r'<a href="/admin/waitlist"[^>]*>Lista čekanja \(0\)</a>', html)


def test_each_tab_marks_itself_as_current(admin: FlaskClient) -> None:
    assert [current_tab(page(admin, url)) for url in ADDRESSES] == ADDRESSES


def test_statistics_sections_are_on_statistika_not_on_pregled(
    admin: FlaskClient,
) -> None:
    statistics = page(admin, "/admin/statistika")
    overview = page(admin, "/admin/")
    for section_id in STATISTICS_IDS:
        assert f'id="{section_id}"' in statistics, section_id
        assert f'id="{section_id}"' not in overview, section_id
    assert "Statistika" in overview


def test_accounts_hold_the_teacher_table_and_both_forms(admin: FlaskClient) -> None:
    html = page(admin, "/admin/nalozi")
    for text in (
        "Bolji saveti nastavnika",
        "Novi nastavnik",
        "Nova lozinka za učenika",
    ):
        assert text in html
    assert 'id="red-h"' not in html


@pytest.fixture
def clean_waitlist(db: psycopg.Connection) -> Iterator[None]:
    """The `db` fixture does not empty this table; a left row broke test_waitlist.py."""
    yield
    db.rollback()
    db.execute("TRUNCATE waitlist_entries")
    db.commit()


def test_waitlist_tab_counts_entries(
    admin: FlaskClient, db: psycopg.Connection, clean_waitlist: None
) -> None:
    db.execute(
        "INSERT INTO waitlist_entries (name, email, institution, role, language, consented_at)"
        " VALUES ('A', 'a@example.com', 'Škola', 'teacher', 'sr', now())"
    )
    db.commit()
    assert "Lista čekanja (1)" in page(admin, "/admin/waitlist")
    assert "Lista čekanja (1)" in page(admin, "/admin/")


def test_a_refused_teacher_form_renders_nalozi_with_the_error(
    admin: FlaskClient,
) -> None:
    response = post_form(
        admin,
        "/admin/teachers",
        {"name": "X", "email": "no-at-sign", "password": "x", "confirmation": "x"},
    )
    html = response.get_data(as_text=True)
    assert response.status_code == 400
    assert current_tab(html) == "/admin/nalozi"
    assert "Nalog nije napravljen" in html


def test_a_refused_student_form_renders_nalozi_with_the_error(
    admin: FlaskClient,
) -> None:
    response = post_form(admin, "/admin/student-password", {"username": "nema"})
    html = response.get_data(as_text=True)
    assert response.status_code == 400
    assert current_tab(html) == "/admin/nalozi"
    assert "Nema učenika sa tim korisničkim imenom." in html


@pytest.mark.parametrize("url", ADDRESSES)
def test_non_admins_get_404(logged_in_teacher: FlaskClient, url: str) -> None:
    assert logged_in_teacher.get(url).status_code == 404
