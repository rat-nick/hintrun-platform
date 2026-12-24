"""FR-111: Pregled shows the health tiles and refreshes itself."""

import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import Student, login
from e2e.test_page_audit import audit_page
from e2e.test_result_split import seed_result_page
from hintrun.passwords import hash_password

pytestmark = pytest.mark.e2e

EMAIL = "pregled-admin@example.com"
PASSWORD = "pregled-admin-lozinka"


@pytest.fixture
def pregled_admin(e2e_db: str) -> None:
    """An admin account of its own: no other browser test shares its flag."""
    with psycopg.connect(e2e_db, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO teachers (email, name, password_hash, is_admin) "
            "SELECT %s, 'Admin Pregled', %s, TRUE "
            "WHERE NOT EXISTS (SELECT 1 FROM teachers WHERE email = %s)",
            (EMAIL, hash_password(PASSWORD), EMAIL),
        )


@pytest.mark.usefixtures("pregled_admin")
def test_pregled_shows_three_tiles_and_updates_its_time_by_itself(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    login(page, base_url, EMAIL, PASSWORD)
    page.goto(f"{base_url}/admin/")

    expect(page.locator(".hr-health__tile")).to_have_count(3)
    expect(page.get_by_role("heading", name="Danas")).to_be_visible()
    page.evaluate("() => { window.__same_page = true; }")
    before = page.locator("#pregled-updated").inner_text()

    # The default refresh is 30 s; the time is written by the server, so it differs.
    page.wait_for_function(
        "before => document.querySelector('#pregled-updated').textContent !== before",
        arg=before,
        timeout=45_000,
    )
    assert page.evaluate("() => window.__same_page === true")
    expect(page.locator(".hr-health__tile")).to_have_count(3)
    page.close()


SCREENS = os.environ.get("HINTRUN_155_SCREENS")


@pytest.fixture
def broken_system(e2e_db: str, student: Student) -> Iterator[None]:
    """Fresh hint errors and one old failed check, removed again afterwards."""
    submission = seed_result_page(e2e_db, student)
    with psycopg.connect(e2e_db, autocommit=True) as conn:
        for minutes in (1, 3, 5, 7):
            # hints.submission_id is unique: every error needs a submission of its own.
            conn.execute(
                "WITH s AS (INSERT INTO submissions (assignment_id, student_id, code, "
                "status, finished_at, error_reason) SELECT assignment_id, student_id, "
                "'x', 'done', NOW(), 'broken-run' FROM submissions WHERE id = %(id)s "
                "RETURNING id) "
                "INSERT INTO hints (submission_id, error_reason, prompt_version, "
                "model, leak_check_passed, attempts, created_at) "
                "SELECT id, 'provider_error', 'v', 'm', FALSE, 1, "
                "NOW() - make_interval(mins => %(m)s) FROM s",
                {"id": submission, "m": minutes},
            )
        conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code, status, "
            "error_reason, finished_at) SELECT assignment_id, student_id, 'x', "
            "'failed', 'max attempts reached', NOW() - INTERVAL '2 days' "
            "FROM submissions WHERE id = %s",
            (submission,),
        )
    yield
    with psycopg.connect(e2e_db, autocommit=True) as conn:
        conn.execute(
            "DELETE FROM hints WHERE submission_id IN "
            "(SELECT id FROM submissions WHERE error_reason = 'broken-run')"
        )
        conn.execute(
            "DELETE FROM submissions WHERE error_reason IN "
            "('broken-run', 'max attempts reached')"
        )


@pytest.mark.usefixtures("pregled_admin", "broken_system")
@pytest.mark.parametrize("size", [(1600, 780), (360, 740)])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_problem_banner_comes_before_the_tiles_and_passes_the_audit(
    browser: Browser, base_url: str, size: tuple[int, int], scheme: str
) -> None:
    context = browser.new_context(
        viewport={"width": size[0], "height": size[1]},
        color_scheme=scheme,  # type: ignore[arg-type]
    )
    page = context.new_page()
    login(page, base_url, EMAIL, PASSWORD)
    page.goto(f"{base_url}/admin/")

    banner = page.locator(".hr-alert--error")
    expect(banner).to_contain_text("Saveti ne stižu od")
    expect(banner).to_contain_text("4 puta")
    expect(banner).to_contain_text("Šta da proverite")
    expect(page.locator("#greske-h")).to_be_visible()
    banner_box = banner.bounding_box()
    tiles_box = page.locator(".hr-health").bounding_box()
    assert banner_box is not None and tiles_box is not None
    assert banner_box["y"] < tiles_box["y"]
    assert audit_page(page, f"ADM-problem {size} {scheme}") == []
    if SCREENS:
        Path(SCREENS).mkdir(parents=True, exist_ok=True)
        name = f"ADM-problem-{'dark-' if scheme == 'dark' else ''}{size[0]}.png"
        page.screenshot(path=f"{SCREENS}/{name}", full_page=True)
    context.close()
