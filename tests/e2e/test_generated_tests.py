"""FR-116 in the browser (ticket 176): the teacher presses "Generiši testove", the real
worker runs the action with the canned LLM (fake_llm_worker.py: n-1 numeric inputs and one
that crashes the solution), and the review table adds the chosen tests. Edit mode of an
assignment with submissions switches a test off."""

import re
import time

import psycopg
import pytest
from playwright.sync_api import Browser, expect
from web_helpers import seed_student

from e2e.assignment_form import start_assignment
from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    RunningWorker,
    fill_editor,
    login,
)
from hintrun.db_assignments import insert_assignment
from hintrun.test_case_form import CaseRow, to_test_file

pytestmark = pytest.mark.e2e

RUN_TIMEOUT_MS = 90_000
SOLUTION = "print(int(input()) + 1)"


def test_generate_review_and_add_tests(
    browser: Browser, base_url: str, worker: RunningWorker
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(
        page, base_url, SEEDED_CLASS_ID, f"Generisani {time.monotonic_ns()}"
    )
    fill_editor(page, "#ref", SOLUTION)
    page.fill("#primer-ulaz", "1")
    page.fill("#primer-izlaz", "2")
    # The example becomes the first test and the page is drawn again.
    expect(page.locator("#case-0-name")).to_have_value("Primer", timeout=60_000)
    expect(page.locator("#primer-linija")).to_contain_text(
        "Prevedeno i pokrenuto na primeru iz teksta", timeout=60_000
    )

    generate = page.get_by_role("button", name="Generiši testove")
    expect(generate).to_be_enabled()
    generate.click()

    # The run goes through the worker; the waiting box polls and then reloads the page.
    expect(
        page.get_by_role("heading", name=re.compile("Pregled predloga: 8 testova"))
    ).to_be_visible(timeout=RUN_TIMEOUT_MS)
    expect(page.get_by_text("Prikaži i izmeni")).to_be_visible()
    assert page.locator("[data-pick]:not([disabled])").count() == 7
    assert page.locator("[data-pick][disabled]").count() == 1
    expect(page.get_by_text("Vaše rešenje je palo")).to_be_visible()
    add = page.locator("[data-add-button]")
    expect(add).to_contain_text("Dodaj 7 izabranih testova")

    page.locator("[data-pick]").first.uncheck()
    expect(add).to_contain_text("Dodaj 6 izabranih testova")
    add.click()

    expect(page.locator(".hr-alert--success")).to_contain_text("Dodato: 6 testova")
    expect(page.locator("#case-6-name")).to_have_count(1)
    expect(page.locator("#case-7-name")).to_have_count(0)
    # Adding queued the solution's check on every test.
    expect(page.locator("#primer-linija")).to_be_visible()

    # Poništi in the notice takes the added tests back (FR-118, ticket 177).
    page.locator(".hr-toast").get_by_role("button", name="Poništi").click()
    expect(page.locator(".hr-alert--success")).to_contain_text(
        "Izmena AI-ja je poništena"
    )
    expect(page.locator("#case-1-name")).to_have_count(0)
    expect(page.locator("#case-0-name")).to_have_value("Primer")
    page.get_by_text("Izmene AI").click()
    expect(page.get_by_text("poništeno", exact=True)).to_be_visible()
    page.close()


def test_edit_mode_switches_a_test_off_and_keeps_the_old_results(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    with psycopg.connect(e2e_db) as conn:
        record = insert_assignment(
            conn,
            SEEDED_CLASS_ID,
            f"Predate {time.monotonic_ns()}",
            "Ispiši ulaz plus 1.",
            SOLUTION,
            to_test_file(
                [CaseRow("Primer", False, "1", "2"), CaseRow("drugi", True, "5", "6")]
            ),
            2000,
            64,
        )
        student_id = seed_student(
            conn, f"e2e-edit-{time.monotonic_ns()}", "lozinka-1234"
        )
        submission = conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code, status) "
            "VALUES (%s, %s, 'print(2)', 'done') RETURNING id",
            (record.id, student_id),
        ).fetchone()
        assert submission is not None
        for name in ("Primer", "drugi"):
            conn.execute(
                "INSERT INTO test_results (submission_id, test_name, outcome, output, "
                "duration_ms, hidden) VALUES (%s, %s, 'passed', 'x', 5, %s)",
                (submission[0], name, name == "drugi"),
            )
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)

    page.goto(f"{base_url}/teacher/assignment/{record.id}/edit/resenje")
    expect(page.locator(".hr-alert--info").first).to_contain_text("ima 1 predaju")
    expect(
        page.get_by_role("heading", name="Testovi: 2, od toga 1 vidljiv")
    ).to_be_visible()
    page.locator('input[name="keep-1"]').uncheck()
    page.get_by_role("button", name="Sačuvaj testove").click()

    expect(page.locator(".hr-alert--success")).to_contain_text("Testovi su sačuvani")
    expect(
        page.get_by_role("heading", name="Testovi: 1, od toga 1 vidljiv")
    ).to_be_visible()
    with psycopg.connect(e2e_db) as conn:
        results = conn.execute(
            "SELECT count(*) FROM test_results WHERE submission_id = %s",
            (submission[0],),
        ).fetchone()
    assert results == (2,)
    page.close()
