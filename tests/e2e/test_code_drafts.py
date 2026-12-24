"""FR-110 (ticket 147): the code a student types is saved on the server, so after logging
out it is there again on another PC (here: a fresh browser context, nothing shared)."""

import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import Student, code_text, fill_code, login

pytestmark = pytest.mark.e2e

ASSIGNMENT_TITLE = "Zbir brojeva"
# config.toml web.draft_save_interval_s is 10; the save and its answer on top.
SAVED_TIMEOUT_MS = 15_000
DRAFT_HELP = "Ovde je tvoj nacrt (sačuvan"


def _open_assignment(page: Page, base_url: str, student: Student) -> None:
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    expect(page.locator(".hr-editor__cm .cm-content")).to_be_visible()


def _log_out(page: Page) -> None:
    page.get_by_role("button", name="Odjavi se").click()
    page.wait_for_url(lambda url: "/assignment/" not in url)


def _code_on_a_fresh_pc(browser: Browser, base_url: str, student: Student) -> Page:
    context = browser.new_context(viewport={"width": 1600, "height": 780})
    page = context.new_page()
    _open_assignment(page, base_url, student)
    return page


def test_typed_code_is_there_after_logging_in_on_another_pc(
    browser: Browser, base_url: str, student: Student
) -> None:
    first = browser.new_context(viewport={"width": 1600, "height": 780})
    page = first.new_page()
    _open_assignment(page, base_url, student)
    note = page.locator("[data-draft-note]")
    expect(note).to_be_hidden()  # nothing saved yet, nothing to say

    typed = "x = 'NACRT_NA_DRUGOM_RACUNARU'\n"
    fill_code(page, typed)
    expect(note).to_contain_text("Nacrt sačuvan pre", timeout=SAVED_TIMEOUT_MS)
    expect(note).to_contain_text(" s")
    # Unchanged code sends nothing, however long the page stays open.
    saves: list[str] = []
    page.on("request", lambda r: saves.append(r.url) if "/draft" in r.url else None)
    page.wait_for_timeout(SAVED_TIMEOUT_MS)
    assert saves == []
    _log_out(page)
    first.close()

    page = _code_on_a_fresh_pc(browser, base_url, student)
    assert code_text(page) == typed
    expect(page.locator(".hr-editor__cm .cm-content")).to_contain_text(
        "NACRT_NA_DRUGOM_RACUNARU"
    )
    expect(page.locator("#code-help")).to_contain_text(DRAFT_HELP)
    # The page knows when the shown draft was saved and says so without a save.
    expect(page.locator("[data-draft-note]")).to_contain_text("Nacrt sačuvan pre")


def test_logging_out_right_after_typing_still_saves_the_draft(
    browser: Browser, base_url: str, student: Student
) -> None:
    """The logout waits for the save: sent when the page goes away, it would arrive
    after the session ended."""
    first = browser.new_context()
    page = first.new_page()
    _open_assignment(page, base_url, student)
    typed = "x = 'ODMAH_ODJAVA'\n"
    fill_code(page, typed)
    _log_out(page)
    first.close()

    page = _code_on_a_fresh_pc(browser, base_url, student)
    assert code_text(page) == typed


def test_without_javascript_there_is_no_note(
    browser: Browser, base_url: str, student: Student
) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    expect(page.locator("textarea[name=code]")).to_be_visible()
    expect(page.locator("[data-draft-note]")).to_be_hidden()
