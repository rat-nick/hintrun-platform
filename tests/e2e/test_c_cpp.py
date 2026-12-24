"""FR-83 in the browser: a student of the seeded C/C++ class picks C or C++, submits a
program written for Code::Blocks, and the real gcc image builds and runs it.

The seed (scripts/seed_dev.py) makes the class "1a C/C++ demo" (C and C++) with the
assignment "Zbir velikih brojeva (C/C++)" (docs/examples/assignment_cpp_sum).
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

EXAMPLE = Path(__file__).parents[2] / "docs" / "examples" / "assignment_cpp_sum"
# A build plus five cases, and the page's polling, on a busy test machine.
RESULT_TIMEOUT_MS = 30_000
# Written in Code::Blocks on Windows: conio.h does not exist here (FR-83).
WITH_CONIO = """#include <stdio.h>
#include <conio.h>

int main() {
    int n;
    scanf("%d", &n);
    printf("%d\\n", n);
    getch();
    return 0;
}
"""
_usernames = (f"2526-3c-{n:02d}" for n in itertools.count(1))


@pytest.fixture
def c_cpp_page(
    browser: Browser, base_url: str, e2e_db: str, worker: RunningWorker
) -> Page:
    """A new student of the seeded C/C++ class, on its assignment's page, with the
    worker running."""
    worker.require_alive()
    username = next(_usernames)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT c.id, a.id FROM classes c JOIN assignments a ON a.class_id = c.id "
            "WHERE c.languages = '{c,cpp}'"
        ).fetchone()
        assert row is not None, "the seed made no C/C++ class"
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


def test_the_picker_offers_c_and_cpp_with_their_file_endings(c_cpp_page: Page) -> None:
    page = c_cpp_page
    picker = page.locator("select[name=language]")
    expect(picker.locator("option")).to_have_text(["C", "C++"])
    expect(page.locator("#file")).to_have_attribute("accept", ".c,.txt")

    picker.select_option("cpp")

    expect(page.locator("#file")).to_have_attribute("accept", ".cpp,.cc,.cxx,.txt")


def test_a_windows_header_is_a_build_error_with_the_line_no_paths_and_a_hint(
    c_cpp_page: Page,
) -> None:
    page = c_cpp_page
    page.locator("select[name=language]").select_option("c")
    submit(page, WITH_CONIO)

    trace = page.locator("#greska")
    expect(trace).to_contain_text(
        "red 2: fatal error: conio.h: No such file or directory",
        timeout=RESULT_TIMEOUT_MS,
    )
    expect(trace).not_to_contain_text("/build")
    expect(trace).not_to_contain_text("/usr/")
    expect(trace).to_contain_text("Ovo su ispisali prevodilac i linker")
    expect(page.locator(".hr-tests__row").first).to_contain_text(
        "Program nije preveden"
    )
    # FR-84: C has its own hint prompt, so the student can ask, and the hint the worker
    # gets from the (canned) model through c-v1 and the c leak rules is shown.
    ask_for_hint(page)
    expect(page.get_by_text(CANNED_HINT)).to_be_visible(timeout=RESULT_TIMEOUT_MS)


def test_the_example_solution_passes_every_test_in_cpp(c_cpp_page: Page) -> None:
    page = c_cpp_page
    page.locator("select[name=language]").select_option("cpp")
    submit(page, (EXAMPLE / "solution.cpp").read_text())

    tests = page.locator(".hr-scorehead__line")
    expect(tests).to_contain_text("5 od 5 testova prošlo", timeout=RESULT_TIMEOUT_MS)


def test_the_editor_colours_c_and_cpp(c_cpp_page: Page) -> None:
    # Ticket 069 / 103: the same colours as the read-only view; C++ adds its own keywords.
    page = c_cpp_page
    picker = page.locator("select[name=language]")
    code = (
        "#include <stdio.h>\n// one\nclass A {};\n"
        "int main() { char c = 'x'; return 0x1F; } /* two */\n"
        'const char *s = "hi";\n'
    )
    keyword = design_colour(page, "--code-keyword")

    picker.select_option("c")
    expect(page.locator(".hr-editor")).to_have_attribute("data-lang", "c")
    fill_code(page, code)
    assert token_colour(page, "#include <stdio.h>") == keyword
    assert token_colour(page, "// one") == design_colour(page, "--code-comment")
    assert token_colour(page, "/* two */") == design_colour(page, "--code-comment")
    assert token_colour(page, "'x'") == design_colour(page, "--code-string")
    assert token_colour(page, '"hi"') == design_colour(page, "--code-string")
    assert token_colour(page, "0x1F") == design_colour(page, "--code-builtin")
    assert token_colour(page, "int") == keyword
    # "class" is a C++ word only.
    assert token_colour(page, "class") != keyword

    picker.select_option("cpp")
    expect(page.locator(".hr-editor")).to_have_attribute("data-lang", "cpp")
    assert token_colour(page, "class") == keyword
    assert code_text(page) == code


def test_the_editor_marks_the_line_of_a_build_error_until_the_code_is_edited(
    c_cpp_page: Page,
) -> None:
    page = c_cpp_page
    page.locator("select[name=language]").select_option("c")
    submit(page, WITH_CONIO)

    # FR-110: the message says "red 2", and the editor marks line 2 (text and gutter).
    expect(page.locator("#greska")).to_have_attribute(
        "data-error-line", "2", timeout=RESULT_TIMEOUT_MS
    )
    marked = page.locator(".hr-editor__cm .cm-line.hr-error-line")
    expect(marked).to_have_count(1)
    expect(marked).to_have_text("#include <conio.h>")
    expect(page.locator(".cm-lineNumbers .hr-error-gutter")).to_have_text("2")

    page.locator(".hr-editor__cm .cm-content").click()
    page.keyboard.type("x")
    expect(page.locator(".hr-error-line")).to_have_count(0)
    expect(page.locator(".hr-error-gutter")).to_have_count(0)
