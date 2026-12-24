"""FR-113, ticket 170: after a failed run the result side shows the first test that did
not pass (open, with the error message inside it), then the hint panel, then the other
tests, as the T10 boards do. The compile-error case is in test_nasm.py."""

import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import RunningWorker, Student, fill_code, login

pytestmark = pytest.mark.e2e

RESULT_TIMEOUT_MS = 20_000

ORDER_SCRIPT = """() => {
  const side = document.querySelector('.hr-split__side');
  const ids = ['first-area', 'hint-area', 'tests-area'];
  const tops = ids.map((id) => side.querySelector('#' + id).getBoundingClientRect().top);
  const score = side.querySelector('.hr-scorehead').getBoundingClientRect().top;
  return [score, ...tops];
}"""


def _submit(page: Page, base_url: str, student: Student, code: str) -> None:
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name="Zbir brojeva").first.click()
    fill_code(page, code)
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)


def _assert_order(page: Page) -> None:
    tops = page.evaluate(ORDER_SCRIPT)
    assert tops == sorted(tops), tops
    assert len(set(tops)) == 4, tops


def test_a_wrong_output_shows_the_failing_test_then_the_hint_then_the_rest(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    worker.require_alive()
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    _submit(page, base_url, student, "print(-12345)\n")

    first = page.locator("#first-area details[open]")
    expect(first).to_have_count(1)
    expect(first).to_contain_text("Očekivani izlaz")
    expect(first).to_contain_text("Izlaz tvog programa")
    expect(page.locator("#first-area #greska")).to_have_count(0)
    expect(page.locator("#hint-area")).to_contain_text("Savet")
    expect(page.locator("#tests-area .hr-tests__row").first).to_be_visible()
    _assert_order(page)


def test_a_crash_puts_the_error_message_inside_the_failing_test(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    worker.require_alive()
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    _submit(page, base_url, student, "print(undefined_name)\n")

    error = page.locator("#first-area details[open] #greska")
    expect(error).to_contain_text("NameError")
    expect(error).to_have_attribute("data-error-line", "1")
    expect(page.get_by_text("Poruka o grešci", exact=True)).to_have_count(0)
    expect(page.locator(".hr-editor__cm .cm-line.hr-error-line")).to_have_text(
        "print(undefined_name)"
    )
    _assert_order(page)


def test_two_crashing_tests_each_show_their_own_error_when_the_result_arrives(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    """Ticket 192: the result arrives by polling (out-of-band swaps) with one message
    per crashed visible test. The visible tests read n first: 1, 3 and 2."""
    worker.require_alive()
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    code = "n = int(input())\nif n == 1:\n    first_missing\nsecond_missing\n"
    _submit(page, base_url, student, code)

    first = page.locator("#first-area details[open] #greska")
    expect(first).to_contain_text("first_missing")
    expect(first).to_have_attribute("data-error-line", "3")
    later = page.locator("#tests-area #greska-2")
    expect(later).to_have_count(1)
    expect(later).to_contain_text("second_missing")
    expect(page.locator("#greska")).to_have_count(1)
