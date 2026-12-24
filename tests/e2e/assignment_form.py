"""Writing an assignment through the three steps (FR-114), for the browser tests that
only need an assignment to exist."""

import re
import time
from collections.abc import Sequence

from playwright.sync_api import Page, expect

from e2e.conftest import fill_editor

# One test: name, input, expected output, hidden.
Case = tuple[str, str, str, bool]
ONE_CASE: tuple[Case, ...] = (("prvi", "", "1", False),)


def fill_step_one(
    page: Page,
    title: str,
    description: str = "Ispiši 1.",
    lesson_date: str = "",
) -> None:
    page.fill("#naslov", title)
    page.fill("#opis", description)
    if lesson_date:
        page.get_by_label("Datum časa").fill(lesson_date)


def fill_cases(page: Page, cases: Sequence[Case], solution: str = "") -> None:
    """Step 2: the solution and the rows (the form starts with blank ones)."""
    if solution:
        fill_editor(page, "#ref", solution)
    for index, (name, case_input, expected, hidden) in enumerate(cases):
        fill_case(page, index, name, case_input, expected, hidden)


def fill_case(
    page: Page,
    index: int,
    name: str,
    case_input: str,
    expected: str,
    hidden: bool,
    add_test: str = "Dodaj test",
) -> None:
    # Step 2 is the page, not still the answer of the button that led here (a swap).
    page.locator("#ref").wait_for(state="attached")
    if page.locator(f"#case-{index}-name").count() == 0:
        page.get_by_role("button", name=add_test).click()
    page.fill(f"#case-{index}-name", name)
    page.fill(f"#case-{index}-input", case_input)
    page.fill(f"#case-{index}-expected", expected)
    if hidden:
        page.locator(f'[name="case-{index}-hidden"]').check()


def start_assignment(
    page: Page,
    base_url: str,
    class_id: int,
    title: str,
    *,
    description: str = "Ispiši 1.",
    kind: str = "stdin",
    lesson_date: str = "",
) -> int:
    """Step 1, the first save: ends on step 2 of the new (closed) assignment. Returns
    its id."""
    page.goto(f"{base_url}/teacher/class/{class_id}/assignments/new")
    fill_step_one(page, title, description, lesson_date)
    if kind == "http":
        page.locator('input[name="kind"][value="http"]').check()
    page.get_by_role("button", name="Dalje: Rešenje i testovi").click()
    page.wait_for_url(re.compile(r"/edit/resenje$"))
    match = re.search(r"/teacher/assignment/(\d+)/edit", page.url)
    assert match is not None
    return int(match.group(1))


def go_to_settings(page: Page, button: str = "Dalje: Podešavanja") -> None:
    """Step 2 to step 3: one press, which the page must not lose (ticket 185)."""
    page.get_by_role("button", name=button).click()
    page.wait_for_url(re.compile(r"/edit/podesavanja$"))


def create_assignment(
    page: Page,
    base_url: str,
    class_id: int,
    title: str | None = None,
    *,
    cases: Sequence[Case] = ONE_CASE,
    solution: str = "",
    lesson_date: str = "",
    finish: str = "done",
) -> int:
    """Go through step 1, 2 and 3 and end on the assignment page. `finish` is the step 3
    button: "open" ("Otvori za učenike") or "done" ("Ostavi zatvoren"). Returns the id."""
    title = (
        title or f"Zadatak {time.monotonic_ns()}"
    )  # its own row, shared with no test
    assignment_id = start_assignment(
        page, base_url, class_id, title, lesson_date=lesson_date
    )
    fill_cases(page, cases, solution)
    go_to_settings(page)
    label = "Otvori za učenike" if finish == "open" else "Ostavi zatvoren"
    page.get_by_role("button", name=label).click()
    page.wait_for_url(lambda url: "/edit/" not in url)  # the save went through
    expect(page.get_by_role("heading", name=title)).to_be_visible()
    return assignment_id
