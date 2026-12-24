"""FR-106 (ticket 165) in the browser: the course's Predaje tab and the Kursevi page's
combined list fit the screen at 1366 and 360 px and list the submissions."""

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, login
from e2e.test_class_progress_grid import (
    SIZES,
    add_attempt,
    page_scrolls_sideways,
    seed_live_class,
)

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("size", SIZES)
def test_predaje_and_kursevi_list_submissions_and_fit_the_screen(
    browser: Browser, base_url: str, e2e_db: str, size: str
) -> None:
    class_id, assignments, students = seed_live_class(e2e_db)
    with psycopg.connect(e2e_db) as conn:
        add_attempt(conn, assignments[0], students[0], ok=False)
        add_attempt(conn, assignments[0], students[0], ok=True)
        conn.commit()
    width, height = SIZES[size]
    page = browser.new_page(viewport={"width": width, "height": height})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)

    page.goto(f"{base_url}/teacher/class/{class_id}/predaje")
    expect(page.get_by_role("heading", name="Poslednje predaje")).to_be_visible()
    assert page.get_by_role("link", name="Otvori", exact=False).count() >= 2
    assert not page_scrolls_sideways(page)

    page.goto(f"{base_url}/teacher/")
    expect(
        page.get_by_role("heading", name="Poslednje predaje u svim kursevima")
    ).to_be_visible()
    expect(page.get_by_text("Live class").first).to_be_visible()
    assert page.get_by_role("link", name="Otvori", exact=False).count() >= 2
    assert not page_scrolls_sideways(page)
    page.close()
