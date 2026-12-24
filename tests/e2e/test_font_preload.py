"""Ticket 140: the web font is ready at first paint, so the page never swaps fonts."""

import pytest
from playwright.sync_api import Browser

from e2e.conftest import Student, login

pytestmark = pytest.mark.e2e

FONT = '16px "Atkinson Hyperlegible Next"'


def test_font_is_loaded_at_dom_content_loaded_without_preload_warnings(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = browser.new_page()
    messages: list[str] = []
    page.on("console", lambda message: messages.append(message.text))

    page.goto(f"{base_url}/login", wait_until="load")
    page.reload(wait_until="domcontentloaded")
    assert page.evaluate(f"document.fonts.check('{FONT}')") is True, "login"

    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/dashboard", wait_until="load")
    page.reload(wait_until="domcontentloaded")
    assert page.evaluate(f"document.fonts.check('{FONT}')") is True, "dashboard"

    page.wait_for_timeout(1500)  # Chrome warns about unused preloads a moment later
    assert not [m for m in messages if "preloaded" in m], messages
    page.close()
