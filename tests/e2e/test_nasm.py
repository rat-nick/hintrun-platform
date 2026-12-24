"""FR-55 in the browser: a student of the seeded NASM-only class writes SASM-style code
in a highlighted editor, submits it, and the real nasm image builds and runs it.

The seed (scripts/seed_dev.py) makes the class "1a NASM demo" (NASM only) with the
assignment "Zbir brojeva u asembleru" (docs/examples/assignment_nasm_sum).
"""

import itertools
from pathlib import Path

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect
from web_helpers import seed_student

from e2e.conftest import (
    STUDENT_PASSWORD,
    RunningWorker,
    ask_for_hint,
    code_text,
    design_colour,
    fill_code,
    login,
    token_colour,
)
from e2e.fake_llm_worker import CANNED_HINT
from hintrun.db_classes import enroll_student

pytestmark = pytest.mark.e2e

EXAMPLE = Path(__file__).parents[2] / "docs" / "examples" / "assignment_nasm_sum"
# A build plus five cases, and the page's polling, on a busy test machine.
RESULT_TIMEOUT_MS = 30_000
NOT_ASSEMBLING = """%include "io.inc"

section .text
global CMAIN
CMAIN:
    movv eax, 1
    xor eax, eax
    ret
"""
_usernames = (f"2526-3n-{n:02d}" for n in itertools.count(1))


@pytest.fixture
def nasm_page(
    browser: Browser, base_url: str, e2e_db: str, worker: RunningWorker
) -> Page:
    """A new student of the seeded NASM class, on its assignment's page, with the
    worker running."""
    worker.require_alive()
    username = next(_usernames)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT c.id, a.id FROM classes c JOIN assignments a ON a.class_id = c.id "
            "WHERE c.languages = '{nasm}'"
        ).fetchone()
        assert row is not None, "the seed made no NASM class"
        class_id, assignment_id = int(row[0]), int(row[1])
        student_id = seed_student(conn, username, STUDENT_PASSWORD)
        enroll_student(conn, student_id, class_id)
    page = browser.new_page()
    login(page, base_url, username, STUDENT_PASSWORD)
    page.goto(f"{base_url}/assignment/{assignment_id}")
    return page


def submit(page: Page, code: str) -> None:
    fill_code(page, code)
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")


def test_the_editor_highlights_nasm_and_the_upload_takes_asm(nasm_page: Page) -> None:
    page = nasm_page
    # One allowed language: no picker, the editor is NASM from the start.
    expect(page.locator("select[name=language]")).to_have_count(0)
    expect(page.locator(".hr-editor")).to_have_attribute("data-lang", "nasm")
    expect(page.locator("#file")).to_have_attribute("accept", ".asm,.txt")

    fill_code(page, 'CMAIN:\n    mov eax, 0x1F ; one\n    msg db "hi", 0\n')

    # The colours of the read-only view (ticket 055): label, instruction, register,
    # number, comment, string, assembler word.
    colour = {
        name: design_colour(page, name)
        for name in (
            "--code-def",
            "--code-keyword",
            "--code-builtin",
            "--code-string",
            "--code-comment",
        )
    }
    assert token_colour(page, "CMAIN:") == colour["--code-def"]
    assert token_colour(page, "msg") == colour["--code-def"]
    assert token_colour(page, "mov") == colour["--code-keyword"]
    assert token_colour(page, "eax") == colour["--code-builtin"]
    assert token_colour(page, "0x1F") == colour["--code-string"]
    assert token_colour(page, "; one") == colour["--code-comment"]
    assert token_colour(page, '"hi"') == colour["--code-string"]
    assert token_colour(page, "db") == colour["--code-keyword"]
    assert code_text(page) == 'CMAIN:\n    mov eax, 0x1F ; one\n    msg db "hi", 0\n'


def test_a_program_that_does_not_assemble_shows_the_line_and_gets_a_hint(
    nasm_page: Page,
) -> None:
    page = nasm_page
    submit(page, NOT_ASSEMBLING)

    trace = page.locator("#greska")
    expect(trace).to_contain_text("red 6: error:", timeout=RESULT_TIMEOUT_MS)
    expect(trace).not_to_contain_text("/build")
    expect(trace).to_contain_text("Ovo su ispisali asembler i linker")
    expect(page.locator(".hr-tests__row").first).to_contain_text(
        "Program nije preveden"
    )
    # Ticket 170: the compile message is inside the first card, then the hint panel,
    # then the other tests.
    expect(page.locator("#first-area details[open] #greska")).to_be_visible()
    tops = page.evaluate(
        """() => ['first-area', 'hint-area', 'tests-area'].map(
            (id) => document.getElementById(id).getBoundingClientRect().top)"""
    )
    assert tops == sorted(tops), tops

    # FR-56: NASM has its own hint prompt, so the student can ask, and the hint the
    # worker gets from the (canned) model through the NASM prompt is shown.
    ask_for_hint(page)
    expect(page.get_by_text(CANNED_HINT)).to_be_visible(timeout=RESULT_TIMEOUT_MS)


def test_the_example_solution_passes_every_test(nasm_page: Page) -> None:
    page = nasm_page
    submit(page, (EXAMPLE / "solution.asm").read_text())

    tests = page.locator(".hr-scorehead__line")
    expect(tests).to_contain_text("5 od 5 testova prošlo", timeout=RESULT_TIMEOUT_MS)
