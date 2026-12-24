"""FR-103 in the browser: the assignment form's "Datum časa" field takes a date, and
opening an assignment without one gives it today (ticket 133)."""

import re
import time

import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.assignment_form import create_assignment
from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    login,
)
from hintrun.config import load_settings, school_today

pytestmark = pytest.mark.e2e

DATE_LABEL = "Datum časa"


def _new_assignment(page: Page, base_url: str, lesson_date: str) -> int:
    title = f"Datum časa {time.monotonic_ns()}"  # its own row, shared with no test
    return create_assignment(
        page, base_url, SEEDED_CLASS_ID, title, lesson_date=lesson_date
    )


def _save_and_wait(page: Page, assignment_id: int) -> None:
    """Save step 1 of the edit form (Dalje) and wait for step 2."""
    page.get_by_role("button", name="Dalje: Rešenje i testovi").click()
    page.wait_for_url(re.compile(rf"/teacher/assignment/{assignment_id}/edit/resenje$"))


def test_the_teacher_sets_changes_and_clears_the_lesson_date(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    assignment_id = _new_assignment(page, base_url, "2026-12-21")
    edit_url = f"{base_url}/teacher/assignment/{assignment_id}/edit/tekst"

    page.goto(edit_url)
    expect(page.get_by_label(DATE_LABEL)).to_have_value("2026-12-21")
    page.get_by_label(DATE_LABEL).fill("2026-12-22")
    _save_and_wait(page, assignment_id)
    page.goto(edit_url)
    expect(page.get_by_label(DATE_LABEL)).to_have_value("2026-12-22")
    page.get_by_label(DATE_LABEL).fill("")  # it is closed, so it may lose its date
    _save_and_wait(page, assignment_id)
    page.goto(edit_url)
    expect(page.get_by_label(DATE_LABEL)).to_have_value("")
    page.close()


def test_opening_an_assignment_without_a_date_gives_it_today(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    assignment_id = _new_assignment(page, base_url, "")
    settings = load_settings()

    before = school_today(settings)
    page.locator("[data-menu] summary").click()
    page.get_by_role("button", name="Otvori za predaje").click()
    # The answer is swapped in (no page load): the new page's menu is closed.
    expect(page.locator("[data-menu]")).not_to_have_attribute("open", "")
    page.locator("[data-menu] summary").click()
    expect(page.get_by_role("button", name="Zatvori za predaje")).to_be_visible()
    after = school_today(settings)
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/edit/tekst")

    stored = page.get_by_label(DATE_LABEL).input_value()
    assert stored in {before.isoformat(), after.isoformat()}  # either side of midnight
    page.close()
