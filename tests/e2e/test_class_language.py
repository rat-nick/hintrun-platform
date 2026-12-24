"""FR-85 (ticket 073) in the browser: the teacher sets a class to English on the class
page, and the class's student then gets that class's pages in English.

The test makes its own class and student, so no other browser test sees the change.
"""

import itertools
import uuid
from dataclasses import dataclass

import psycopg
import pytest
from playwright.sync_api import Browser, expect
from web_helpers import seed_student

from e2e.conftest import (
    SEEDED_CLASS_ID,
    STUDENT_PASSWORD,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    login,
)
from hintrun.db_classes import enroll_student

pytestmark = pytest.mark.e2e

_usernames = (f"2526-4e-{n:02d}" for n in itertools.count(1))


@dataclass(frozen=True)
class EnglishClass:
    class_id: int
    assignment_id: int
    username: str


@pytest.fixture
def english_class(e2e_db: str) -> EnglishClass:
    """A Serbian class of the seeded teacher with one open assignment and one student."""
    code = uuid.uuid4().hex[:10].upper()
    username = next(_usernames)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "INSERT INTO classes (teacher_id, name, class_code) "
            "SELECT teacher_id, 'Engleski ' || %s, %s FROM classes WHERE id = %s "
            "RETURNING id",
            (code, code, SEEDED_CLASS_ID),
        ).fetchone()
        assert row is not None
        class_id = int(row[0])
        row = conn.execute(
            "INSERT INTO assignments (class_id, title, description, test_file, "
            "time_limit_ms, memory_limit_mb, open) "
            "SELECT %s, 'Zadatak na engleskom', description, test_file, "
            "time_limit_ms, memory_limit_mb, TRUE "
            "FROM assignments WHERE class_id = %s ORDER BY id LIMIT 1 RETURNING id",
            (class_id, SEEDED_CLASS_ID),
        ).fetchone()
        assert row is not None
        enroll_student(conn, seed_student(conn, username, STUDENT_PASSWORD), class_id)
    return EnglishClass(class_id, int(row[0]), username)


def test_the_teacher_sets_english_and_the_student_gets_english_pages(
    browser: Browser, base_url: str, english_class: EnglishClass
) -> None:
    teacher = browser.new_page()
    login(teacher, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    teacher.goto(f"{base_url}/teacher/class/{english_class.class_id}/podesavanja")
    section = teacher.locator("section", has=teacher.locator("#jezik-h"))
    expect(section.get_by_label("Srpski")).to_be_checked()

    section.get_by_label("English").check()
    section.get_by_role("button", name="Sačuvaj jezik").click()

    expect(teacher.get_by_role("status")).to_contain_text("Jezik kursa je sačuvan")
    expect(section.get_by_label("English")).to_be_checked()
    teacher.close()

    student = browser.new_page()
    login(student, base_url, english_class.username, STUDENT_PASSWORD)
    student.goto(f"{base_url}/assignment/{english_class.assignment_id}")
    expect(student.locator("html")).to_have_attribute("lang", "en")
    expect(student.get_by_role("button", name="Log out")).to_be_visible()
    student.close()
