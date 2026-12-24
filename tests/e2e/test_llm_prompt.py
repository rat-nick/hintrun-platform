"""Ticket 064 in the browser: "Kopiraj upit za LLM" copies the prompt from the form as typed."""

import time

import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.assignment_form import start_assignment
from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    fill_editor,
    login,
)
from e2e.test_web_assignments import flask_class_id

pytestmark = pytest.mark.e2e

CAPTURE = """() => {
  window.__copied = null;
  navigator.clipboard.writeText = (text) => { window.__copied = text; return Promise.resolve(); };
}"""


def copy_prompt(page: Page) -> str:
    # Firefox does not let a test read the clipboard, so the text is caught on its way.
    page.evaluate(CAPTURE)
    page.get_by_role("button", name="Kopiraj upit za LLM").click()
    expect(page.locator("[data-llm-status]")).to_have_text("Kopirano")
    return str(page.evaluate("window.__copied"))


def test_stdin_prompt_holds_the_unsaved_description_and_the_checkbox_adds_the_solution(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(
        page,
        base_url,
        SEEDED_CLASS_ID,
        f"Upit {time.monotonic_ns()}",
        description="Opis koji je sačuvan: $& zbir dva broja.",
    )

    plain = copy_prompt(page)
    assert "Opis koji je sačuvan: $& zbir dva broja." in plain
    assert "⟦" not in plain
    assert "=== REŠENJE ===" not in plain
    assert "referentno rešenje" not in plain

    fill_editor(page, "#ref", "print(1)")
    page.select_option("#ref-jezik", label="NASM")
    page.get_by_text("Traži i rešenje").click()
    asked = copy_prompt(page)
    assert "referentno rešenje u jeziku: NASM" in asked
    assert "print(1)" in asked and "(NASM)" in asked
    assert asked != plain
    page.close()


def test_web_prompt_holds_the_typed_sql(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(
        page,
        base_url,
        flask_class_id(e2e_db),
        f"Upit web {time.monotonic_ns()}",
        description="Prodavnica sa korisnicima.",
        kind="http",
    )
    fill_editor(page, "#sql", "CREATE TABLE korisnici (id INTEGER);")

    text = copy_prompt(page)

    assert "Prodavnica sa korisnicima." in text
    assert "CREATE TABLE korisnici (id INTEGER);" in text
    assert "Primer testova: zamenite ga svojim" in text
    page.close()


def test_the_foldout_shows_the_prompt_without_the_button(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(page, base_url, SEEDED_CLASS_ID, f"Upit 3 {time.monotonic_ns()}")
    page.get_by_text("Upit za LLM", exact=True).click()
    expect(page.get_by_text("PRAVILA").first).to_be_visible()
    page.close()
