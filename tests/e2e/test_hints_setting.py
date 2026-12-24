"""FR-96 in the browser: the teacher turns hints off on the assignment form, and the
student's failing attempt shows why there is no hint button (ticket 111)."""

import time

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.assignment_form import ONE_CASE, fill_cases, go_to_settings, start_assignment
from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    RunningWorker,
    Student,
    fill_code,
    login,
)

pytestmark = pytest.mark.e2e

HINTS_LABEL = "Saveti kad test ne prođe"
COMPLETION_LABEL = "Dopuna koda u editoru"
RESULT_TIMEOUT_MS = 20_000


def test_the_teacher_turns_hints_off_and_the_failing_attempt_says_so(
    browser: Browser,
    base_url: str,
    worker: RunningWorker,
    student: Student,
    e2e_db: str,
) -> None:
    teacher = browser.new_page()
    login(teacher, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    title = (
        f"Bez saveta {time.monotonic_ns()}"  # its own row, shared with no other test
    )

    assignment_id = start_assignment(teacher, base_url, SEEDED_CLASS_ID, title)
    fill_cases(teacher, ONE_CASE)
    go_to_settings(teacher)
    expect(teacher.get_by_label(HINTS_LABEL)).to_be_checked()
    expect(teacher.get_by_label(COMPLETION_LABEL)).to_be_checked()
    teacher.get_by_label(HINTS_LABEL).uncheck()
    teacher.get_by_role("button", name="Ostavi zatvoren").click()
    teacher.wait_for_url(lambda url: "/edit/" not in url)  # the save went through
    expect(teacher.get_by_role("heading", name=title)).to_be_visible()
    teacher.goto(f"{base_url}/teacher/assignment/{assignment_id}/edit/podesavanja")
    expect(teacher.get_by_label(HINTS_LABEL)).not_to_be_checked()
    teacher.close()
    with psycopg.connect(e2e_db) as conn:
        conn.execute(
            "UPDATE assignments SET open = true WHERE id = %s", (assignment_id,)
        )

    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/assignment/{assignment_id}")
    fill_code(page, "print(2)\n")
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)

    expect(page.get_by_role("heading", name="Saveti su isključeni")).to_be_visible()
    expect(
        page.get_by_text("Za ovaj zadatak nastavnik je isključio savete")
    ).to_be_visible()
    expect(page.get_by_role("button", name="Zatraži savet")).to_have_count(0)
    expect(page.locator(".hr-pick")).to_have_count(0)
    expect(page.locator(".hr-tests__row")).to_have_count(1)  # the results as before
    page.close()
