"""FR-74 and FR-76 in the browser: a teacher makes a web assignment with an uploaded .sql
file, and a student of the seeded Flask class sees its database and downloads it.

The seed (scripts/seed_dev.py) makes the class "1a Flask demo" (Flask only) with the
assignment "Prodavnica (Flask)" (docs/examples/assignment_flask_shop).
"""

import itertools
from pathlib import Path

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect
from web_helpers import seed_student

from e2e.assignment_form import go_to_settings, start_assignment
from e2e.conftest import (
    STUDENT_PASSWORD,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    fill_editor,
    login,
)
from hintrun.db_classes import enroll_student
from hintrun.web_test_form import fields_from_test_file

pytestmark = pytest.mark.e2e

EXAMPLE = Path(__file__).parents[2] / "docs" / "examples" / "assignment_flask_shop"
SHOP = fields_from_test_file((EXAMPLE / "tests.yaml").read_text(encoding="utf-8"))
_usernames = (f"2526-3w-{n:02d}" for n in itertools.count(1))
FLASK_CLASS = "1a Flask demo"


def flask_class_id(e2e_db: str) -> int:
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT id FROM classes WHERE name = %s", (FLASK_CLASS,)
        ).fetchone()
    assert row is not None, "the seed made no Flask class"
    return int(row[0])


def test_a_teacher_creates_a_web_assignment_from_an_uploaded_sql_file(
    browser: Browser, base_url: str, e2e_db: str, tmp_path: Path
) -> None:
    sql_file = tmp_path / "baza.sql"
    sql_file.write_text(SHOP.database, encoding="utf-8")
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(
        page,
        base_url,
        flask_class_id(e2e_db),
        "Prodavnica iz fajla",
        description="Napiši aplikaciju.",
        kind="http",
    )

    expect(page.locator(".hr-editor__cm").first).to_be_visible()
    page.set_input_files("#sql-fajl", str(sql_file))
    fill_editor(page, "#testovi-yaml", SHOP.cases)
    go_to_settings(page)
    expect(page.locator("#vreme")).to_have_value("2000")
    expect(page.locator("#mem")).to_have_value("64")
    page.get_by_role("button", name="Ostavi zatvoren").click()
    page.wait_for_url(lambda url: "/edit/" not in url)  # the save went through

    page.wait_for_url("**/teacher/assignment/*")
    expect(page.get_by_role("heading", name="Prodavnica iz fajla")).to_be_visible()
    # Editing opens both fields filled in, the SQL as it was uploaded.
    page.locator("[data-menu] summary").click()
    page.get_by_role("link", name="Izmeni zadatak").click()
    page.get_by_role("button", name="Dalje: Rešenje i testovi").click()
    expect(page.locator("#sql")).to_have_value(SHOP.database)
    expect(page.locator("#testovi-yaml")).to_contain_text("kljuc i limit")


def test_a_sql_error_is_shown_on_the_form(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    start_assignment(page, base_url, flask_class_id(e2e_db), "Pokvaren", kind="http")
    fill_editor(page, "#sql", "CREATE TABL korisnici (id INTEGER);")
    fill_editor(page, "#testovi-yaml", SHOP.cases)

    page.get_by_role("button", name="Dalje: Podešavanja").click()

    expect(page.get_by_role("alert")).to_contain_text("Zadatak nije sačuvan")
    expect(page.locator("#sql-err")).to_contain_text("SQL baze nije prošao proveru")
    expect(page.locator("#sql")).to_have_value("CREATE TABL korisnici (id INTEGER);")


@pytest.fixture
def flask_student_page(
    browser: Browser, base_url: str, e2e_db: str
) -> tuple[Page, int]:
    username = next(_usernames)
    class_id = flask_class_id(e2e_db)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT id FROM assignments WHERE class_id = %s ORDER BY id LIMIT 1",
            (class_id,),
        ).fetchone()
        assert row is not None
        student_id = seed_student(conn, username, STUDENT_PASSWORD)
        enroll_student(conn, student_id, class_id)
    page = browser.new_page()
    login(page, base_url, username, STUDENT_PASSWORD)
    page.goto(f"{base_url}/assignment/{int(row[0])}")
    return page, int(row[0])


def test_a_student_sees_the_database_and_downloads_schema_sql(
    flask_student_page: tuple[Page, int],
) -> None:
    page, _ = flask_student_page

    expect(page.get_by_role("heading", name="Baza podataka")).to_be_visible()
    expect(page.locator("pre.hr-io__body").first).to_contain_text("CREATE TABLE items")
    # One allowed language, a web one: no picker. The example is the first visible case.
    expect(page.locator("select[name=language]")).to_have_count(0)
    expect(page.get_by_role("heading", name="Primer")).to_be_visible()
    with page.expect_download() as download:
        page.get_by_role("link", name="Preuzmi schema.sql").click()
    assert download.value.suggested_filename == "schema.sql"
    saved = Path(download.value.path()).read_text(encoding="utf-8")
    assert saved == SHOP.database
