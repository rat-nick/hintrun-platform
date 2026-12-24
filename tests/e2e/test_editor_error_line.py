"""FR-110: the editor marks the line a Python crash names (ticket 151). The build-error
case (C) is in test_c_cpp.py."""

import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import RunningWorker, Student, fill_code, login

pytestmark = pytest.mark.e2e

RESULT_TIMEOUT_MS = 20_000


def test_the_editor_marks_the_failing_line_of_a_python_crash(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    worker.require_alive()
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name="Zbir brojeva").first.click()
    fill_code(page, "a = 1\nb = int(input())\nprint(a + undefined_name)\n")
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")

    expect(page.locator("#greska")).to_have_attribute(
        "data-error-line", "3", timeout=RESULT_TIMEOUT_MS
    )
    expect(page.locator(".hr-editor__cm .cm-line.hr-error-line")).to_have_text(
        "print(a + undefined_name)"
    )
