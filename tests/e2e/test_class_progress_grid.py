"""FR-104 (ticket 135) in the browser: the class page's Napredak grid. 28 students by 3
assignments dated today fit without the page scrolling sideways at 1366 px and become
labelled cards at 360 px; the grid refreshes alone, and not while the page is hidden.
"""

import time

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, login
from hintrun.cli import generate_class_code
from hintrun.config import load_settings, school_today

pytestmark = pytest.mark.e2e

STUDENTS = 28
ASSIGNMENTS = 3
SIZES = {"desktop": (1366, 780), "phone": (360, 740)}
# Attempts per student: a spread of Nije počeo, Radi, Zapeo, Rešeno, Rešeno uz muku.
OUTCOMES = {
    "none": [],
    "working": ["passed", "failed"],
    "stuck": ["failed", "failed", "failed"],
    "easy": ["passed", "passed"],
    "hard": ["failed", "failed", "failed", "passed"],
}


def add_attempt(
    conn: psycopg.Connection, assignment: int, student: int, ok: bool
) -> int:
    submission = conn.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status) "
        "VALUES (%s, %s, 'print(1)', 'done') RETURNING id",
        (assignment, student),
    ).fetchone()
    assert submission is not None
    for index, passed in enumerate([True, ok]):
        conn.execute(
            "INSERT INTO test_results (submission_id, test_name, outcome, output, "
            "duration_ms, hidden) VALUES (%s, %s, %s, 'o', 5, FALSE)",
            (submission[0], f"t{index}", "passed" if passed else "failed"),
        )
    return int(submission[0])


def seed_live_class(e2e_db: str) -> tuple[int, list[int], list[int]]:
    """A class of the seeded teacher: its students, and assignments dated today."""
    today = school_today(load_settings())
    with psycopg.connect(e2e_db) as conn:
        teacher = conn.execute(
            "SELECT id FROM teachers WHERE email = %s", (TEACHER_EMAIL,)
        ).fetchone()
        assert teacher is not None
        class_row = conn.execute(
            "INSERT INTO classes (class_code, name, teacher_id) VALUES (%s, %s, %s) "
            "RETURNING id",
            (generate_class_code(), "Live class", teacher[0]),
        ).fetchone()
        assert class_row is not None
        class_id = int(class_row[0])
        assignments = []
        for i in range(ASSIGNMENTS):
            row = conn.execute(
                "INSERT INTO assignments (class_id, title, description, test_file, "
                "time_limit_ms, memory_limit_mb, open, lesson_date) "
                "VALUES (%s, %s, 'd', '', 1000, 128, TRUE, %s) RETURNING id",
                (class_id, f"Zadatak broj {i + 1}", today),
            ).fetchone()
            assert row is not None
            assignments.append(int(row[0]))
        students = []
        kinds = list(OUTCOMES.values())
        for n in range(STUDENTS):
            row = conn.execute(
                "INSERT INTO students (username, name, password_hash) "
                "VALUES (%s, %s, 'x') RETURNING id",
                (f"live-{class_id}-{n:02d}", f"Ucenik{n:02d} Prezime{n:02d}"),
            ).fetchone()
            assert row is not None
            students.append(int(row[0]))
            conn.execute(
                "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
                (row[0], class_id),
            )
            for k, assignment in enumerate(assignments):
                for outcome in kinds[(n + k) % len(kinds)]:
                    add_attempt(conn, assignment, int(row[0]), outcome == "passed")
        conn.commit()
    return class_id, assignments, students


def page_scrolls_sideways(page: Page) -> bool:
    return bool(
        page.evaluate(
            "() => document.documentElement.scrollWidth > "
            "document.documentElement.clientWidth"
        )
    )


@pytest.mark.parametrize("size", SIZES)
def test_the_grid_fits_the_page_and_is_cards_on_a_phone(
    browser: Browser, base_url: str, e2e_db: str, size: str
) -> None:
    class_id, _, _ = seed_live_class(e2e_db)
    width, height = SIZES[size]
    page = browser.new_page(viewport={"width": width, "height": height})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{class_id}")

    expect(page.get_by_role("heading", name="Danas,", exact=False)).to_be_visible()
    expect(page.get_by_text("Ko zapinje prvi")).to_be_visible()
    assert page.locator(".hr-nap__table tbody tr").count() == STUDENTS
    assert not page_scrolls_sideways(page)
    first_cell = page.locator(".hr-nap__cell").first
    if size == "phone":
        # Each cell is labelled with its assignment (the header row is hidden).
        assert "Zadatak broj" in (first_cell.get_attribute("data-label") or "")
        assert (
            first_cell.evaluate("e => getComputedStyle(e, '::before').display")
            == "block"
        )
        assert first_cell.evaluate("e => getComputedStyle(e).display") == "block"
    page.close()


def test_a_cell_with_attempts_is_clickable_over_its_whole_area(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    class_id, _, _ = seed_live_class(e2e_db)
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{class_id}")
    cell = page.locator(".hr-nap__cell--link").first
    box = cell.bounding_box()
    assert box is not None
    assert box["height"] >= 44
    # The bottom-right corner is far from the text.
    cell.click(position={"x": box["width"] - 2, "y": box["height"] - 2})
    page.wait_for_url("**/teacher/submission/**")
    page.close()


def count_napredak_requests(page: Page) -> list[str]:
    seen: list[str] = []
    page.on(
        "request", lambda r: seen.append(r.url) if r.url.endswith("/napredak") else None
    )
    return seen


def test_the_grid_refreshes_alone_and_pauses_while_the_page_is_hidden(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    class_id, assignments, students = seed_live_class(e2e_db)
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{class_id}?osvezavanje=10")
    page.evaluate("() => { window.__same_page = true; }")
    first_student = students[0]
    row = page.locator(".hr-nap__table tbody tr").filter(has_text="Ucenik00")
    before = row.inner_text()

    # Hidden: no request goes out for longer than one interval.
    page.evaluate(
        "() => Object.defineProperty(document, 'visibilityState', "
        "{configurable: true, get: () => 'hidden'})"
    )
    seen = count_napredak_requests(page)
    time.sleep(12)
    assert seen == []

    # Visible again, with a new attempt in the database: the grid changes, the page
    # is the same one (not reloaded).
    with psycopg.connect(e2e_db) as conn:
        for assignment in assignments:
            for _ in range(3):
                add_attempt(conn, assignment, first_student, False)
        conn.commit()
    page.evaluate("() => { delete document.visibilityState; }")
    deadline = time.monotonic() + 15
    while row.inner_text() == before and time.monotonic() < deadline:
        time.sleep(0.5)
    assert row.inner_text() != before
    assert page.evaluate("() => window.__same_page === true")
    assert len(seen) >= 1
    page.close()


@pytest.mark.parametrize("size", SIZES)
def test_the_course_tabs_are_pages_and_fit_the_screen(
    browser: Browser, base_url: str, e2e_db: str, size: str
) -> None:
    """FR-105: clicking a tab changes the URL and the content; the tab row never makes
    the page scroll sideways."""
    class_id, _, _ = seed_live_class(e2e_db)
    width, height = SIZES[size]
    page = browser.new_page(viewport={"width": width, "height": height})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{class_id}")
    tabs = page.get_by_role("navigation", name="Delovi kursa")

    for label, path, heading in (
        ("Zadaci", "/zadaci", "Zadaci"),
        ("Učenici", "/ucenici", "Učenici ·"),
        ("Podešavanja", "/podesavanja", "Kraj školske godine"),
        ("Napredak", "", "Danas,"),
    ):
        tabs.get_by_role("link", name=label).click()
        expect(page).to_have_url(f"{base_url}/teacher/class/{class_id}{path}")
        expect(
            page.get_by_role("heading", name=heading, exact=False).first
        ).to_be_visible()
        expect(tabs.get_by_role("link", name=label)).to_have_attribute(
            "aria-current", "page"
        )
        assert not page_scrolls_sideways(page)
    page.close()
