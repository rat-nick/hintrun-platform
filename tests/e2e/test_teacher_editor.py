"""Ticket 104 in the browser: the teacher's reference solution field is the same editor
as the students', follows the language picker and offers no autocompletion."""

import time

import pytest
from playwright.sync_api import Browser, expect

from e2e.assignment_form import start_assignment
from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    design_colour,
    fill_editor,
    login,
    token_colour,
)

pytestmark = pytest.mark.e2e


def test_the_reference_solution_follows_the_language_picker_and_has_no_completion(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(page, base_url, SEEDED_CLASS_ID, f"Editor {time.monotonic_ns()}")
    fill_editor(page, "#ref", "    mov eax, 1\n")
    expect(page.locator("#ref")).to_have_value("    mov eax, 1\n")

    builtin = design_colour(page, "--code-builtin")
    assert token_colour(page, "eax", "#ref") != builtin  # Python: a plain name
    page.select_option("#ref-jezik", label="NASM")
    assert token_colour(page, "eax", "#ref") == builtin  # NASM: a register

    page.keyboard.press("Control+A")
    page.keyboard.type("pri")
    expect(page.locator(".cm-tooltip-autocomplete")).to_have_count(0)
    expect(page.locator("#ref")).to_have_value("pri")
    page.close()
