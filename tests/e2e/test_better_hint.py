"""FR-64: a teacher writes a better version of a hint from the hint list and sees it
there, under the model's, with their name; the list's filters survive the round trip.

The hint is put in the database directly: this test is about the teacher's form, not
the worker, so it needs neither the sandbox nor the fake model.
"""

import uuid

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, Student, login

pytestmark = pytest.mark.e2e


def seed_rejected_hint(e2e_db: str, student: Student, text: str) -> int:
    """A checked submission of `student` with a hint the leak check rejected. Returns
    the assignment id."""
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT a.id, s.id FROM assignments a, students s "
            "WHERE a.class_id = 1 AND s.username = %s ORDER BY a.id LIMIT 1",
            (student.username,),
        ).fetchone()
        assert row is not None
        assignment_id, student_id = row
        submission = conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code, status) "
            "VALUES (%s, %s, 'print(1)', 'done') RETURNING id",
            (assignment_id, student_id),
        ).fetchone()
        assert submission is not None
        conn.execute(
            "INSERT INTO hints (submission_id, text, target_test, prompt_version, "
            "model, leak_check_passed, leak_check_reason, attempts) "
            "VALUES (%s, %s, 'primer', 'v4', 'm', FALSE, 'code_block', 1)",
            (submission[0], text),
        )
    return int(assignment_id)


def test_teacher_writes_a_better_hint_from_the_hint_list(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    model_text = f"MODEL-{uuid.uuid4().hex[:8]}"
    better_text = "Proverite šta program ispisuje kada je ulaz prazan."
    assignment_id = seed_rejected_hint(e2e_db, student, model_text)

    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/hints?state=rejected")
    row = page.locator("tr", has_text=model_text)
    row.get_by_role("link", name="Bolji savet").click()

    expect(page.get_by_role("heading", name="Bolji savet", exact=True)).to_be_visible()
    expect(page.get_by_text(model_text)).to_be_visible()
    page.get_by_label("Vaš savet").fill(better_text)
    page.get_by_role("button", name="Sačuvaj").click()

    page.wait_for_url(f"**/teacher/assignment/{assignment_id}/hints?state=rejected*")
    row = page.locator("tr", has_text=model_text)
    expect(row.get_by_text(better_text)).to_be_visible()
    expect(row.get_by_text("Bolji savet: ")).to_be_visible()

    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/hints?better=no")
    expect(page.locator("tr", has_text=model_text)).to_have_count(0)
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/hints?better=yes")
    expect(page.locator("tr", has_text=model_text)).to_have_count(1)
