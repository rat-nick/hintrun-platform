"""FR-99 (ticket 129) in the browser: on a dark device, the three theme settings give
the page (and the code editor) the colours the design system's "Theme" section says."""

from collections.abc import Callable, Iterator

import pytest
from playwright.sync_api import Browser, BrowserContext, Page

from e2e.conftest import Student, login

pytestmark = pytest.mark.e2e

LIGHT_PAGE = "rgb(246, 245, 241)"  # --page, light
DARK_PAGE = "rgb(21, 23, 26)"  # --page, dark
LIGHT_SURFACE = "rgb(255, 255, 255)"  # --surface, light: the editor's background


@pytest.fixture
def new_context(browser: Browser) -> Iterator[Callable[..., BrowserContext]]:
    """Contexts with a given colour scheme, closed even when the test fails."""
    opened: list[BrowserContext] = []

    def make(**options: object) -> BrowserContext:
        context = browser.new_context(**options)  # type: ignore[arg-type]
        opened.append(context)
        return context

    yield make
    for context in opened:
        context.close()


def choose_theme(page: Page, base_url: str, theme: str) -> None:
    """POST to the theme route as a form would, with the token from the current page."""
    token = page.locator("input[name=csrf_token]").first.input_value()
    response = page.context.request.post(
        f"{base_url}/theme",
        form={"theme": theme, "csrf_token": token},
        headers={"HX-Request": "true"},
    )
    assert response.status == 204


def body_background(page: Page) -> str:
    return str(page.evaluate("getComputedStyle(document.body).backgroundColor"))


@pytest.mark.parametrize(
    ("theme", "expected"),
    [("system", DARK_PAGE), ("dark", DARK_PAGE), ("light", LIGHT_PAGE)],
)
def test_each_setting_on_a_dark_device(
    new_context: Callable[..., BrowserContext],
    base_url: str,
    theme: str,
    expected: str,
) -> None:
    context = new_context(color_scheme="dark")
    page = context.new_page()
    page.goto(f"{base_url}/login")
    choose_theme(page, base_url, theme)
    page.reload()
    assert body_background(page) == expected


def test_dark_setting_on_a_light_device(
    new_context: Callable[..., BrowserContext], base_url: str
) -> None:
    context = new_context(color_scheme="light")
    page = context.new_page()
    page.goto(f"{base_url}/login")
    assert body_background(page) == LIGHT_PAGE
    choose_theme(page, base_url, "dark")
    page.reload()
    assert body_background(page) == DARK_PAGE


def test_the_editor_follows_a_light_choice_on_a_dark_device(
    new_context: Callable[..., BrowserContext], base_url: str, student: Student
) -> None:
    context = new_context(color_scheme="dark", viewport={"width": 1100, "height": 800})
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    choose_theme(page, base_url, "light")
    page.get_by_role("link", name="Zbir brojeva").first.click()
    page.wait_for_selector(".hr-editor--cm")
    assert body_background(page) == LIGHT_PAGE
    editor = page.locator(".hr-editor__cm .cm-editor")
    background = editor.evaluate("node => getComputedStyle(node).backgroundColor")
    assert background == LIGHT_SURFACE
