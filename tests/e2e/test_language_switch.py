"""FR-85 (ticket 072) in the browser: the header switch changes the login page and the
layout between Serbian and English, and the choice survives a reload and a login."""

import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD

pytestmark = pytest.mark.e2e


def test_the_choice_survives_a_reload_and_a_login(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    page.goto(f"{base_url}/login")
    expect(page.locator("html")).to_have_attribute("lang", "sr-Latn")
    expect(page.get_by_role("button", name="Prijavi se")).to_be_visible()

    page.get_by_role("link", name="English").click()
    expect(page.locator("html")).to_have_attribute("lang", "en")
    expect(page.get_by_role("button", name="Log in")).to_be_visible()
    page.reload()
    expect(page.get_by_role("button", name="Log in")).to_be_visible()

    page.fill("input[name=username]", TEACHER_EMAIL)
    page.fill("input[name=password]", TEACHER_PASSWORD)
    page.click("button[type=submit]")
    expect(page.get_by_role("button", name="Log out")).to_be_visible()
    expect(page.locator("html")).to_have_attribute("lang", "en")

    page.get_by_role("link", name="Srpski").click()
    expect(page.get_by_role("button", name="Odjavi se")).to_be_visible()
    expect(page.locator("html")).to_have_attribute("lang", "sr-Latn")
    page.close()
