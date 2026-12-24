"""FR-93 in the browser: the teacher turns word completion on for a new assignment, sees
it ticked when editing, and can turn it off again (ticket 106); the student editor follows
the stored setting (wired after 106 and 107)."""

import time

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.assignment_form import start_assignment
from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    Student,
    login,
)
from hintrun.db_assignments import insert_assignment

pytestmark = pytest.mark.e2e

LABEL = "Dopuna koda u editoru"


def test_completion_starts_on_and_the_teacher_turns_it_off_on_the_form(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    title = f"Dopuna {time.monotonic_ns()}"  # its own row, shared with no other test

    assignment_id = start_assignment(page, base_url, SEEDED_CLASS_ID, title)
    settings_url = f"{base_url}/teacher/assignment/{assignment_id}/edit/podesavanja"

    page.goto(settings_url)
    expect(page.get_by_label(LABEL)).to_be_checked()  # on for a new assignment
    page.get_by_label(LABEL).uncheck()
    page.get_by_role("button", name="Ostavi zatvoren").click()
    page.wait_for_url(lambda url: "/edit/" not in url)  # the save went through
    expect(page.get_by_role("heading", name=title)).to_be_visible()

    page.goto(settings_url)
    expect(page.get_by_label(LABEL)).not_to_be_checked()
    page.close()


def _open_assignment(e2e_db: str, title: str, *, completion: bool) -> int:
    with psycopg.connect(e2e_db) as conn:
        record = insert_assignment(
            conn,
            SEEDED_CLASS_ID,
            title,
            "Ispiši 1.",
            None,
            "cases:\n  - name: prvi\n    input: ''\n    expected_output: '1'\n",
            2000,
            64,
            editor_completion=completion,
        )
        conn.execute("UPDATE assignments SET open = true WHERE id = %s", (record.id,))
    return record.id


@pytest.mark.parametrize("completion", [True, False])
def test_the_student_editor_follows_the_assignments_setting(
    browser: Browser, base_url: str, e2e_db: str, student: Student, completion: bool
) -> None:
    """The merge-time wiring (106 + 107): the real page carries the stored setting."""
    title = f"Dopuna {completion} {time.monotonic_ns()}"
    assignment_id = _open_assignment(e2e_db, title, completion=completion)
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/assignment/{assignment_id}")
    page.wait_for_selector(".hr-editor--cm")
    page.locator(".hr-editor__cm .cm-content").click()
    page.keyboard.type("pri")
    page.keyboard.press("Control+Space")
    tooltip = page.locator(".cm-tooltip-autocomplete")
    if completion:
        expect(tooltip).to_contain_text("print")
    else:
        page.wait_for_timeout(300)
        expect(tooltip).to_have_count(0)
    page.close()
