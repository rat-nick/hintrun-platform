"""FR-48: the teacher's page of one submission shows the result on its own.

Same bug as ticket 022, other page: Firefox here blocks meta refresh, so only the htmx
polling can bring the finished result in.
"""

from pathlib import Path

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import (
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    RunningWorker,
    Student,
    fill_code,
    login,
)

pytestmark = pytest.mark.e2e

REFERENCE_SOLUTION = (
    Path(__file__).resolve().parents[2] / "docs/examples/assignment_sum/solution.py"
)
RESULT_TIMEOUT_MS = 20_000


def test_the_teachers_page_shows_the_result_without_a_reload(
    browser: Browser,
    base_url: str,
    worker: RunningWorker,
    student: Student,
    e2e_db: str,
) -> None:
    student_page = browser.new_page()
    login(student_page, base_url, student.username, student.password)
    student_page.goto(f"{base_url}/class/1")
    student_page.get_by_role("link", name="Zbir brojeva").first.click()
    fill_code(student_page, REFERENCE_SOLUTION.read_text())

    with worker.paused():
        student_page.click("button:has-text('Predaj rešenje')")
        student_page.wait_for_url("**/results/**")
        submission_id = student_page.url.split("#")[0].rstrip("/").rsplit("/", 1)[-1]

        teacher_page = browser.new_page()
        login(teacher_page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
        teacher_page.goto(f"{base_url}/teacher/submission/{submission_id}")
        # Waiting first, or this test would pass without any refresh.
        expect(teacher_page.locator(".hr-wait")).to_be_visible()

    # From here the test only watches: no reload, no navigation of its own.
    expect(teacher_page.locator(".hr-wait")).to_have_count(0, timeout=RESULT_TIMEOUT_MS)
    expect(teacher_page.locator(".hr-testcase").first).to_be_visible()
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT status FROM submissions WHERE id = %s", (int(submission_id),)
        ).fetchone()
    assert row == ("done",)
