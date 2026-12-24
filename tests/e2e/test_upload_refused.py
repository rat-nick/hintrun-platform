"""FR-32 in the browser: a file PostgreSQL cannot store says what to do, not a 500."""

import pytest
from playwright.sync_api import Browser, FilePayload, expect

from e2e.conftest import Student, login

pytestmark = pytest.mark.e2e


def test_a_utf16_file_is_refused_with_a_message(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name="Zbir brojeva").first.click()
    page.click("summary:has-text('Predaj fajl')")
    page.set_input_files(
        "#file",
        FilePayload(
            name="resenje.py",
            mimeType="text/x-python",
            buffer="print(1)\n".encode("utf-16-le"),
        ),
    )

    page.click("button:has-text('Predaj rešenje')")

    expect(page.locator("#file-err")).to_contain_text("ne može da se pročita kao tekst")
