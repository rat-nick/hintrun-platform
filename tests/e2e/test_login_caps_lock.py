"""Ticket 145: the login page warns while Caps Lock is on and the field has focus."""

import pytest
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e


def press_key(page: Page, caps_lock: bool) -> None:
    # Playwright's keyboard does not switch the Caps Lock state, so the event says it.
    page.evaluate(
        """on => document.getElementById("pass").dispatchEvent(
            new KeyboardEvent("keydown", {key: "a", modifierCapsLock: on, bubbles: true}))""",
        caps_lock,
    )


def test_caps_lock_note_shows_and_hides(browser: Browser, base_url: str) -> None:
    page = browser.new_page()
    page.goto(f"{base_url}/login")
    note = page.locator("#caps-note")
    page.locator("#pass").focus()
    expect(note).to_have_text("")

    press_key(page, caps_lock=True)
    expect(note).to_have_text("Uključen je Caps Lock.")
    expect(note).to_have_attribute("aria-live", "polite")

    press_key(page, caps_lock=False)
    expect(note).to_have_text("")
    page.close()
