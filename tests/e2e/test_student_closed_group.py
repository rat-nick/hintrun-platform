"""FR-108 (ticket 183): a closed, unsolved assignment is not among the open work. It sits
in a collapsed "Zatvoreni" group and still opens. One never opened is not shown at all
(ticket 184)."""

import re

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, Student, login
from hintrun.cli import generate_class_code
from hintrun.db_classes import enroll_student

pytestmark = pytest.mark.e2e


def _class_with_open_and_closed(e2e_db: str, student: Student) -> int:
    with psycopg.connect(e2e_db) as conn:
        teacher = conn.execute(
            "SELECT id FROM teachers WHERE email = %s", (TEACHER_EMAIL,)
        ).fetchone()
        student_row = conn.execute(
            "SELECT id FROM students WHERE username = %s", (student.username,)
        ).fetchone()
        assert teacher is not None and student_row is not None
        class_row = conn.execute(
            "INSERT INTO classes (class_code, name, teacher_id) VALUES (%s, %s, %s) "
            "RETURNING id",
            (generate_class_code(), "Zatvoreni test", teacher[0]),
        ).fetchone()
        assert class_row is not None
        # FR-108 (ticket 184): "Stari zadatak" was opened once and closed later; the
        # third was never opened, so students do not see it at all.
        for title, is_open, opened in (
            ("Otvoreni zadatak", True, True),
            ("Stari zadatak", False, True),
            ("Neotvoren zadatak", False, False),
        ):
            conn.execute(
                "INSERT INTO assignments (class_id, title, description, test_file, "
                "time_limit_ms, memory_limit_mb, open, first_opened_at) "
                "VALUES (%s, %s, 'd', '', 1000, 128, %s, "
                "CASE WHEN %s THEN NOW() END)",
                (class_row[0], title, is_open, opened),
            )
        enroll_student(conn, int(student_row[0]), int(class_row[0]))
        conn.commit()
    return int(class_row[0])


def test_closed_unsolved_assignment_sits_in_a_collapsed_group(
    browser: Browser, base_url: str, e2e_db: str, student: Student
) -> None:
    class_id = _class_with_open_and_closed(e2e_db, student)
    context = browser.new_context(viewport={"width": 360, "height": 740})
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/{class_id}")

    open_work = page.locator("#ranije-h, #danas-h")
    expect(page.get_by_role("link", name="Otvoreni zadatak")).to_be_visible()
    assert open_work.count() == 1
    group = page.locator("details#zatvoreni-h")
    expect(group.locator("summary")).to_contain_text("Zatvoreni (1)")
    assert group.get_attribute("open") is None
    expect(page.get_by_role("link", name="Stari zadatak")).to_be_hidden()
    expect(page.get_by_text("Neotvoren zadatak")).to_have_count(0)

    assert not page.evaluate(
        "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
    )
    group.locator("summary").click()
    expect(group).to_contain_text("ne možeš više da predaješ")
    expect(group).to_contain_text("Zatvoren")
    page.get_by_role("link", name="Stari zadatak").click()
    expect(page).to_have_url(re.compile("/assignment/"))
    context.close()
