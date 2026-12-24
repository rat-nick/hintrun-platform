"""FR-114 in the browser (ticket 173): the assignment form saves as the teacher types and
step 2 runs the solution on the example with the real worker."""

import re
import time

import pytest
from playwright.sync_api import Browser, Route, expect

from e2e.assignment_form import start_assignment
from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    RunningWorker,
    fill_editor,
    login,
)

pytestmark = pytest.mark.e2e


def test_typing_a_title_saves_it_without_a_button(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    assignment_id = start_assignment(
        page, base_url, SEEDED_CLASS_ID, f"Samo {time.monotonic_ns()}"
    )
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/edit/tekst")
    title = f"Sam sačuva {time.monotonic_ns()}"

    page.fill("#naslov", title)

    expect(page.locator("[data-form-note]")).to_contain_text(
        re.compile("Sve izmene su sačuvane · pre \\d+ s"), timeout=10000
    )
    expect(page.locator(".hr-savebar")).to_contain_text("Čuva se samo, dok kucate")
    page.reload()
    expect(page.locator("#naslov")).to_have_value(title)
    page.close()


def test_a_field_that_does_not_validate_is_named_under_it(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    assignment_id = start_assignment(
        page, base_url, SEEDED_CLASS_ID, f"Greška {time.monotonic_ns()}"
    )
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/edit/tekst")

    page.fill("#naslov", "")

    expect(page.locator("[data-form-note]")).to_contain_text(
        "Nije sačuvano: Naslov", timeout=10000
    )
    expect(page.locator(".hr-field__error")).to_contain_text("Unesite naslov.")
    page.fill("#naslov", "Opet dobro")
    expect(page.locator("[data-form-note]")).to_contain_text(
        "Sve izmene su sačuvane", timeout=10000
    )
    expect(page.locator(".hr-field__error")).to_have_count(0)
    page.close()


def test_the_solution_runs_on_the_example_and_the_line_turns_green(
    browser: Browser, base_url: str, worker: RunningWorker
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    assignment_id = start_assignment(
        page, base_url, SEEDED_CLASS_ID, f"Primer {time.monotonic_ns()}"
    )

    fill_editor(page, "#ref", "print(6)")
    page.fill("#primer-izlaz", "6")

    expect(page.locator("#primer-linija")).to_contain_text(
        "Prevedeno i pokrenuto na primeru iz teksta", timeout=60000
    )
    # The example is the first test now: a row of the editor, and its fields are gone.
    expect(page.locator("#case-0-name")).to_have_value("Primer")
    expect(page.locator("#primer-izlaz")).to_have_count(0)
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/edit/resenje")
    expect(page.locator("#primer-linija")).to_contain_text("izlaz")
    page.close()


def test_dalje_pressed_as_the_example_reload_is_due_is_not_lost(
    browser: Browser, base_url: str, worker: RunningWorker
) -> None:
    """Ticket 185: the example becomes the first test and the page draws itself again
    (form-autosave.js). The mouse goes down on "Dalje" before the answer of that save
    arrives, and comes up after it; the reload waits for the press, so the click goes
    through and step 3 opens on the one press."""
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(
        page, base_url, SEEDED_CLASS_ID, f"Primer klik {time.monotonic_ns()}"
    )
    held: list[Route] = []
    page.route("**/edit/resenje/autosave", lambda route: held.append(route))
    fill_editor(page, "#ref", "print(6)")
    page.fill("#primer-izlaz", "6")
    page.locator("#primer-izlaz").blur()
    expect_sent = 100
    while not held and expect_sent:
        page.wait_for_timeout(100)
        expect_sent -= 1
    assert held, "no autosave was sent"

    page.get_by_role("button", name="Dalje: Podešavanja").hover()
    page.mouse.down()
    page.unroute("**/edit/resenje/autosave")
    for route in held:
        route.continue_()
    expect(page.locator("[data-form-note]")).to_have_attribute(
        "data-state", "saved", timeout=20000
    )
    page.mouse.up()
    page.wait_for_url(re.compile(r"/edit/podesavanja$"), timeout=10000)
    page.close()
