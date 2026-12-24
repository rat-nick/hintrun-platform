"""FR-94 (ticket 109): the landing page at "/" in a browser."""

import re

import pytest
from playwright.sync_api import Browser, expect

pytestmark = pytest.mark.e2e

HEADINGS_SR = [
    "Kako radi",
    "Šta dobijaju nastavnici i učenici",
    "Jezici",
    "Privatnost i bezbednost",
    "Za škole i fakultete",
    "Lista čekanja",
]
SERBIAN_LETTERS = re.compile("[čćšžđČĆŠŽĐ]")


def test_every_section_is_there_and_the_hero_button_jumps_to_the_waitlist(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_context(java_script_enabled=False).new_page()
    page.goto(base_url + "/")

    expect(page.get_by_role("heading", level=1)).to_contain_text(
        "Vežbanje programiranja"
    )
    for name in HEADINGS_SR:
        expect(page.get_by_role("heading", name=name)).to_be_visible()
    headings = page.locator("h2").all_inner_texts()
    assert headings == HEADINGS_SR

    page.get_by_role("link", name="Prijavite se na listu čekanja").click()
    assert page.url.endswith("/#lista-cekanja")
    expect(page.locator("#lista-cekanja")).to_be_in_viewport()
    expect(page.locator("footer a")).to_have_attribute("href", "/login")

    page.locator("header").get_by_role("link", name="Prijava", exact=True).click()
    page.wait_for_url("**/login")


def test_the_english_switch_translates_the_whole_page(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_context(java_script_enabled=False).new_page()
    page.goto(base_url + "/")
    page.get_by_role("link", name="English").click()

    expect(page.locator("html")).to_have_attribute("lang", "en")
    expect(page.get_by_role("heading", name="How it works")).to_be_visible()
    words = page.locator("main").inner_text()
    assert not SERBIAN_LETTERS.search(words), words
    assert "Join the waitlist" in words
    page.get_by_role("link", name="Srpski").click()
    expect(page.get_by_role("heading", name="Kako radi")).to_be_visible()
