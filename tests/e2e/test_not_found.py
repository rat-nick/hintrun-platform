"""FR-101 (ticket 131) in the browser: the 404 page for a visitor, a student and a
teacher, with its button leading home. Set HINTRUN_404_SCREENS to a folder to also
save screenshots for the ticket's review."""

import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, Student, login

pytestmark = pytest.mark.e2e

SCREENS = os.environ.get("HINTRUN_404_SCREENS")
SIZES = [(1600, 780), (360, 740)]


def shoot(page: Page, name: str) -> None:
    if SCREENS:
        Path(SCREENS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=f"{SCREENS}/{name}.png")


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_visitor_sees_the_page_and_the_button_leads_to_login(
    browser: Browser, base_url: str, size: tuple[int, int], scheme: str
) -> None:
    context = browser.new_context(
        viewport={"width": size[0], "height": size[1]},
        color_scheme=scheme,  # type: ignore[arg-type]
    )
    page = context.new_page()
    response = page.goto(f"{base_url}/nema/ove/stranice")
    assert response is not None and response.status == 404
    expect(page.get_by_role("heading", name="Ova stranica ne postoji")).to_be_visible()
    shoot(page, f"visitor-{scheme}-{size[0]}")
    page.get_by_role("link", name="Na prijavu").click()
    expect(page).to_have_url(f"{base_url}/login")
    context.close()


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_student_sees_the_page_and_the_button_leads_home(
    browser: Browser,
    base_url: str,
    student: Student,
    size: tuple[int, int],
    scheme: str,
) -> None:
    context = browser.new_context(
        viewport={"width": size[0], "height": size[1]},
        color_scheme=scheme,  # type: ignore[arg-type]
    )
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    response = page.goto(f"{base_url}/nema/ove/stranice")
    assert response is not None and response.status == 404
    shoot(page, f"student-{scheme}-{size[0]}")
    page.get_by_role("link", name="Na moje predmete").click()
    # FR-108: a student with one predmet goes from /dashboard straight to its page.
    expect(page).to_have_url(
        re.compile(rf"^{re.escape(base_url)}/(dashboard|class/\d+)$")
    )
    context.close()


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_teacher_sees_the_page_and_the_button_leads_to_classes(
    browser: Browser, base_url: str, size: tuple[int, int], scheme: str
) -> None:
    context = browser.new_context(
        viewport={"width": size[0], "height": size[1]},
        color_scheme=scheme,  # type: ignore[arg-type]
    )
    page = context.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    response = page.goto(f"{base_url}/nema/ove/stranice")
    assert response is not None and response.status == 404
    shoot(page, f"teacher-{scheme}-{size[0]}")
    page.get_by_role("link", name="Na kurseve").click()
    expect(page).to_have_url(f"{base_url}/teacher/")
    context.close()
