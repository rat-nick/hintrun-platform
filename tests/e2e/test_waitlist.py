"""FR-95 (ticket 110): a visitor joins the waitlist from the landing page in a browser."""

import uuid

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import WAITLIST_HOLDER_NAME

pytestmark = pytest.mark.e2e


def fill_form(page: Page, email: str) -> None:
    form = page.locator("#lista-cekanja form")
    form.get_by_label("E-pošta").fill(email)
    form.get_by_label("Ime i prezime").fill("Ana Primer")
    form.get_by_label("Škola ili fakultet").fill("Gimnazija Primer")
    form.get_by_label("Uloga").select_option("teacher")
    form.get_by_label("Poruka").fill("Imamo dva razreda.")
    form.get_by_role("checkbox").check()


def test_a_visitor_signs_up_and_is_thanked(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    # One address per run and browser: other tests never see this row.
    email = f"ana-{uuid.uuid4().hex[:8]}@skola.example"
    page = browser.new_context(java_script_enabled=False).new_page()
    page.goto(base_url + "/")

    fill_form(page, email)
    page.get_by_role("button", name="Prijavite se na listu čekanja").click()

    page.wait_for_url("**/?prijava=ok#lista-cekanja")
    expect(page.get_by_role("status")).to_contain_text("Hvala, prijava je primljena.")
    expect(page.locator("#lista-cekanja form")).to_have_count(0)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT name, role, language FROM waitlist_entries WHERE email = %s",
            (email,),
        ).fetchone()
    assert row == ("Ana Primer", "teacher", "sr")


def test_a_wrong_email_comes_back_with_the_typed_values(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_context(java_script_enabled=False).new_page()
    page.goto(base_url + "/")

    # The browser accepts "ana@skola"; the server wants a dot after the @.
    fill_form(page, "ana@skola")
    page.get_by_role("button", name="Prijavite se na listu čekanja").click()

    expect(page.get_by_role("alert")).to_contain_text("Prijava nije sačuvana")
    email = page.get_by_label("E-pošta")
    expect(email).to_have_value("ana@skola")
    expect(email).to_have_attribute("aria-invalid", "true")
    expect(page.get_by_label("Ime i prezime")).to_have_value("Ana Primer")
    expect(page.get_by_label("Uloga")).to_have_value("teacher")
    expect(page.locator("#lista-cekanja")).to_be_in_viewport()


def test_the_consent_links_to_the_notice(browser: Browser, base_url: str) -> None:
    page = browser.new_context(java_script_enabled=False).new_page()
    page.goto(base_url + "/")

    page.get_by_role("link", name="obaveštenju o privatnosti").click()

    page.wait_for_url("**/privatnost")
    expect(page.get_by_role("heading", level=1)).to_have_text(
        "Obaveštenje o privatnosti"
    )
    expect(page.locator("main")).to_contain_text(WAITLIST_HOLDER_NAME)
