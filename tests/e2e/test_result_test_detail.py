"""FR-57: the result page folds each visible test open to its input and outputs.

No JavaScript is involved: this is plain <details>, so the test only clicks a summary.
"""

import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import RunningWorker, Student, fill_code, login

pytestmark = pytest.mark.e2e

ASSIGNMENT_TITLE = "Zbir brojeva"
RESULT_TIMEOUT_MS = 20_000
# Right for "one number" (5) and wrong for every other case.
CODE = "print(5)\n"


def test_failing_visible_tests_start_open_and_passing_ones_closed(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    fill_code(page, CODE)
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)

    passing = page.locator("details.hr-testcase", has_text="one number")
    failing = page.locator("details.hr-testcase", has_text="three numbers")
    expect(passing).not_to_have_attribute("open", "")
    expect(failing).to_have_attribute("open", "")
    # The failing test shows what it was given, what it should print and what it printed.
    expect(failing.locator(".hr-io__body").nth(0)).to_contain_text("3")
    expect(failing.locator(".hr-io__body").nth(1)).to_have_text("6")
    expect(failing.locator(".hr-io__body").nth(2)).to_have_text("5")

    passing.locator("summary").click()
    expect(passing).to_have_attribute("open", "")
    expect(passing.locator(".hr-io__body").nth(1)).to_have_text("5")

    # The hidden cases stay a count: their names are not on the page.
    assert "zero numbers" not in page.content()
