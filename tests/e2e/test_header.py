"""FR-100 (ticket 130) in the browser: the compact header, its tooltips and the Tema menu."""

import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, Student, login

pytestmark = pytest.mark.e2e


def test_icon_buttons_are_44_px_and_the_tooltip_follows_keyboard_focus(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/dashboard")

    header = page.locator("header.hr-header")
    assert header.bounding_box()["height"] >= 56  # type: ignore[index]
    for name in ("Odjavi se", "Tema: Kao na uređaju"):
        box = header.get_by_role("button", name=name).bounding_box()
        assert box is not None and box["width"] == 44 and box["height"] == 44, name

    logout = header.get_by_role("button", name="Odjavi se")
    opacity = "getComputedStyle(el, '::after').opacity"
    assert page.evaluate(f"(el) => {opacity}", logout.element_handle()) == "0"
    logout.focus()  # keyboard focus (focus-visible) shows it at once
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    page.wait_for_function(
        f"(el) => {opacity} === '1'", arg=logout.element_handle(), timeout=1000
    )
    page.close()


def test_the_tema_menu_by_keyboard_survives_a_reload(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = browser.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/dashboard")
    html = page.locator("html")
    button = page.locator("button[aria-haspopup=menu]")

    expect(html).not_to_have_attribute("data-theme", "dark")
    button.focus()
    page.keyboard.press("Enter")
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_role("menuitemradio")).to_have_count(3)
    page.keyboard.press("ArrowDown")  # Svetla
    page.keyboard.press("ArrowDown")  # Tamna
    page.keyboard.press("Enter")
    expect(html).to_have_attribute("data-theme", "dark")
    expect(page.locator("meta[name=color-scheme]")).to_have_attribute("content", "dark")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(button).to_be_focused()

    page.wait_for_timeout(300)  # the save runs in the background
    page.reload()
    expect(html).to_have_attribute("data-theme", "dark")

    button.click()
    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")
    button.click()
    page.mouse.click(5, 300)
    expect(button).to_have_attribute("aria-expanded", "false")

    # Back to "Kao na uređaju": no data-theme at all.
    button.click()
    page.get_by_role("menuitemradio", name="Kao na uređaju").click()
    expect(html).not_to_have_attribute("data-theme", "dark")
    expect(html).not_to_have_attribute("data-theme", "light")
    page.wait_for_timeout(300)
    page.close()


def test_without_javascript_tema_is_a_link_to_moj_nalog_and_logout_works(
    browser: Browser, base_url: str, student: Student
) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/dashboard")

    link = page.get_by_role("link", name="Tema")
    expect(link).to_have_attribute("href", "/account")
    expect(page.locator("button[aria-haspopup=menu]")).to_be_hidden()
    page.get_by_role("button", name="Odjavi se").click()
    expect(page.get_by_role("button", name="Prijavi se")).to_be_visible()
    context.close()


def test_no_sideways_scroll_at_360_px_and_the_name_hides(
    browser: Browser, base_url: str, student: Student
) -> None:
    context = browser.new_context(viewport={"width": 360, "height": 780})
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/dashboard")

    assert page.evaluate("document.documentElement.scrollWidth <= 360")
    expect(page.locator(".hr-header__name")).to_be_hidden()
    nav = page.locator(".hr-header__nav").bounding_box()
    brand = page.locator(".hr-header__brand").bounding_box()
    assert nav is not None and brand is not None and nav["y"] > brand["y"]
    context.close()


@pytest.mark.parametrize("who", ["teacher", "anon"])
def test_teacher_and_signed_out_header_has_no_sideways_scroll_at_360_px(
    browser: Browser, base_url: str, who: str
) -> None:
    context = browser.new_context(viewport={"width": 360, "height": 780})
    page = context.new_page()
    if who == "teacher":
        login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    else:
        page.goto(f"{base_url}/no-such-page")
    assert page.evaluate("document.documentElement.scrollWidth <= 360")
    expect(page.locator(".hr-header__brand")).to_be_visible()
    context.close()
