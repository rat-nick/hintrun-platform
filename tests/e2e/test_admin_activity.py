"""FR-68: the admin dashboard lists the days with activity."""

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

# The e2e config is config.toml, so days are in its budget timezone.
SCHOOL_TZ = "Europe/Belgrade"


@pytest.fixture
def submission_five_days_ago(e2e_db: str, student: Student) -> Iterator[str]:
    """The seeded teacher is an admin and a student submitted five days ago, with no
    hint. Yields that date as the page writes it. Both are undone afterwards. Not today:
    other e2e tests submit today, in the same database."""
    with psycopg.connect(e2e_db, autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code, status, "
            "created_at, started_at, finished_at) "
            "SELECT (SELECT id FROM assignments WHERE class_id = %s LIMIT 1), s.id, "
            "'x', 'done', t.at, t.at, t.at FROM (SELECT NOW() - INTERVAL '5 days' AS at) "
            "AS t, students AS s WHERE s.username = %s "
            "RETURNING id, to_char((created_at AT TIME ZONE %s)::date, 'DD. MM. YYYY.')",
            (SEEDED_CLASS_ID, student.username, SCHOOL_TZ),
        ).fetchone()
        assert row is not None
        submission_id, day = row
        try:
            conn.execute(
                "UPDATE teachers SET is_admin = TRUE WHERE email = %s",
                (TEACHER_EMAIL,),
            )
            yield str(day)
        finally:
            conn.execute("DELETE FROM submissions WHERE id = %s", (submission_id,))
            conn.execute(
                "UPDATE teachers SET is_admin = FALSE WHERE email = %s",
                (TEACHER_EMAIL,),
            )


def test_admin_sees_a_day_with_submissions_and_no_hints(
    browser: Browser, base_url: str, submission_five_days_ago: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/admin/statistika")

    expect(page.get_by_role("heading", name="Po danima")).to_be_visible()
    row = page.get_by_role("row").filter(has_text=submission_five_days_ago)
    expect(row).to_have_count(1)
    expect(row.locator('td[data-label="Predaja"]')).to_have_text("1")
    expect(row.locator('td[data-label="Saveta"]')).to_have_text("0")


@pytest.mark.parametrize("width", [720, 1280])
def test_no_column_of_the_tables_is_cut_off(
    browser: Browser, base_url: str, submission_five_days_ago: str, width: int
) -> None:
    page = browser.new_page(viewport={"width": width, "height": 900})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/admin/statistika")

    for name in ("Aktivnost po danima", "Predaje po jezicima"):
        table = page.get_by_role("table", name=name)
        expect(table).to_be_visible()
        # Whatever does not fit can be scrolled to: the last column becomes visible.
        hidden_px = table.evaluate(
            "t => { const w = t.parentElement; w.scrollLeft = w.scrollWidth;"
            " const last = t.querySelector('tbody tr').lastElementChild;"
            " return last.getBoundingClientRect().right"
            " - w.getBoundingClientRect().right; }"
        )
        scrolls = table.evaluate(
            "t => getComputedStyle(t.parentElement).overflowX === 'auto'"
        )
        assert hidden_px <= 1, f"{name}: {hidden_px}px cut off at {width}px"
        assert scrolls, f"{name}: a wider table could not be scrolled"
        if width == 1280:  # a desktop needs no scrolling at all
            assert table.evaluate(
                "t => t.parentElement.scrollWidth - t.parentElement.clientWidth <= 1"
            )
