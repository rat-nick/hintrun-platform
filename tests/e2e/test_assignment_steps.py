"""FR-114 in the browser: the assignment form is three steps (ticket 172), each its own
page, working without JavaScript."""

import re
import time

import pytest
from playwright.sync_api import Browser, expect

from e2e.assignment_form import (
    create_assignment,
    fill_cases,
    fill_step_one,
    go_to_settings,
)
from e2e.conftest import SEEDED_CLASS_ID, TEACHER_EMAIL, TEACHER_PASSWORD, login

pytestmark = pytest.mark.e2e


def test_a_teacher_writes_an_assignment_through_the_three_steps(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    title = f"Koraci {time.monotonic_ns()}"

    page.goto(f"{base_url}/teacher/class/{SEEDED_CLASS_ID}/assignments/new")
    expect(page.get_by_role("heading", name="Novi zadatak")).to_be_visible()
    expect(page.locator("[aria-current=step]")).to_contain_text("1. Tekst")
    fill_step_one(page, title)
    page.get_by_role("button", name="Dalje: Rešenje i testovi").click()

    page.wait_for_url(re.compile(r"/edit/resenje$"))
    expect(page.locator("[aria-current=step]")).to_contain_text("2. Rešenje i testovi")
    expect(page.locator(".hr-steps")).to_contain_text("Gotovo · Naslov i tekst")
    # Without a test, "Dalje" is the quiet button.
    expect(page.get_by_role("button", name="Dalje: Podešavanja")).to_have_class(
        re.compile("hr-btn--secondary")
    )
    fill_cases(page, [("prvi", "", "1", False), ("drugi", "", "2", True)], "print(1)")
    page.get_by_role("button", name="Nazad: Tekst").click()
    page.wait_for_url(re.compile(r"/edit/tekst$"))
    expect(page.locator("#naslov")).to_have_value(title)
    page.get_by_role("button", name="Dalje: Rešenje i testovi").click()
    expect(page.locator("#case-1-name")).to_have_value("drugi")
    expect(page.locator(".hr-steps")).to_contain_text("2 testa, 1 vidljiv")
    go_to_settings(page)
    expect(page.locator("[aria-current=step]")).to_contain_text("3. Podešavanja")
    expect(page.get_by_text("Tekst zadatka je napisan")).to_be_visible()
    expect(page.get_by_text("2 testa, od toga 1 vidljiv")).to_be_visible()
    page.get_by_role("button", name="Otvori za učenike").click()
    page.wait_for_url(lambda url: "/edit/" not in url)  # the save went through

    expect(page.get_by_role("heading", name=title)).to_be_visible()
    expect(page.get_by_text("Otvoren", exact=True).first).to_be_visible()
    page.close()


def test_a_step_works_with_javascript_off(browser: Browser, base_url: str) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    title = f"Bez skripte {time.monotonic_ns()}"

    page.goto(f"{base_url}/teacher/class/{SEEDED_CLASS_ID}/assignments/new")
    fill_step_one(page, title)
    page.get_by_role("button", name="Dalje: Rešenje i testovi").click()
    page.wait_for_url(re.compile(r"/edit/resenje$"))
    page.fill("#ref", "print(1)")
    page.fill("#case-0-name", "prvi")
    page.fill("#case-0-expected", "1")
    go_to_settings(page)
    page.fill("#vreme", "3000")
    page.get_by_role("button", name="Ostavi zatvoren").click()
    page.wait_for_url(lambda url: "/edit/" not in url)  # the save went through

    expect(page.get_by_role("heading", name=title)).to_be_visible()
    expect(page.get_by_text("Zatvoren", exact=True).first).to_be_visible()
    context.close()


def test_a_field_error_stays_on_its_step(browser: Browser, base_url: str) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    create_assignment(page, base_url, SEEDED_CLASS_ID, f"Greške {time.monotonic_ns()}")
    match = re.search(r"/teacher/assignment/(\d+)", page.url)
    assert match is not None
    page.goto(f"{base_url}/teacher/assignment/{match.group(1)}/edit/podesavanja")

    page.fill("#vreme", "1")
    page.get_by_role("button", name="Ostavi zatvoren").click()

    expect(page.locator("#err-t")).to_contain_text("Zadatak nije sačuvan")
    expect(page.locator("[aria-current=step]")).to_contain_text("3. Podešavanja")
    page.close()
