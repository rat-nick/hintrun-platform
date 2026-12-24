"""FR-62: on the student's result page a backticked fragment of a hint is shown as code."""

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import Student, login

pytestmark = pytest.mark.e2e

HINT = "Pogledaj šta `input()` vraća, pa <b>nije</b> broj."


def seed_shown_hint(e2e_db: str, student: Student) -> int:
    """A checked submission of `student` with a hint shown to them. Returns its id."""
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT a.id, s.id FROM assignments a, students s "
            "WHERE a.class_id = 1 AND s.username = %s ORDER BY a.id LIMIT 1",
            (student.username,),
        ).fetchone()
        assert row is not None
        submission = conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code, status) "
            "VALUES (%s, %s, 'print(1)', 'done') RETURNING id",
            (row[0], row[1]),
        ).fetchone()
        assert submission is not None
        conn.execute(
            "INSERT INTO hints (submission_id, text, target_test, prompt_version, "
            "model, leak_check_passed, attempts) VALUES (%s, %s, 'primer', 'v4', 'm', TRUE, 1)",
            (submission[0], HINT),
        )
    return int(submission[0])


def test_backticked_fragment_in_a_hint_is_shown_as_code(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    submission_id = seed_shown_hint(e2e_db, student)
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/results/{submission_id}")

    text = page.locator(".hr-hint__text")
    expect(text.locator("code")).to_have_text("input()")
    expect(text).to_contain_text("Pogledaj šta input() vraća")
    expect(text).not_to_contain_text("`")
    # The HTML in the hint is text, not a tag.
    expect(text.locator("b")).to_have_count(0)
    expect(text).to_contain_text("<b>nije</b>")
