"""The roster import in three steps, in a browser (FR-112, ticket 157): the drop zone,
the error filter without scripts, the labelled cards at 360 px, and the page audit."""

import re
import uuid

import pytest
from playwright.sync_api import Browser, FilePayload, Page, expect

from e2e.conftest import SEEDED_CLASS_ID, TEACHER_EMAIL, TEACHER_PASSWORD, login

pytestmark = pytest.mark.e2e


def roster_file(tag: str, bad: bool) -> FilePayload:
    """Four rows; with `bad`, rows at lines 3 and 5 have a short password. Invented."""
    password = "kratka" if bad else "start-Dunja-77"
    lines = [
        f"2526-{tag}-01,Ana,Marković,start-Dunja-77",
        f"2526-{tag}-02,Petar,Gajić,{password}",
        f"2526-{tag}-03,Luka,Jovanović,start-Dunja-77",
        f"2526-{tag}-04,Sara,Đorđević,{password}",
    ]
    body = "username,firstname,lastname,password\n" + "\n".join(lines) + "\n"
    return {"name": "razred-3b.csv", "mimeType": "text/csv", "buffer": body.encode()}


def teacher_page(browser: Browser, base_url: str, javascript: bool = True) -> Page:
    context = browser.new_context(java_script_enabled=javascript)
    page = context.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    return page


def test_a_file_dropped_on_the_zone_is_the_one_that_is_checked(
    browser: Browser, base_url: str
) -> None:
    tag = uuid.uuid4().hex[:6]
    page = teacher_page(browser, base_url)
    page.goto(f"{base_url}/roster/import?class={SEEDED_CLASS_ID}")

    payload = roster_file(tag, bad=False)
    page.evaluate(
        """([name, text]) => {
            const transfer = new DataTransfer();
            transfer.items.add(new File([text], name, {type: 'text/csv'}));
            const zone = document.querySelector('[data-drop]');
            zone.dispatchEvent(new DragEvent('dragover', {dataTransfer: transfer, bubbles: true, cancelable: true}));
            zone.dispatchEvent(new DragEvent('drop', {dataTransfer: transfer, bubbles: true, cancelable: true}));
        }""",
        [payload["name"], payload["buffer"].decode()],
    )

    expect(page.locator("[data-drop-title]")).to_have_text("razred-3b.csv")
    page.get_by_role("button", name="Dalje: Pregled").click()
    expect(page.get_by_text("Spremno, bez grešaka")).to_be_visible()
    assert re.search(r"/roster/import/[0-9a-f-]{36}$", page.url)
    expect(
        page.get_by_role("button", name=re.compile(r"^Uvezi 4 učenika u "))
    ).to_be_visible()
    page.context.close()


def test_the_error_filter_works_without_scripts_and_errors_come_first(
    browser: Browser, base_url: str
) -> None:
    tag = uuid.uuid4().hex[:6]
    page = teacher_page(browser, base_url, javascript=False)
    page.goto(f"{base_url}/roster/import")
    page.set_input_files("#csv", roster_file(tag, bad=True))
    page.get_by_role("button", name="Dalje: Pregled").click()

    expect(
        page.get_by_text("2 reda imaju grešku, zato se još ništa ne uvozi.")
    ).to_be_visible()
    rows = page.locator("tbody tr")
    # "Samo greške" is the starting view: only the two bad rows show, in line order.
    expect(rows.locator(":scope:visible")).to_have_count(2)
    assert rows.first.locator("td").first.inner_text() == "3"

    page.locator("input[value=svi]").check()
    expect(rows.locator(":scope:visible")).to_have_count(4)
    assert [r.locator("td").first.inner_text() for r in rows.all()] == [
        "3",
        "5",
        "2",
        "4",
    ]

    page.locator("input[value=greske]").check()
    expect(rows.locator(":scope:visible")).to_have_count(2)
    assert "kratka" not in page.locator("main").inner_text().replace("prekratka", "")
    page.context.close()


def test_at_360_px_the_rows_are_labelled_cards_without_sideways_scroll(
    browser: Browser, base_url: str
) -> None:
    tag = uuid.uuid4().hex[:6]
    page = teacher_page(browser, base_url)
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(f"{base_url}/roster/import")
    page.set_input_files("#csv", roster_file(tag, bad=True))
    page.get_by_role("button", name="Dalje: Pregled").click()
    page.locator("input[value=svi]").check()

    head = page.locator("thead").bounding_box()
    assert head is not None and head["width"] <= 1  # kept for screen readers only
    first = page.locator("tbody tr").first
    label = (
        first.locator("td")
        .nth(2)
        .evaluate("el => getComputedStyle(el, '::before').content")
    )
    # Chromium resolves attr(); Firefox reports it unresolved. Either way a label shows.
    assert label not in ("none", "normal", '""')
    assert first.locator("td").nth(2).get_attribute("data-label") == "Lozinka"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # Every status is an icon and a word, never colour alone.
    outcome = first.locator("td").last.locator(".hr-outcome")
    expect(outcome.locator(".hr-icon")).to_be_visible()
    expect(outcome).to_contain_text("Greška")
    page.context.close()
