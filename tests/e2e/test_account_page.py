"""FR-102 (ticket 132) in the browser: the theme form on Moj nalog works with
JavaScript off and comes back to the same page with the theme applied."""

import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import Student, login

pytestmark = pytest.mark.e2e


def test_saving_a_theme_without_javascript(
    browser: Browser, base_url: str, student: Student
) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/account")
    expect(page.get_by_role("heading", name="Moj nalog")).to_be_visible()

    page.locator("input[name=theme][value=dark]").check()
    page.get_by_role("button", name="Sačuvaj izgled").click()

    expect(page).to_have_url(f"{base_url}/account")
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.locator("input[name=theme][value=dark]")).to_be_checked()
    context.close()


def test_the_student_page_has_no_language_section(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/account")
    expect(page.get_by_role("heading", name="Izgled")).to_be_visible()
    expect(page.get_by_role("heading", name="Jezik")).to_have_count(0)
    page.close()


def test_the_account_page_has_no_sideways_scroll_at_360_px(
    browser: Browser, base_url: str, student: Student
) -> None:
    context = browser.new_context(viewport={"width": 360, "height": 740})
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/account")
    expect(page.get_by_role("heading", name="Izgled")).to_be_visible()
    fits = page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert fits
    context.close()
