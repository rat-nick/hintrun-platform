"""FR-77 in the browser: a real Flask submission, judged by the worker in the sandbox,
and what the student's result page shows of a failed web case.

The seeded Flask class has "Prodavnica (Flask)". Its case "prijava pa profil" is a POST
/login then a GET /me; the app below answers the POST as expected and the GET wrongly.
"""

import itertools
from pathlib import Path

import psycopg
import pytest
from playwright.sync_api import Browser, expect
from web_helpers import seed_student

from e2e.conftest import STUDENT_PASSWORD, RunningWorker, fill_code, login
from e2e.test_web_assignments import flask_class_id
from hintrun.db_classes import enroll_student

pytestmark = pytest.mark.e2e

EXAMPLE = Path(__file__).parents[2] / "docs" / "examples" / "assignment_flask_shop"
RESULT_TIMEOUT_MS = 60_000
# The reference app, except that /me claims the user is an admin.
WRONG_ME = (
    (EXAMPLE / "app.py")
    .read_text(encoding="utf-8")
    .replace("admin=False", "admin=True")
)
_usernames = (f"2526-3r-{n:02d}" for n in itertools.count(1))


def test_a_failed_web_case_shows_the_passed_step_and_the_differing_one(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    class_id = flask_class_id(e2e_db)
    username = next(_usernames)
    with psycopg.connect(e2e_db) as conn:
        student_id = seed_student(conn, username, STUDENT_PASSWORD)
        enroll_student(conn, student_id, class_id)
    page = browser.new_page()
    login(page, base_url, username, STUDENT_PASSWORD)
    page.goto(f"{base_url}/class/{class_id}")
    page.get_by_role("link", name="Prodavnica (Flask)").first.click()
    # The example (FR-31): the first visible case, with what it expects.
    expect(page.get_by_role("heading", name="Primer")).to_be_visible()
    example = page.get_by_label("Primer", exact=True)
    expect(example.locator("[data-web-step='1']")).to_contain_text("POST /login")
    # Step 2 expects a JSON body of two keys: indented, it takes more than one line.
    body = example.locator("[data-web-step='2'] pre", has_text="admin")
    assert '\n  "' in body.first.inner_text()
    fill_code(page, WRONG_ME)
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)

    case = page.locator("details.hr-testcase", has_text="prijava pa profil")
    expect(case).to_have_attribute("open", "")
    expect(case.locator("[data-web-step='1']")).to_have_attribute("data-mark", "passed")
    second = case.locator("[data-web-step='2']")
    expect(second).to_have_attribute("data-mark", "failed")
    expect(second.locator("mark")).to_contain_text("true")
    # Only the body differs: the status matched.
    expect(second.locator("mark")).to_have_count(1)
