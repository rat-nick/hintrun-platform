"""FR-107 (ticket 142) in the browser: the assignment's Uživo tab refreshes its strip and
student list alone, and the page fits both screen sizes."""

import re
import time

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, login
from e2e.test_class_progress_grid import add_attempt, seed_live_class
from hintrun.test_case_form import CaseRow, to_test_file

pytestmark = pytest.mark.e2e

TEST_FILE = to_test_file(
    [CaseRow("t0", False, "1", "1"), CaseRow("t1", True, "2", "2")]
)
SIZES = {"desktop": (1600, 780), "phone": (360, 740)}


def seed_with_tests(e2e_db: str) -> tuple[int, list[int], list[int]]:
    """The Napredak seed has no test file; the teacher's assignment page reads one."""
    seeded = seed_live_class(e2e_db)
    with psycopg.connect(e2e_db) as conn:
        conn.execute(
            "UPDATE assignments SET test_file = %s WHERE class_id = %s",
            (TEST_FILE, seeded[0]),
        )
        conn.commit()
    return seeded


def test_a_new_submission_appears_after_the_refresh_without_reloading(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    _, assignments, _students = seed_with_tests(e2e_db)
    assignment = assignments[0]
    # A student of the seeded class with no attempt at this assignment, if any.
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT e.student_id FROM enrollments e WHERE e.class_id = "
            "(SELECT class_id FROM assignments WHERE id = %s) AND NOT EXISTS "
            "(SELECT 1 FROM submissions s WHERE s.assignment_id = %s "
            "AND s.student_id = e.student_id) LIMIT 1",
            (assignment, assignment),
        ).fetchone()
    assert row is not None
    student = int(row[0])
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/assignment/{assignment}?osvezavanje=10")
    page.evaluate("() => { window.__same_page = true; }")
    submitted = page.locator("#assignment-live .hr-metric").first.locator(
        ".hr-metric__value"
    )
    before = submitted.inner_text()

    with psycopg.connect(e2e_db) as conn:
        add_attempt(conn, assignment, student, True)
        conn.commit()

    deadline = time.monotonic() + 20
    while submitted.inner_text() == before and time.monotonic() < deadline:
        time.sleep(0.5)
    assert submitted.inner_text() != before
    assert page.evaluate("() => window.__same_page === true")
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_the_tab_fits_the_screen_with_the_list_beside_the_bars(
    browser: Browser, base_url: str, e2e_db: str, size: str
) -> None:
    _, assignments, _ = seed_with_tests(e2e_db)
    width, height = SIZES[size]
    page = browser.new_page(viewport={"width": width, "height": height})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/assignment/{assignments[0]}")
    expect(page.get_by_role("heading", name="Učenici")).to_be_visible()
    assert not page.evaluate(
        "() => document.documentElement.scrollWidth > "
        "document.documentElement.clientWidth"
    )
    rows = page.locator(".hr-live__row")
    assert rows.count() == 28
    first_link = page.locator(".hr-live__link").first.bounding_box()
    assert first_link is not None and first_link["height"] >= 44
    if size == "desktop":
        students = page.locator(".hr-live__students").bounding_box()
        bars = page.locator("#zap-h").bounding_box()
        assert students is not None and bars is not None
        assert students["x"] > bars["x"]
    page.close()


def test_an_opened_test_row_stays_open_after_the_refresh(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    _, assignments, _ = seed_with_tests(e2e_db)
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/assignment/{assignments[0]}?osvezavanje=10")
    page.evaluate("() => { window.__same_page = true; }")
    marker = page.locator(".hr-live__fragment")
    page.locator(".hr-live__stuck details").first.locator("summary").click()
    page.evaluate(
        "() => { document.querySelector('#assignment-live').dataset.old = '1'; }"
    )
    page.wait_for_function(
        "() => !document.querySelector('#assignment-live').dataset.old", timeout=20000
    )
    assert marker.count() == 1
    expect(page.locator(".hr-live__stuck details").first).to_have_attribute("open", "")
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_where_the_class_gets_stuck_expands_and_switches_without_overflow(
    browser: Browser, base_url: str, e2e_db: str, size: str
) -> None:
    _, assignments, _ = seed_with_tests(e2e_db)
    width, height = SIZES[size]
    page = browser.new_page(viewport={"width": width, "height": height})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/assignment/{assignments[0]}")
    panel = page.locator(".hr-live__stuck")
    expect(panel.get_by_role("heading", name="Gde razred zapinje")).to_be_visible()
    first = panel.locator("details").first
    first.locator("summary").click()
    expect(first.get_by_text("Najčešći pogrešni izlazi")).to_be_visible()
    expect(first.get_by_text("Očekivani izlaz")).to_be_visible()
    assert not page.evaluate(
        "() => document.documentElement.scrollWidth > "
        "document.documentElement.clientWidth"
    )

    panel.get_by_role("link", name="Danas ukupno").click()
    page.wait_for_url(re.compile("zapinje=danas"))
    expect(panel.get_by_role("link", name="Danas ukupno")).to_have_attribute(
        "aria-current", "true"
    )
    page.close()
