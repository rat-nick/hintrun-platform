"""FR-87: on the result page a student picks the failing test a hint is about.

The seeded "Zbir brojeva" has three visible tests and hidden ones. `print(5)` passes
"one number" only, so two visible tests fail and a hidden one fails too.
"""

import re

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import RunningWorker, Student, fill_code, login

pytestmark = pytest.mark.e2e

ASSIGNMENT_TITLE = "Zbir brojeva"
RESULT_TIMEOUT_MS = 20_000
CODE = "print(5)\n"


def submit_and_wait(page: Page, base_url: str, student: Student) -> int:
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    fill_code(page, CODE)
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)
    match = re.search(r"/results/(\d+)", page.url)
    assert match is not None
    return int(match.group(1))


def stored_choice(e2e_db: str, submission_id: int) -> tuple[bool, str | None, bool]:
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT hint_requested_at IS NOT NULL, hint_test, hint_hidden "
            "FROM submissions WHERE id = %s",
            (submission_id,),
        ).fetchone()
    assert row is not None
    return bool(row[0]), row[1], bool(row[2])


def row_button(page: Page, name: str):  # type: ignore[no-untyped-def]
    return page.get_by_role("button", name=f"Savet za ovaj test: {name}")


def test_a_row_button_asks_at_once_with_its_test(
    browser: Browser,
    base_url: str,
    worker: RunningWorker,
    student: Student,
    e2e_db: str,
) -> None:
    page = browser.new_page()
    submission_id = submit_and_wait(page, base_url, student)
    # Passed tests carry no button; the failing two and the hidden row do.
    expect(page.locator(".hr-pick")).to_have_count(3)
    expect(page.locator("input[type=checkbox][name=test]")).to_have_count(0)

    # Keyboard reachable, a 44 px target, and pressing it leaves the details alone.
    box = page.locator(".hr-pick").first.bounding_box()
    assert box is not None and box["width"] >= 44 and box["height"] >= 44
    row_button(page, "three numbers").focus()
    expect(row_button(page, "three numbers")).to_be_focused()
    open_before = page.locator("details.hr-testcase[open]").count()
    page.locator("details.hr-testcase").last.locator("summary").click()
    assert page.locator("details.hr-testcase[open]").count() != open_before
    assert stored_choice(e2e_db, submission_id)[0] is False  # opening asks nothing

    row_button(page, "three numbers").click()
    expect(page.locator(".hr-pick")).to_have_count(0, timeout=RESULT_TIMEOUT_MS)

    assert stored_choice(e2e_db, submission_id) == (True, "three numbers", False)


def test_the_hidden_rows_button_is_stored_as_hidden(
    browser: Browser,
    base_url: str,
    worker: RunningWorker,
    student: Student,
    e2e_db: str,
) -> None:
    page = browser.new_page()
    submission_id = submit_and_wait(page, base_url, student)

    page.locator(".hr-tests__row--hidden .hr-pick").click()
    expect(page.locator(".hr-pick")).to_have_count(0, timeout=RESULT_TIMEOUT_MS)

    assert stored_choice(e2e_db, submission_id) == (True, None, True)


def test_asking_without_changing_the_select_asks_about_the_first_failing_test(
    browser: Browser,
    base_url: str,
    worker: RunningWorker,
    student: Student,
    e2e_db: str,
) -> None:
    page = browser.new_page()
    submission_id = submit_and_wait(page, base_url, student)

    page.get_by_role("button", name="Zatraži savet").click()
    expect(page.locator(".hr-pick")).to_have_count(0, timeout=RESULT_TIMEOUT_MS)

    assert stored_choice(e2e_db, submission_id) == (True, "three numbers", False)


def test_changing_the_select_asks_about_the_other_test(
    browser: Browser,
    base_url: str,
    worker: RunningWorker,
    student: Student,
    e2e_db: str,
) -> None:
    page = browser.new_page()
    submission_id = submit_and_wait(page, base_url, student)

    page.get_by_label("Savet za test").select_option(value="negative numbers")
    page.get_by_role("button", name="Zatraži savet").click()
    expect(page.locator(".hr-pick")).to_have_count(0, timeout=RESULT_TIMEOUT_MS)

    assert stored_choice(e2e_db, submission_id) == (True, "negative numbers", False)
