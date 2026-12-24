"""Ticket 063 in the browser: paste YAML, load, see the rows, save, reload."""

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.assignment_form import go_to_settings, start_assignment
from e2e.conftest import SEEDED_CLASS_ID, TEACHER_EMAIL, TEACHER_PASSWORD, login

pytestmark = pytest.mark.e2e

PASTED = """```yaml
cases:
  - name: zbir
    input: |
      2
      3
    expected_output: |
      5
  - name: skriven
    hidden: true
    input: "10\\n20\\n"
    expected_output: "30\\n"
```"""


def test_a_teacher_pastes_yaml_loads_it_and_saves(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(
        page,
        base_url,
        SEEDED_CLASS_ID,
        "Zbir iz YAML-a",
        description="Saberi dva broja.",
    )

    page.get_by_text("Testovi iz YAML-a").click()
    page.fill("#yaml-paste", PASTED)
    page.get_by_role("button", name="Učitaj u testove").click()

    expect(page.get_by_text("Učitani testovi: 2")).to_be_visible()
    expect(page.locator("#case-0-name")).to_have_value("zbir")
    expect(page.locator("#case-0-input")).to_have_value("2\n3")
    expect(page.locator("#case-1-name")).to_have_value("skriven")
    expect(page.locator("#case-2-name")).to_have_count(0)

    go_to_settings(page)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT id FROM assignments WHERE title = 'Zbir iz YAML-a'"
        ).fetchone()
    assert row is not None
    page.goto(f"{base_url}/teacher/assignment/{row[0]}/edit/resenje")
    expect(page.locator("#case-0-name")).to_have_value("zbir")
    expect(page.locator("#case-1-expected")).to_have_value("30")
    page.close()
