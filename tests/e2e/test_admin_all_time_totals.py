"""FR-67: the admin dashboard shows all-time totals of real use."""

from collections.abc import Iterator

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, login

pytestmark = pytest.mark.e2e


@pytest.fixture
def seeded_teacher_is_admin(e2e_db: str) -> Iterator[None]:
    """The seeded teacher is an admin for the test (the database is shared)."""
    with psycopg.connect(e2e_db, autocommit=True) as conn:
        try:
            conn.execute(
                "UPDATE teachers SET is_admin = TRUE WHERE email = %s",
                (TEACHER_EMAIL,),
            )
            yield
        finally:
            conn.execute(
                "UPDATE teachers SET is_admin = FALSE WHERE email = %s",
                (TEACHER_EMAIL,),
            )


@pytest.mark.usefixtures("seeded_teacher_is_admin")
def test_admin_sees_the_all_time_totals(browser: Browser, base_url: str) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/admin/statistika")

    section = page.locator("#od-pocetka")
    expect(section.get_by_role("heading", name="Od početka rada")).to_be_visible()
    expect(section).to_contain_text("Učenika koji su predali")
    expect(section).to_contain_text("Blokirano proverom")
