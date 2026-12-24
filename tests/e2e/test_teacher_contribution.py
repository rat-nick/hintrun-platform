"""FR-65: the admin dashboard has a section with the better hints (FR-64) per teacher,
zeros included."""

from collections.abc import Iterator

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, login

pytestmark = pytest.mark.e2e


NEW_TEACHER_NAME = "Nastavnik Bez Saveta"


@pytest.fixture
def teacher_is_admin(e2e_db: str) -> Iterator[None]:
    """The seeded teacher is an admin for this test only. A second teacher who has
    written nothing is added, because the seeded one may already have written a better
    hint in an earlier e2e test (the database is shared)."""
    with psycopg.connect(e2e_db, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO teachers (email, name, password_hash) "
            "VALUES ('bez.saveta@example.com', %s, 'x') ON CONFLICT DO NOTHING",
            (NEW_TEACHER_NAME,),
        )
        conn.execute(
            "UPDATE teachers SET is_admin = TRUE WHERE email = %s", (TEACHER_EMAIL,)
        )
        try:
            yield
        finally:
            conn.execute(
                "UPDATE teachers SET is_admin = FALSE WHERE email = %s",
                (TEACHER_EMAIL,),
            )


@pytest.mark.usefixtures("teacher_is_admin")
def test_admin_sees_the_better_hints_per_teacher(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/admin/nalozi")

    expect(page.get_by_role("heading", name="Bolji saveti nastavnika")).to_be_visible()
    table = page.get_by_role("table", name="Bolji saveti koje su nastavnici napisali")
    expect(table).to_be_visible()
    # A teacher who has written none is listed, with zeros.
    cells = (
        table.get_by_role("row").filter(has_text=NEW_TEACHER_NAME).get_by_role("cell")
    )
    expect(cells).to_have_text(["0", "0", "0"])
