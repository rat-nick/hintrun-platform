"""NFR-15: a card that leads to one place is that link, and works by mouse and keyboard.

The size rule (every link and button at least 44x44 px) is part of the page audit,
tests/e2e/test_page_audit.py.
"""

import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import Student, login
from e2e.test_page_audit import seed_ids

pytestmark = pytest.mark.e2e


def test_the_whole_class_card_is_the_link(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/dashboard")
    card = page.locator(".hr-item--link").first
    box = card.bounding_box()
    assert box is not None
    # The empty area at the right edge of the card, away from the title text.
    page.mouse.click(box["x"] + box["width"] - 6, box["y"] + box["height"] / 2)
    page.wait_for_url("**/class/1")


def test_assignment_card_empty_area_opens_the_assignment(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    ids = seed_ids(e2e_db, student)
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    card = f"li.hr-item:has(a[href$='/assignment/{ids.assignment}'])"

    page.goto(f"{base_url}/class/1")
    page.locator(card).scroll_into_view_if_needed()
    box = page.locator(card).bounding_box()
    assert box is not None
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] - 4)
    page.wait_for_url(f"**/assignment/{ids.assignment}")


def test_card_is_one_tab_stop_and_is_named_by_its_title(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    ids = seed_ids(e2e_db, student)
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    card = page.locator(f"li.hr-item:has(a[href$='/assignment/{ids.assignment}'])")
    # Accessible name is the title only, not the card's whole text.
    expect(card.get_by_role("link", name="Podela ekrana", exact=True)).to_have_count(1)
    # Since the predmet page (ticket 144) the card holds one link, its title.
    assert card.locator("a").count() == 1
