"""FR-52 and FR-53 in the browser: the teacher sets a class's languages, the student
picks one per submission, and the editor and the file field follow the pick.

The app runs with Python, NASM and a made-up "fakelang" (conftest.FAKE_PROFILE). Each test
makes its own class, so the seeded one stays Python only for the other tests.
"""

import itertools
import uuid
from dataclasses import dataclass

import psycopg
import pytest
from playwright.sync_api import Browser, FilePayload, Page, expect
from web_helpers import seed_student

from e2e.conftest import (
    SEEDED_CLASS_ID,
    STUDENT_PASSWORD,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    design_colour,
    fill_code,
    login,
    token_colour,
)
from hintrun.db_classes import enroll_student

pytestmark = pytest.mark.e2e

TITLE = "Zadatak sa jezicima"
PYTHON_CODE = "def zbir(a, b):\n    return a + b\nprint(zbir(1, 2))\n"
_usernames = (f"2526-2j-{n:02d}" for n in itertools.count(1))


@dataclass(frozen=True)
class LanguageClass:
    class_id: int
    assignment_id: int
    username: str


@pytest.fixture
def language_class(e2e_db: str) -> LanguageClass:
    """A class of the seeded teacher with one open assignment and one student."""
    code = uuid.uuid4().hex[:10].upper()
    username = next(_usernames)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "INSERT INTO classes (teacher_id, name, class_code) "
            "SELECT teacher_id, 'Jezici ' || %s, %s FROM classes WHERE id = %s "
            "RETURNING id",
            (code, code, SEEDED_CLASS_ID),
        ).fetchone()
        assert row is not None
        class_id = int(row[0])
        row = conn.execute(
            "INSERT INTO assignments (class_id, title, description, test_file, "
            "time_limit_ms, memory_limit_mb, open) "
            "SELECT %s, %s, description, test_file, time_limit_ms, memory_limit_mb, "
            "TRUE FROM assignments WHERE class_id = %s ORDER BY id LIMIT 1 RETURNING id",
            (class_id, TITLE, SEEDED_CLASS_ID),
        ).fetchone()
        assert row is not None
        student_id = seed_student(conn, username, STUDENT_PASSWORD)
        enroll_student(conn, student_id, class_id)
    return LanguageClass(class_id, int(row[0]), username)


def test_the_teacher_sets_the_class_languages(
    browser: Browser, base_url: str, language_class: LanguageClass
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{language_class.class_id}/podesavanja")
    section = page.locator("section", has=page.locator("#jezici-h"))
    expect(section).to_contain_text("Sada: Python, NASM, C, C++, Flask, fakelang.")

    section.get_by_label("fakelang").check()
    section.get_by_role("button", name="Sačuvaj jezike").click()

    expect(page.get_by_role("status")).to_contain_text("Jezici su sačuvani")
    expect(page.get_by_role("status")).to_contain_text(
        # A web assignment still offers Flask: no listed language is of its kind (FR-75).
        "Učenici sada predaju na: Flask, fakelang."
    )
    expect(section.get_by_label("fakelang")).to_be_checked()
    expect(section.get_by_label("Python")).not_to_be_checked()

    # No box checked: every language again.
    section.get_by_label("fakelang").uncheck()
    section.get_by_role("button", name="Sačuvaj jezike").click()
    expect(page.get_by_role("status")).to_contain_text(
        "Python, NASM, C, C++, Flask, fakelang."
    )


def text_file(name: str) -> FilePayload:
    return {"name": name, "mimeType": "text/plain", "buffer": b"x = 1\n"}


def open_assignment(page: Page, base_url: str, language_class: LanguageClass) -> None:
    page.goto(f"{base_url}/assignment/{language_class.assignment_id}")


def test_the_student_picks_a_language_and_the_editor_follows(
    browser: Browser, base_url: str, language_class: LanguageClass
) -> None:
    page = browser.new_page()
    login(page, base_url, language_class.username, STUDENT_PASSWORD)
    open_assignment(page, base_url, language_class)

    picker = page.get_by_label("Jezik", exact=True)
    expect(picker).to_have_value("python")
    fill_code(page, PYTHON_CODE)
    keyword = design_colour(page, "--code-keyword")
    assert token_colour(page, "def") == keyword
    expect(page.locator("#file")).to_have_attribute("accept", ".py,.txt")

    picker.select_option("fakelang")

    # Plain text: no colours for a language the editor does not know.
    assert token_colour(page, "def") == ""
    expect(page.locator(".hr-editor__cm .cm-content")).to_contain_text("return a + b")
    expect(page.locator("#file")).to_have_attribute("accept", ".txt")
    expect(page.locator("#file-endings")).to_have_text(".txt")

    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")

    # Back on the assignment, the picker starts at the language just used, and the
    # attempt history (S-7) names it.
    open_assignment(page, base_url, language_class)
    expect(picker).to_have_value("fakelang")
    assert token_colour(page, "def") == ""
    page.get_by_role("link", name="Svi pokušaji").click()
    expect(page.locator('td[data-label="Jezik"]').first).to_have_text("fakelang")


def test_the_upload_takes_the_endings_of_the_chosen_language(
    browser: Browser, base_url: str, language_class: LanguageClass
) -> None:
    page = browser.new_page()
    login(page, base_url, language_class.username, STUDENT_PASSWORD)
    open_assignment(page, base_url, language_class)
    page.get_by_label("Jezik", exact=True).select_option("fakelang")
    page.locator("summary", has_text="Predaj fajl").click()

    # The browser would offer only .txt files; a .py file sent anyway is refused.
    page.set_input_files(
        "#file",
        files=[text_file("resenje.py")],
    )
    page.click("button:has-text('Predaj rešenje')")

    expect(page.get_by_role("alert")).to_contain_text("Fajl mora da bude .txt.")
    expect(page.get_by_label("Jezik", exact=True)).to_have_value("fakelang")

    page.set_input_files(
        "#file",
        files=[text_file("resenje.txt")],
    )
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")


def test_a_one_language_class_shows_no_picker(
    browser: Browser, base_url: str, language_class: LanguageClass, e2e_db: str
) -> None:
    with psycopg.connect(e2e_db) as conn:
        conn.execute(
            "UPDATE classes SET languages = '{python}' WHERE id = %s",
            (language_class.class_id,),
        )
    page = browser.new_page()
    login(page, base_url, language_class.username, STUDENT_PASSWORD)
    open_assignment(page, base_url, language_class)

    expect(page.locator("select[name=language]")).to_have_count(0)
    fill_code(page, PYTHON_CODE)
    assert token_colour(page, "def") == design_colour(page, "--code-keyword")
    expect(page.locator("#file")).to_have_attribute("accept", ".py,.txt")


def expect_synced_to(page: Page, highlight: str, accept: str, endings: str) -> None:
    expect(page.locator(".hr-editor")).to_have_attribute("data-lang", highlight)
    expect(page.locator("#file")).to_have_attribute("accept", accept)
    expect(page.locator("#file-endings")).to_have_text(endings)


def test_a_restored_choice_resyncs_the_editor_and_the_file_field(
    browser: Browser, base_url: str, language_class: LanguageClass
) -> None:
    page = browser.new_page()
    login(page, base_url, language_class.username, STUDENT_PASSWORD)
    open_assignment(page, base_url, language_class)
    picker = page.get_by_label("Jezik", exact=True)
    picker.select_option("fakelang")

    # Away and Back: the browser may restore the choice (form state or the
    # back-forward cache). Whatever it restores, the page must agree with it.
    page.get_by_role("navigation", name="Putanja").get_by_role("link").nth(1).click()
    page.wait_for_url(f"**/class/{language_class.class_id}")
    page.go_back()
    if picker.input_value() == "fakelang":
        expect_synced_to(page, "", ".txt", ".txt")
    else:
        expect_synced_to(page, "python", ".py,.txt", ".py ili .txt")

    # A restore without a change event, as Firefox does on reload: pageshow resyncs.
    page.evaluate(
        """() => {
            document.getElementById("language").value = "fakelang";
            window.dispatchEvent(new PageTransitionEvent("pageshow"));
        }"""
    )
    expect_synced_to(page, "", ".txt", ".txt")
    assert token_colour(page, "def") == ""
