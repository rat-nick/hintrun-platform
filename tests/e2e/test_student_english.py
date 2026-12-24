"""FR-85 (ticket 074) in the browser: a student reads dashboard, assignment and result in
English, and the editor's own texts follow the page language.

Runs its own app process whose language function always answers English (english_app.py),
because until ticket 073 the class decides nothing for a student.
"""

import re
import sys
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import (
    RunningWorker,
    Student,
    fill_code,
    free_port,
    login,
    service_env,
    start_process,
    stop_process,
    wait_until_up,
)
from hintrun.cli import generate_class_code
from hintrun.db_classes import enroll_student

pytestmark = pytest.mark.e2e

ASSIGNMENT_TITLE = "Zbir brojeva"
RESULT_TIMEOUT_MS = 20_000
# Crashes on every case: a traceback, and no test passes.
CRASHING_CODE = "n = int('abc')\nprint(n)\n"
SERBIAN_LETTERS = re.compile("[čćžšđČĆŽŠĐ]")
# Words of the student pages; teacher-written titles and descriptions are not in this list.
SERBIAN_WORDS = re.compile(
    r"\b(pokušaj\w*|Predaj\w*|rešenj\w*|Rezultat|Savet|testov\w*|Zatvoren|Otvoren)\b"
)


@pytest.fixture(scope="module")
def english_url(
    e2e_db: str, sandbox_owner_label: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[str]:
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    log_path = tmp_path_factory.mktemp("english-app") / "app.log"
    env = service_env(e2e_db, sandbox_owner_label)
    env["PYTHONPATH"] = str(Path(__file__).parent)
    with log_path.open("wb") as log:
        process = start_process(
            [
                sys.executable,
                "-m",
                "flask",
                "--app",
                "english_app:create_english_app()",
                "run",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-reload",
                "--no-debugger",
            ],
            env,
            log,
        )
        try:
            wait_until_up(f"{url}/login", process, log_path)
            yield url
        finally:
            stop_process(process)


def _words_of(page: Page, teacher_text: list[str]) -> str:
    """What a reader sees, without code boxes (the student's code and its output) and
    without text the teacher wrote (titles, class and teacher names)."""
    words: str = page.evaluate(
        """() => {
            const copy = document.body.cloneNode(true);
            copy.querySelectorAll('pre, textarea, script, style, .hr-md, .hr-item__title').forEach(n => n.remove());
            return copy.innerText;
        }"""
    )
    for text in teacher_text:
        words = words.replace(text, "")
    return words


def _assert_english(page: Page, teacher_text: list[str]) -> None:
    words = _words_of(page, teacher_text)
    assert not SERBIAN_LETTERS.search(words), words
    assert not SERBIAN_WORDS.search(words), words


def test_a_student_reads_every_page_in_english(
    browser: Browser, english_url: str, worker: RunningWorker, student: Student
) -> None:
    page = browser.new_page()
    login(page, english_url, student.username, student.password)
    expect(page.locator("html")).to_have_attribute("lang", "en")
    # One predmet: /dashboard goes straight to its page (FR-108).
    page.goto(f"{english_url}/dashboard")
    page.wait_for_url("**/class/1")
    class_name = page.locator("h1.hr-pagehead__title").inner_text()
    expect(page.get_by_role("link", name=ASSIGNMENT_TITLE).first).to_be_visible()
    expect(
        page.get_by_label("Breadcrumb").get_by_role("link", name="My courses")
    ).to_be_visible()
    teacher = page.locator(".hr-pagehead__meta span").first.inner_text()
    teacher_text = [class_name, teacher, ASSIGNMENT_TITLE]
    _assert_english(page, teacher_text)
    _assert_english(page, teacher_text)
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()

    # The editor's own wording is English too: the count line and the way out.
    fill_code(page, CRASHING_CODE)
    expect(page.locator("[data-count]")).to_contain_text("characters")
    expect(page.locator(".hr-editor__cm")).to_be_visible()
    _assert_english(page, teacher_text)

    page.click("button:has-text('Submit solution')")
    page.wait_for_url("**/results/**")
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)
    expect(page.get_by_text("tests passed").first).to_be_visible()
    expect(page.locator("#greska")).to_contain_text("ValueError")
    _assert_english(page, teacher_text)

    page.get_by_role("link", name="All attempts").first.click()
    expect(page.get_by_role("heading", name="My attempts")).to_be_visible()
    _assert_english(page, teacher_text)
    page.close()


def test_a_student_in_two_courses_sees_my_courses(
    browser: Browser, english_url: str, e2e_db: str, student: Student
) -> None:
    with psycopg.connect(e2e_db) as conn:
        teacher_id = conn.execute(
            "SELECT teacher_id FROM classes WHERE id = 1"
        ).fetchone()
        assert teacher_id is not None
        row = conn.execute(
            "INSERT INTO classes (class_code, name, teacher_id) "
            "VALUES (%s, 'Drugi predmet', %s) RETURNING id",
            (generate_class_code(), teacher_id[0]),
        ).fetchone()
        assert row is not None
        student_id = conn.execute(
            "SELECT id FROM students WHERE username = %s", (student.username,)
        ).fetchone()
        assert student_id is not None
        enroll_student(conn, student_id[0], row[0])
    page = browser.new_page()
    login(page, english_url, student.username, student.password)
    page.goto(f"{english_url}/dashboard")
    expect(page.get_by_role("heading", name="My courses")).to_be_visible()
    expect(page.get_by_text("Join a new course").first).to_be_visible()
    assert "subject" not in page.inner_text("body").lower()
    page.close()
