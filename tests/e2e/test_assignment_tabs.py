"""FR-107 (ticket 141) in the browser: the Više menu opens and Escape closes it, and
closing the assignment shows a toast with Poništi that reopens it. The test makes its
own assignment, so it shares no rows with the other browser tests."""

import re

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, login

pytestmark = pytest.mark.e2e


def _own_assignment(conn: psycopg.Connection) -> int:
    row = conn.execute(
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb, open, lesson_date) "
        "SELECT class_id, 'Tabovi 141', description, test_file, "
        "time_limit_ms, memory_limit_mb, TRUE, CURRENT_DATE FROM assignments "
        "WHERE title = 'Zbir brojeva' ORDER BY id LIMIT 1 RETURNING id",
    ).fetchone()
    assert row is not None
    conn.commit()
    return int(row[0])


def test_the_menu_closes_on_escape_and_a_close_can_be_undone(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    with psycopg.connect(e2e_db) as conn:
        assignment_id = _own_assignment(conn)
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/tekst")
    menu = page.locator("[data-menu]")

    menu.locator("summary").click()
    expect(page.get_by_role("link", name="Izmeni zadatak")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("link", name="Izmeni zadatak")).to_be_hidden()
    menu.locator("summary").click()
    page.get_by_role("heading", level=1).click()
    expect(page.get_by_role("link", name="Izmeni zadatak")).to_be_hidden()

    menu.locator("summary").click()
    page.get_by_role("button", name="Zatvori za predaje").click()
    page.wait_for_url(re.compile(r"/tekst\?promena=zatvoren"))
    toast = page.locator("[data-toast]")
    expect(toast).to_contain_text(
        "Zadatak je zatvoren. Učenici više ne mogu da predaju."
    )
    expect(
        page.locator(".hr-pagehead").get_by_text("Zatvoren", exact=True)
    ).to_be_visible()

    toast.get_by_role("button", name="Poništi").click()
    expect(
        page.locator(".hr-pagehead").get_by_text("Otvoren", exact=True)
    ).to_be_visible()
    expect(page.locator("[data-toast]")).to_have_count(0)
