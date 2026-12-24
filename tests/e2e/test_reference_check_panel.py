"""FR-82: the teacher's assignment page shows the reference check on its own.

Firefox here blocks meta refresh, so only the htmx polling can bring the result in.
The test makes its own assignment, so it shares no rows with the other browser tests.
"""

from pathlib import Path

import psycopg
import pytest
from playwright.sync_api import Browser, expect

from e2e.conftest import (
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    RunningWorker,
    login,
)
from hintrun.reference_checks import queue_reference_check

pytestmark = pytest.mark.e2e

REFERENCE_SOLUTION = (
    Path(__file__).resolve().parents[2] / "docs/examples/assignment_sum/solution.py"
)
RESULT_TIMEOUT_MS = 30_000


def _own_assignment(conn: psycopg.Connection) -> int:
    row = conn.execute(
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb, open, reference_solution) "
        "SELECT class_id, 'Provera rešenja 066', description, test_file, "
        "time_limit_ms, memory_limit_mb, FALSE, %s FROM assignments "
        "WHERE title = 'Zbir brojeva' ORDER BY id LIMIT 1 RETURNING id",
        (REFERENCE_SOLUTION.read_text(),),
    ).fetchone()
    assert row is not None
    queue_reference_check(conn, row[0])
    return int(row[0])


def test_the_panel_goes_from_waiting_to_the_result_without_a_reload(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)

    with worker.paused():
        with psycopg.connect(e2e_db) as conn:
            assignment_id = _own_assignment(conn)
        page.goto(f"{base_url}/teacher/assignment/{assignment_id}/tekst")
        # Waiting first, or this test would pass without any refresh.
        panel = page.locator("#provera-resenja")
        expect(panel).to_contain_text("U redu čeka")

    # From here the test only watches: no reload, no navigation of its own.
    expect(panel).to_contain_text("Rešenje prolazi", timeout=RESULT_TIMEOUT_MS)
    expect(page.locator("#provera-resenja[hx-get]")).to_have_count(0)
