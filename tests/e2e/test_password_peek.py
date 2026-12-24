"""FR-86: show and hide a typed password on the login page (ticket 078)."""

import pytest
from playwright.sync_api import Browser, expect

pytestmark = pytest.mark.e2e


def test_the_button_shows_and_hides_the_password(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    page.goto(f"{base_url}/login")
    field = page.locator("input[name=password]")
    button = page.locator("[data-peek]")
    field.fill("tajna-lozinka")

    expect(button).to_have_accessible_name("Prikaži lozinku")
    expect(button).to_have_attribute("aria-pressed", "false")
    box = button.bounding_box()
    assert box is not None and box["width"] >= 44 and box["height"] >= 44

    button.focus()
    page.keyboard.press("Enter")
    expect(field).to_have_attribute("type", "text")
    expect(field).to_have_value("tajna-lozinka")
    expect(button).to_have_accessible_name("Prikaži lozinku")
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(button.locator(".i-eye-off")).to_have_count(1)
    expect(button).to_be_focused()

    button.click()
    expect(field).to_have_attribute("type", "password")
    expect(button).to_have_attribute("aria-pressed", "false")
    expect(button.locator(".i-eye")).to_have_count(1)
    expect(button).to_be_focused()
    page.close()


def test_the_english_page_names_the_button_in_english(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    page.goto(f"{base_url}/language/en?next=/login")
    button = page.locator("[data-peek]")
    expect(button).to_have_accessible_name("Show password")
    button.click()
    expect(button).to_have_accessible_name("Show password")
    expect(button).to_have_attribute("aria-pressed", "true")
    page.close()


def test_sending_the_form_hides_the_password_again(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    page.goto(f"{base_url}/login")
    page.fill("input[name=username]", "nepoznat")
    page.fill("input[name=password]", "tajna-lozinka")
    page.locator("[data-peek]").click()
    seen: list[str] = []
    page.expose_function("report", lambda value: seen.append(value))
    page.evaluate(
        "document.querySelector('form').addEventListener('submit', function (e) {"
        " e.preventDefault(); window.report(document.querySelector('input[name=password]').type); });"
    )
    page.click("button[type=submit]")
    page.wait_for_function("true")
    assert seen == ["password"]
    page.close()


def test_without_javascript_the_button_is_not_shown(
    browser: Browser, base_url: str
) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    page.goto(f"{base_url}/login")
    expect(page.locator("[data-peek]")).to_be_hidden()
    expect(page.locator("input[name=password]")).to_have_attribute("type", "password")
    context.close()
