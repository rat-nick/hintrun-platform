"""FR-119 and FR-120 in the browser (ticket 190): "Pretvori u priču" on step 1 and
"Generiši rešenje" on step 2. The real worker runs the actions with the canned LLM
(fake_llm_worker.py): a story opening that replaces nothing, and the solution that adds 1."""

import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import (
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    RunningWorker,
    login,
)
from e2e.fake_llm_worker import CANNED_OPENING
from e2e.test_ai_checks import (
    RUN_TIMEOUT_MS,
    TEXT,
    make_assignment,
    open_step_two_when_the_example_passes,
)

pytestmark = pytest.mark.e2e


def test_a_story_is_proposed_accepted_and_undone(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    assignment_id = make_assignment(e2e_db, "Priča")
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/edit/tekst")

    page.get_by_role("button", name="sport").click()
    expect(page.get_by_label("Tema priče")).to_have_value("sport")
    page.get_by_role("button", name="Pretvori u priču").click()

    expect(page.get_by_role("heading", name="Predlog priče")).to_be_visible(
        timeout=RUN_TIMEOUT_MS
    )
    expect(page.get_by_text(CANNED_OPENING)).to_be_visible()
    expect(page.get_by_label("Tema priče")).to_have_value("sport")
    # Nothing is saved yet.
    expect(page.locator("#opis")).to_have_value(TEXT)

    page.get_by_role("button", name="Prihvati priču").click()
    expect(page.locator("[data-toast]")).to_contain_text("Priča je upisana u tekst")
    expect(page.locator("#opis")).to_have_value(f"{CANNED_OPENING}\n\n{TEXT}")
    page.get_by_text("Izmene AI ·").click()
    expect(page.get_by_role("cell", name="Nova priča")).to_be_visible()

    page.locator("[data-toast]").get_by_role("button", name="Poništi").click()
    expect(page.get_by_text("Izmena AI-ja je poništena")).to_be_visible()
    expect(page.locator("#opis")).to_have_value(TEXT)
    page.close()


def test_a_solution_is_generated_confirmed_and_accepted(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    assignment_id = make_assignment(e2e_db, "Rešenje")
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    open_step_two_when_the_example_passes(page, base_url, assignment_id)

    page.get_by_role("button", name="Generiši rešenje").click()

    expect(page.get_by_text("Rešenje prolazi primer iz teksta.")).to_be_visible(
        timeout=RUN_TIMEOUT_MS
    )

    # A solution is already there, so accepting asks first.
    page.get_by_role("button", name="Prihvati rešenje").click()
    expect(page.get_by_role("heading", name="Zameniti rešenje?")).to_be_visible()
    page.get_by_role("button", name="Zameni rešenje").click()

    expect(page.locator("[data-toast]")).to_contain_text("Rešenje je zamenjeno")
    page.get_by_text("Izmene AI ·").click()
    expect(page.get_by_role("cell", name="Rešenje koje je napisao AI")).to_be_visible()
    expect(page.get_by_role("button", name="Prihvati rešenje")).to_have_count(0)
    page.close()
