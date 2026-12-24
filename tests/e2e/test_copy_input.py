"""FR-69: the "Kopiraj" button copies a test's input exactly as stored (ticket 051)."""

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import SEEDED_CLASS_ID, Student, login
from hintrun.test_case_form import CaseRow, to_test_file

pytestmark = pytest.mark.e2e

# Starts with an empty line, has a tab, trailing spaces, an empty line in the middle and
# ends with spaces and a line break: everything a hand selection loses.
TRICKY_INPUT = "\n  a\tb  \n\nc  \n"
TITLE = "Kopiranje ulaza"


@pytest.fixture
def assignment_id(e2e_db: str) -> int:
    test_file = to_test_file([CaseRow("primer", False, TRICKY_INPUT, "x")])
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "INSERT INTO assignments (class_id, title, description, test_file, "
            "time_limit_ms, memory_limit_mb, open) "
            "SELECT class_id, %s, 'Opis.', %s, time_limit_ms, memory_limit_mb, TRUE "
            "FROM assignments WHERE class_id = %s ORDER BY id LIMIT 1 RETURNING id",
            (TITLE, test_file, SEEDED_CLASS_ID),
        ).fetchone()
    assert row is not None
    return int(row[0])


def open_example(browser: Browser, base_url: str, student: Student, assignment: int):  # type: ignore[no-untyped-def]
    permissions = (
        ["clipboard-read", "clipboard-write"]
        if browser.browser_type.name == "chromium"
        else []
    )
    context = browser.new_context(permissions=permissions)
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/assignment/{assignment}")
    return page


def test_the_button_puts_the_stored_input_on_the_clipboard_and_confirms(
    browser: Browser, base_url: str, student: Student, assignment_id: int
) -> None:
    page = open_example(browser, base_url, student, assignment_id)
    # The example's button; the "Testovi" tab lists the same case again (FR-91).
    example = page.get_by_label("Primer", exact=True)
    button = example.locator("[data-copy]")
    expect(page.get_by_role("button", name="Kopiraj ulaz")).to_have_count(1)
    expect(button.locator(".i-copy")).to_be_visible()
    box = button.bounding_box()
    assert box is not None and box["width"] >= 43.5 and box["height"] >= 43.5
    button.click()
    expect(button.locator(".i-check")).to_be_visible()
    expect(example.locator("[data-copy-status]")).to_have_text("Kopirano")
    if browser.browser_type.name == "chromium":
        assert page.evaluate("navigator.clipboard.readText()") == TRICKY_INPUT
    expect(button.locator(".i-copy")).to_be_visible(timeout=4000)


def test_a_refused_clipboard_says_so_and_selects_the_text(
    browser: Browser, base_url: str, student: Student, assignment_id: int
) -> None:
    page = open_example(browser, base_url, student, assignment_id)
    page.evaluate(
        "() => { navigator.clipboard.writeText = () => Promise.reject(new Error('no')); }"
    )
    example = page.get_by_label("Primer", exact=True)
    example.locator("[data-copy]").click()
    expect(example.locator("[data-copy-status]")).to_have_text("Nije kopirano")
    expect(example.locator("[data-copy] .i-triangle-alert")).to_be_visible()
    # Chromium leaves the last line break out of a selection's string, Firefox keeps it.
    selected = page.evaluate("window.getSelection().toString()")
    assert selected.rstrip("\n") == TRICKY_INPUT.rstrip("\n")


def test_without_javascript_there_is_no_button(
    browser: Browser, base_url: str, student: Student, assignment_id: int
) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    page.goto(f"{base_url}/login")
    page.fill("input[name=username]", student.username)
    page.fill("input[name=password]", student.password)
    page.click("button[type=submit]")
    page.wait_for_url(lambda url: "/login" not in url)
    page.goto(f"{base_url}/assignment/{assignment_id}")
    expect(page.locator(".hr-io__body").first).to_be_visible()
    copy_buttons = page.locator("[data-copy]")
    assert copy_buttons.count() >= 1
    for index in range(copy_buttons.count()):
        expect(copy_buttons.nth(index)).to_be_hidden()
