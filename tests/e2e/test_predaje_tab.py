"""FR-106 (ticket 138) in the browser: the Predaje tab. The five tabs and the rows fit
at 360 px without the page scrolling sideways, every tab stays in view, and the
filters work with the form alone.
"""

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, login
from e2e.test_class_progress_grid import add_attempt, page_scrolls_sideways
from hintrun.cli import generate_class_code

pytestmark = pytest.mark.e2e

SIZES = {"desktop": (1600, 780), "phone": (360, 740)}


def seed_course(e2e_db: str) -> int:
    with psycopg.connect(e2e_db) as conn:
        teacher = conn.execute(
            "SELECT id FROM teachers WHERE email = %s", (TEACHER_EMAIL,)
        ).fetchone()
        assert teacher is not None
        class_row = conn.execute(
            "INSERT INTO classes (class_code, name, teacher_id) VALUES (%s, %s, %s) "
            "RETURNING id",
            (generate_class_code(), "Tab za pregled", teacher[0]),
        ).fetchone()
        assert class_row is not None
        class_id = int(class_row[0])
        assignments = []
        for title in ("Brojanje samoglasnika", "Zbir brojeva", "Najveći od tri broja"):
            row = conn.execute(
                "INSERT INTO assignments (class_id, title, description, test_file, "
                "time_limit_ms, memory_limit_mb, open) "
                "VALUES (%s, %s, 'd', '', 1000, 128, TRUE) RETURNING id",
                (class_id, title),
            ).fetchone()
            assert row is not None
            assignments.append(int(row[0]))
        for n, name in enumerate(("Ana Marković", "Uroš Čolić", "Katarina Bogdanović")):
            student = conn.execute(
                "INSERT INTO students (username, name, password_hash) "
                "VALUES (%s, %s, 'x') RETURNING id",
                (f"pred-{class_id}-{n}", name),
            ).fetchone()
            assert student is not None
            conn.execute(
                "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
                (student[0], class_id),
            )
            for assignment in assignments:
                for ok in (False, False, False, n == 2):
                    add_attempt(conn, assignment, int(student[0]), ok)
        conn.execute(
            "UPDATE submissions SET created_at = created_at - interval '1 day' "
            "WHERE id %% 4 = 0 AND assignment_id = ANY(%s)",
            (assignments,),
        )
        conn.commit()
    return class_id


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_tab_and_its_rows_fit_and_the_filters_work(
    browser: Browser, base_url: str, e2e_db: str, size: str, scheme: str
) -> None:
    class_id = seed_course(e2e_db)
    width, height = SIZES[size]
    page = browser.new_page(
        viewport={"width": width, "height": height},
        color_scheme=scheme,  # type: ignore[arg-type]
    )
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{class_id}/predaje")

    expect(page.get_by_role("heading", name="Poslednje predaje")).to_be_visible()
    assert page.locator(".hr-table tbody tr:not(.hr-predaje__day)").count() == 36
    assert not page_scrolls_sideways(page)
    # Every tab is inside the viewport, the current one too.
    for tab in page.locator(".hr-coursetabs a").all():
        box = tab.bounding_box()
        assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= width

    page.get_by_role("radio", name="Greške").check()
    page.get_by_role("button", name="Primeni").click()
    expect(page.get_by_text("Nijedna predaja ne odgovara filterima.")).to_be_visible()
    page.close()
