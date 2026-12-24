"""FR-66: the admin dashboard marks hint requests nobody answered today."""

from collections.abc import Iterator

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    Student,
    login,
)

pytestmark = pytest.mark.e2e


@pytest.fixture
def unanswered_request(e2e_db: str, student: Student) -> Iterator[None]:
    """The seeded teacher is an admin, and a student asked for a hint two minutes ago
    that no worker answered. Both are undone afterwards (the database is shared)."""
    with psycopg.connect(e2e_db, autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code, status, "
            "finished_at, hint_requested_at) "
            "SELECT (SELECT id FROM assignments WHERE class_id = %s LIMIT 1), s.id, "
            "'x', 'done', NOW(), NOW() - INTERVAL '2 minutes' "
            "FROM students AS s WHERE s.username = %s RETURNING id",
            (SEEDED_CLASS_ID, student.username),
        ).fetchone()
        assert row is not None
        submission_id = row[0]
        try:
            conn.execute(
                "UPDATE teachers SET is_admin = TRUE WHERE email = %s",
                (TEACHER_EMAIL,),
            )
            conn.execute(
                "INSERT INTO test_results (submission_id, test_name, outcome, output, "
                "duration_ms, hidden) VALUES (%s, 'case', 'failed', 'out', 5, FALSE)",
                (submission_id,),
            )
            yield
        finally:
            conn.execute(
                "DELETE FROM test_results WHERE submission_id = %s", (submission_id,)
            )
            conn.execute("DELETE FROM submissions WHERE id = %s", (submission_id,))
            conn.execute(
                "UPDATE teachers SET is_admin = FALSE WHERE email = %s",
                (TEACHER_EMAIL,),
            )


@pytest.mark.usefixtures("unanswered_request")
def test_admin_sees_unanswered_requests_marked_as_an_alarm(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/admin/statistika")

    expect(page.get_by_role("heading", name="Zahtevi za savet")).to_be_visible()
    alarm = page.locator("#bez-odgovora-danas")
    expect(alarm).to_have_class("hr-metric hr-metric--alarm")
    expect(alarm).to_contain_text("Bez odgovora danas")
    expect(alarm.locator("dd").first).not_to_have_text("0")
