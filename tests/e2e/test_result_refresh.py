"""FR-11: the student's results page shows the result on its own, without a reload.

Ticket 022's bug: the teacher's Firefox ignored the meta refresh, so the page waited
forever. Firefox here blocks meta refresh the same way, so only the htmx polling
(D10) can bring the result in.
"""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import RunningWorker, Student, fill_code

pytestmark = pytest.mark.e2e

REFERENCE_SOLUTION = (
    Path(__file__).resolve().parents[2] / "docs/examples/assignment_sum/solution.py"
)
ASSIGNMENT_TITLE = "Zbir brojeva"
# The check runs in about a second, the page polls every second. Generous for a slow
# Docker start, short enough that a page that never refreshes fails quickly.
RESULT_TIMEOUT_MS = 20_000


def test_the_result_appears_without_a_reload(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    page = browser.new_page()
    page.goto(f"{base_url}/login")
    page.fill("input[name=username]", student.username)
    page.fill("input[name=password]", student.password)
    page.click("button[type=submit]")
    # Wait for the login to land: a goto now would cancel the POST.
    page.wait_for_url(lambda url: "/login" not in url)

    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    fill_code(page, REFERENCE_SOLUTION.read_text())

    with worker.paused():
        page.click("button:has-text('Predaj rešenje')")
        page.wait_for_url("**/results/**")
        # The page must be waiting first, or this test would pass without a refresh.
        expect(page.locator(".hr-wait")).to_be_visible()

    # From here the test only watches: no reload, no navigation of its own.
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)
    expect(page.locator(".hr-solved")).to_be_visible()
    expect(page.locator(".hr-wait")).to_have_count(0)


def test_a_passed_check_arrives_in_place_and_the_code_stays_read_only(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    """Ticket 122: no navigation (a marker on window survives), the status tag, the score
    line and the results are the ones a fresh load shows, and the code is not an editor."""
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    page.goto(f"{base_url}/login")
    page.fill("input[name=username]", student.username)
    page.fill("input[name=password]", student.password)
    page.click("button[type=submit]")
    page.wait_for_url(lambda url: "/login" not in url)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    fill_code(page, REFERENCE_SOLUTION.read_text())

    with worker.paused():
        page.click("button:has-text('Predaj rešenje')")
        page.wait_for_url("**/results/**")
        expect(page.locator(".hr-wait")).to_be_visible()
        page.evaluate("window.__notReloaded = true")

    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)
    assert page.evaluate("window.__notReloaded") is True, "the page reloaded"
    expect(page.locator("#result-announce")).to_contain_text("testova prošlo")
    expect(page.locator("pre.hr-code")).to_be_visible()
    expect(page.locator("textarea[name=code]")).to_have_count(0)
    expect(page.locator(".hr-work")).to_have_class(re.compile("hr-work--done"))
    work_class = sorted((page.locator(".hr-work").get_attribute("class") or "").split())
    meta = page.locator(".hr-pagehead__meta").inner_text()
    results = _without_age(page.locator(".hr-split__side").inner_text())

    page.reload()
    assert (
        sorted((page.locator(".hr-work").get_attribute("class") or "").split())
        == work_class
    )
    assert page.locator(".hr-pagehead__meta").inner_text() == meta
    assert _without_age(page.locator(".hr-split__side").inner_text()) == results


def _without_age(text: str) -> str:
    """The score line says how long ago the check was ("pre 3 s"); that keeps ticking."""
    return re.sub(r"pre \d+ \w+", "pre N", text)
