"""Ticket 062 in the browser: the SQL editor of the web assignment form (highlighting,
exact save), and the copy button of the schema block on the student page."""

import itertools
import re
import time

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect
from web_helpers import seed_student

from e2e.assignment_form import go_to_settings, start_assignment
from e2e.conftest import (
    STUDENT_PASSWORD,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    design_colour,
    fill_editor,
    login,
    token_colour,
)
from e2e.test_web_assignments import FLASK_CLASS, flask_class_id
from hintrun.db_classes import enroll_student
from hintrun.web_test_form import EXAMPLE_CASES

pytestmark = pytest.mark.e2e

# A comment, a quote with an escape, a blank line, a block comment and a lower-case keyword.
SCHEMA = (
    "-- korisnici\n"
    "CREATE TABLE users (id INTEGER PRIMARY KEY, name text NOT NULL);\n"
    "\n"
    "/* pocetni podaci */\n"
    "INSERT INTO users (id, name) VALUES (1, 'O''Brien');\n"
)
YAML_SAMPLE = """# primer
cases:
  - name: "prvi test"
    steps:
      - method: GET
        path: /
        expect: {status: 200}
"""
_usernames = (f"2526-3s-{n:02d}" for n in itertools.count(1))


def open_switched_form(browser: Browser, base_url: str, e2e_db: str) -> Page:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(
        page,
        base_url,
        flask_class_id(e2e_db),
        f"Veb {time.monotonic_ns()}",
        kind="http",
    )
    return page


def type_after_clearing(page: Page) -> None:
    """Clear the SQL field and type "a:", Enter, "b"."""
    fill_editor(page, "#sql", "")
    page.keyboard.type("a:")
    page.keyboard.press("Enter")
    page.keyboard.type("b")
    expect(page.locator("#sql")).to_have_value("a:\nb")


def test_the_sql_field_is_highlighted_and_saved_exactly_as_typed(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    page = open_switched_form(browser, base_url, e2e_db)
    expect(page.locator("#testovi-yaml")).to_have_value(EXAMPLE_CASES)
    fill_editor(page, "#sql", SCHEMA)

    # CodeMirror's own highlighting, in the design tokens' colours (ticket 104).
    assert token_colour(page, "-- korisnici", "#sql") == design_colour(
        page, "--code-comment"
    )
    assert token_colour(page, "/* pocetni podaci */", "#sql") == design_colour(
        page, "--code-comment"
    )
    assert token_colour(page, "'O''Brien'", "#sql") == design_colour(
        page, "--code-string"
    )
    assert token_colour(page, "1", "#sql") == design_colour(page, "--code-builtin")
    for word in ("CREATE", "TABLE", "NOT", "NULL", "INSERT", "INTO", "VALUES"):
        assert token_colour(page, word, "#sql") == design_colour(
            page, "--code-keyword"
        ), word
    expect(
        page.locator("#sql")
        .locator("xpath=ancestor::*[@data-lang][1]")
        .locator(".hr-editor__count")
    ).to_contain_text(f"{len(SCHEMA)} / ")

    # Enter after a ":" does not indent in SQL.
    type_after_clearing(page)

    fill_editor(page, "#sql", SCHEMA)
    fill_editor(page, "#testovi-yaml", YAML_SAMPLE)
    go_to_settings(page)
    match = re.search(r"/teacher/assignment/(\d+)/edit", page.url)
    assert match is not None
    page.goto(f"{base_url}/teacher/assignment/{match.group(1)}/edit/resenje")
    expect(page.locator("#sql")).to_have_value(SCHEMA)
    # The editor shows what the page sent, not an empty box (the draft prefill alike).
    expect(
        page.locator("#sql").locator("xpath=..").locator(".cm-content")
    ).to_contain_text("CREATE TABLE users")


def test_the_yaml_field_is_highlighted_and_comes_back_as_typed(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    page = open_switched_form(browser, base_url, e2e_db)
    root = page.locator("#testovi-yaml").locator("xpath=ancestor::*[@data-lang][1]")
    expect(root).to_have_attribute("data-lang", "yaml")
    fill_editor(page, "#testovi-yaml", YAML_SAMPLE)

    assert token_colour(page, "# primer", "#testovi-yaml") == design_colour(
        page, "--code-comment"
    )
    assert token_colour(page, '"prvi test"', "#testovi-yaml") == design_colour(
        page, "--code-string"
    )
    for key in ("cases", "name", "method"):
        assert token_colour(page, key, "#testovi-yaml") == design_colour(
            page, "--code-def"
        ), key
    expect(root.locator(".hr-editor__count")).to_contain_text(f"{len(YAML_SAMPLE)} / ")

    # The SQL is empty, so saving fails and redraws the form: the text is unchanged.
    page.get_by_role("button", name="Dalje: Podešavanja").click()
    expect(page.locator("#sql-err")).to_be_visible()
    expect(page.locator("#testovi-yaml")).to_have_value(YAML_SAMPLE)


def test_the_copy_button_puts_the_schema_on_the_clipboard(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    username = next(_usernames)
    class_id = flask_class_id(e2e_db)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT id, test_file FROM assignments WHERE class_id = %s ORDER BY id LIMIT 1",
            (class_id,),
        ).fetchone()
        assert row is not None
        student_id = seed_student(conn, username, STUDENT_PASSWORD)
        enroll_student(conn, student_id, class_id)
    from hintrun.web_test_form import fields_from_test_file

    sql = fields_from_test_file(str(row[1])).database
    permissions = (
        ["clipboard-read", "clipboard-write"]
        if browser.browser_type.name == "chromium"
        else []
    )
    page = browser.new_context(permissions=permissions).new_page()
    login(page, base_url, username, STUDENT_PASSWORD)
    page.goto(f"{base_url}/assignment/{int(row[0])}")
    page.get_by_role("button", name="Kopiraj SQL").click()
    # The page has a second copy button (the app.db command); look at the schema's.
    schema_block = page.locator(".hr-io").filter(
        has=page.get_by_role("button", name="Kopiraj SQL")
    )
    expect(schema_block.locator("[data-copy-status]")).to_have_text("Kopirano")
    if browser.browser_type.name == "chromium":
        assert page.evaluate("navigator.clipboard.readText()") == sql
    assert FLASK_CLASS
