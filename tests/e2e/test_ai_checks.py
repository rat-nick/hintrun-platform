"""FR-117 in the browser (ticket 180): "Proveri jasnoću teksta" on step 1 and "Proveri
moje rešenje" on step 2. The real worker runs the actions with the canned LLM
(fake_llm_worker.py): two clarity entries; a second solution that adds 1 like the
teacher's, or 2 when the title says NESLAGANJE."""

import time

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    RunningWorker,
    login,
)
from hintrun.db_assignments import insert_assignment
from hintrun.test_case_form import CaseRow, to_test_file

pytestmark = pytest.mark.e2e

RUN_TIMEOUT_MS = 90_000
SOLUTION = "print(int(input()) + 1)"
TEXT = "Ispiši ulaz plus 1.\n\nUlaz: broj n.\n\nIzlaz: rezultat."


def make_assignment(e2e_db: str, title: str) -> int:
    with psycopg.connect(e2e_db) as conn:
        record = insert_assignment(
            conn,
            SEEDED_CLASS_ID,
            f"{title} {time.monotonic_ns()}",
            TEXT,
            SOLUTION,
            to_test_file([CaseRow("Primer", False, "1", "2")]),
            2000,
            64,
        )
    return record.id


def open_step_two_when_the_example_passes(
    page: Page, base_url: str, assignment_id: int
) -> None:
    url = f"{base_url}/teacher/assignment/{assignment_id}/edit/resenje"
    page.goto(url)
    expect(page.locator("#primer-linija")).to_contain_text(
        "Prevedeno i pokrenuto na primeru iz teksta", timeout=RUN_TIMEOUT_MS
    )
    # The button was drawn while the example was still being checked.
    page.goto(url)


def test_clarity_entries_are_added_edited_or_ignored(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    assignment_id = make_assignment(e2e_db, "Jasnoća")
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/edit/tekst")

    page.get_by_role("button", name="Proveri jasnoću teksta").click()

    expect(
        page.get_by_role("heading", name="Jasnoća teksta: 2 mesta za dopunu")
    ).to_be_visible(timeout=RUN_TIMEOUT_MS)
    expect(page.get_by_text("Nije rečeno koliki mogu biti brojevi")).to_be_visible()
    # "Dodaj u tekst" puts the first addition at the end and changes nothing else.
    page.get_by_role("button", name="Dodaj u tekst").first.click()
    expect(page.locator(".hr-alert--success")).to_contain_text(
        "Dopuna je dodata u tekst"
    )
    expect(page.locator("#opis")).to_have_value(TEXT + "\n\nVaži 0 ≤ n ≤ 1000.")
    expect(
        page.get_by_role("heading", name="Jasnoća teksta: 1 mesto za dopunu")
    ).to_be_visible()

    # "Izmeni pa dodaj": the second one, edited first, goes after its paragraph.
    page.get_by_text("Izmeni pa dodaj").click()
    page.locator("textarea[name^='addition-']").fill("Svaki broj je u svom redu.")
    page.get_by_role("button", name="Dodaj izmenjeno").click()
    expect(page.locator("#opis")).to_have_value(
        "Ispiši ulaz plus 1.\n\nUlaz: broj n.\n\nSvaki broj je u svom redu."
        "\n\nIzlaz: rezultat.\n\nVaži 0 ≤ n ≤ 1000."
    )

    # Poništi takes the last addition back (FR-118).
    page.get_by_text("Izmene AI").click()
    page.get_by_role("button", name="Poništi").first.click()
    expect(page.locator(".hr-alert--success")).to_contain_text(
        "Izmena AI-ja je poništena"
    )
    expect(page.locator("#opis")).to_have_value(TEXT + "\n\nVaži 0 ≤ n ≤ 1000.")
    page.close()


def test_the_solution_check_agrees(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    assignment_id = make_assignment(e2e_db, "Slaganje")
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    open_step_two_when_the_example_passes(page, base_url, assignment_id)

    page.get_by_role("button", name="Proveri moje rešenje").click()

    expect(page.get_by_text("Drugo rešenje se slaže na svih 9 ulaza")).to_be_visible(
        timeout=RUN_TIMEOUT_MS
    )
    expect(page.get_by_role("button", name="Generiši testove")).to_be_enabled()
    page.close()


def test_a_disagreement_blocks_tests_until_the_text_is_clarified(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    assignment_id = make_assignment(e2e_db, "NESLAGANJE")
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    open_step_two_when_the_example_passes(page, base_url, assignment_id)

    page.get_by_role("button", name="Proveri moje rešenje").click()

    alert = page.get_by_role("alert").filter(has_text="drugo rešenje se ne slaže")
    expect(alert).to_contain_text("se ne slaže na 9 od 9 ulaza", timeout=RUN_TIMEOUT_MS)
    expect(alert).to_contain_text("Vaše rešenje dodaje 1")
    expect(alert).to_contain_text("i još 6 ulaza")
    expect(page.locator(".hr-error-line")).to_have_count(1)
    expect(page.get_by_role("button", name="Generiši testove")).to_be_disabled()
    expect(
        page.get_by_text("Drugo rešenje se ne slaže sa Vašim. Ispravite")
    ).to_be_visible()

    # "Ispraviću rešenje" puts the cursor on the marked line of the solution.
    alert.get_by_role("link", name="Ispraviću rešenje").click()
    expect(page.locator(".cm-activeLine.hr-error-line")).to_have_count(1)

    page.get_by_role("button", name="Dopuni tekst: uvećan za 2").click()
    expect(page.locator("[data-toast]")).to_contain_text("Dopuna je dodata u tekst")
    expect(page.get_by_role("button", name="Generiši testove")).to_be_enabled()
    expect(page.get_by_role("link", name="Ispraviću rešenje")).to_have_count(0)
    page.close()
