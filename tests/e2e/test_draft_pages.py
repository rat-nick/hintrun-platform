"""FR-90 (ticket 099) in the browser: a teacher asks for a draft from the class page,
watches it go from waiting to done without a reload (Firefox here blocks meta refresh,
so only the htmx polling can bring the result in), opens it in the assignment form and
saves it. The assignment exists only after that save.

The worker runs the stub agent (conftest's service_env), which answers with a fixed example. The
test makes its own class, so it shares no rows with the other browser tests.
"""

import re
import time
import uuid

import psycopg
import pytest
from playwright.sync_api import Browser, expect
from psycopg.types.json import Jsonb

from e2e.conftest import (
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    RunningWorker,
    login,
)
from hintrun.cli import generate_class_code

pytestmark = pytest.mark.e2e

RESULT_TIMEOUT_MS = 30_000
STUB_TITLE = "Zbir dva broja"
STUB_WEB_TITLE = "Spisak stavki"


def wait_until_no_draft_runs(conn: psycopg.Connection) -> None:
    """The tests share the seeded teacher and her drafts run one at a time: an earlier test that
    ended while its draft was still queued would leave the next one a disabled button."""
    deadline = time.monotonic() + RESULT_TIMEOUT_MS / 1000
    while time.monotonic() < deadline:
        row = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM assignment_drafts d JOIN teachers t "
            "ON t.id = d.teacher_id WHERE t.email = %s "
            "AND d.status IN ('queued', 'running'))",
            (TEACHER_EMAIL,),
        ).fetchone()
        if row is not None and not row[0]:
            return
        time.sleep(0.2)
    pytest.fail("a draft of an earlier test is still queued or running")


def seed_class(e2e_db: str, languages: list[str] | None = None) -> int:
    with psycopg.connect(e2e_db, autocommit=True) as waiting:
        wait_until_no_draft_runs(waiting)
    with psycopg.connect(e2e_db) as conn:
        teacher = conn.execute(
            "SELECT id FROM teachers WHERE email = %s", (TEACHER_EMAIL,)
        ).fetchone()
        assert teacher is not None
        row = conn.execute(
            "INSERT INTO classes (class_code, name, teacher_id, languages) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (generate_class_code(), "Draft class 099", teacher[0], languages or []),
        ).fetchone()
        assert row is not None
        conn.commit()
        return int(row[0])


def assignment_count(e2e_db: str, class_id: int) -> int:
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM assignments WHERE class_id = %s", (class_id,)
        ).fetchone()
        assert row is not None
        return int(row[0])


def test_a_teacher_asks_for_a_draft_and_turns_it_into_an_assignment(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    class_id = seed_class(e2e_db)
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{class_id}/zadaci")
    page.get_by_role("link", name="Nacrt zadatka").first.click()
    page.get_by_label("Tema zadatka").fill("Zbir dva broja, bez petlji.")
    expect(page.locator("#tema-help")).to_contain_text("Ne pišite imena učenika")

    with worker.paused():
        page.get_by_role("button", name="Zatraži nacrt").click()
        # Waiting first, or this test would pass without any refresh.
        expect(page.get_by_text("Zbir dva broja, bez petlji.")).to_be_visible()
        expect(page.locator("#nacrt[hx-get]")).to_have_count(1)
        expect(page.get_by_text("U redu čeka")).to_be_visible()

    # From here the test only watches: no reload, no navigation of its own.
    expect(page.get_by_role("heading", name=STUB_TITLE)).to_be_visible(
        timeout=RESULT_TIMEOUT_MS
    )
    expect(page.locator("#nacrt[hx-get]")).to_have_count(0)
    # Verified or not, in words.
    expect(
        page.get_by_text("Nije proveren").or_(page.get_by_text("Proveren"))
    ).to_be_visible()
    page.get_by_text("Šta je agent radio").click()
    expect(page.get_by_text("run_cases")).to_be_visible()
    assert assignment_count(e2e_db, class_id) == 0

    page.get_by_role("button", name="Napravi zadatak iz nacrta").click()
    expect(page.get_by_label("Naslov")).to_have_value(STUB_TITLE)
    assert assignment_count(e2e_db, class_id) == 1  # made, and closed

    page.get_by_role("button", name="Dalje: Rešenje i testovi").click()
    page.get_by_role("button", name="Dalje: Podešavanja").click()
    page.get_by_role("button", name="Ostavi zatvoren").click()
    page.wait_for_url(lambda url: "/edit/" not in url)  # the save went through
    expect(page.get_by_role("heading", name=STUB_TITLE).first).to_be_visible()
    assert assignment_count(e2e_db, class_id) == 1


def test_a_teacher_chooses_c_and_the_draft_is_queued_as_c(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    class_id = seed_class(e2e_db, ["python", "c"])
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{class_id}/drafts/new")

    page.get_by_label("Tema zadatka").fill("Zbir dva broja u jeziku C.")
    page.get_by_label("Jezik rešenja").select_option("c")
    with worker.paused():
        page.get_by_role("button", name="Zatraži nacrt").click()
        expect(page.get_by_text("U redu čeka")).to_be_visible()
        with psycopg.connect(e2e_db) as conn:
            row = conn.execute(
                "SELECT language FROM assignment_drafts WHERE topic = %s",
                ("Zbir dva broja u jeziku C.",),
            ).fetchone()
        assert row is not None and row[0] == "c"
    expect(page.get_by_role("heading", name="Rešenje")).to_contain_text(
        "C", timeout=RESULT_TIMEOUT_MS
    )


def test_a_teacher_asks_for_a_flask_draft_and_opens_a_web_draft(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    class_id = seed_class(e2e_db, ["python", "flask"])
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{class_id}/drafts/new")

    expect(page.locator("optgroup")).to_have_count(2)
    page.get_by_label("Tema zadatka").fill("Spisak stavki iz baze.")
    page.get_by_label("Jezik rešenja").select_option("flask")
    with worker.paused():
        page.get_by_role("button", name="Zatraži nacrt").click()
        expect(page.get_by_text("U redu čeka")).to_be_visible()
        with psycopg.connect(e2e_db) as conn:
            row = conn.execute(
                "SELECT language FROM assignment_drafts WHERE topic = %s",
                ("Spisak stavki iz baze.",),
            ).fetchone()
        assert row is not None and row[0] == "flask"

    # The stub agent's web draft goes through the job's final check in the Flask image.
    # Waiting for it also leaves the teacher with no draft in the queue, which would
    # disable the request button in the next browser's run of this test.
    expect(page.get_by_role("heading", name=STUB_WEB_TITLE)).to_be_visible(
        timeout=RESULT_TIMEOUT_MS
    )
    page.locator("summary", has_text="items").click()
    expect(page.get_by_text("GET /api/items")).to_be_visible()
    expect(page.get_by_role("heading", name="Baza podataka")).to_be_visible()

    page.get_by_role("button", name="Napravi zadatak iz nacrta").click()
    expect(page.get_by_label("Naslov")).to_have_value(STUB_WEB_TITLE)
    page.get_by_role("button", name="Dalje: Rešenje i testovi").click()
    expect(page.locator("[name=database_sql]")).to_have_value(
        re.compile("CREATE TABLE items")
    )
    expect(page.locator("[name=cases_yaml]")).to_have_value(
        re.compile("path: /api/items")
    )
    assert assignment_count(e2e_db, class_id) == 1


def test_a_teacher_asks_for_a_story_with_banned_names_and_the_draft_shows_both(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    """FR-98 (ticket 123): the two choices go from the form to the draft's page."""
    class_id = seed_class(e2e_db)
    topic = f"Najveći broj u nizu, {uuid.uuid4().hex[:8]}."
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.goto(f"{base_url}/teacher/class/{class_id}/drafts/new")

    expect(page.get_by_label("Direktno, bez priče")).to_be_checked()
    page.get_by_label("Tema zadatka").fill(topic)
    page.get_by_label("Kroz priču").check()
    page.get_by_label("Zabranjene funkcije i biblioteke").fill("max, sorted\nmax")
    with worker.paused():
        page.get_by_role("button", name="Zatraži nacrt").click()
        expect(page.get_by_text(topic)).to_be_visible()
        expect(page.get_by_text("Formulacija zadatka: kroz priču")).to_be_visible()
        tags = page.locator("code.hr-tag")
        expect(tags).to_have_text(["max", "sorted"])

    # Done, so the teacher has no draft waiting when the next test asks for one.
    expect(page.get_by_role("heading", name=STUB_TITLE)).to_be_visible(
        timeout=RESULT_TIMEOUT_MS
    )
    expect(page.get_by_text("Formulacija zadatka: kroz priču")).to_be_visible()


def test_another_teachers_draft_is_a_404_in_the_browser(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    with psycopg.connect(e2e_db) as conn:
        other = conn.execute(
            "INSERT INTO teachers (email, name, password_hash) "
            "VALUES (%s, 'Other', 'x') RETURNING id",
            (f"draft-other-{uuid.uuid4().hex[:8]}@example.com",),
        ).fetchone()
        assert other is not None
        draft = conn.execute(
            "INSERT INTO assignment_drafts (teacher_id, topic, language, ui_language) "
            "VALUES (%s, 'tuđa tema', 'python', 'sr') RETURNING id",
            (other[0],),
        ).fetchone()
        assert draft is not None
        conn.commit()
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)

    response = page.goto(f"{base_url}/teacher/draft/{draft[0]}")

    assert response is not None and response.status == 404


BANNED_REFERENCE = (
    "a, b = map(int, input().split())\n"
    "m = max(a, b)\n"
    "\n"
    "xs = sorted([a, b])\n"
    "print(xs[0] + max(xs))\n"
)


def insert_banned_draft(e2e_db: str, class_id: int) -> int:
    """A done, unverified draft as the job stores one whose final check found banned
    names (FR-98, ticket 125): the uses go with the outcome."""
    outcome = {
        "draft": {
            "title": "Zbir dva broja",
            "description_md": "Učitaj dva broja i ispiši zbir. Ne koristi `sorted`.",
            "cases_yaml": 'cases:\n  - name: mali\n    input: "1 2\\n"\n'
            '    expected_output: "3\\n"\n',
            "reference_solution": BANNED_REFERENCE,
            "time_limit_ms": 1000,
            "memory_limit_mb": 64,
        },
        "note": "",
        "prompt_version": "draft-v4+bans",
        "banned": [
            {"name": "max", "lines": [2, 5]},
            {"name": "sorted", "lines": [4]},
        ],
    }
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "INSERT INTO assignment_drafts (teacher_id, topic, language, ui_language, "
            "status, outcome, verified, forbidden, finished_at) "
            "SELECT teacher_id, 'Zbir bez sortiranja', 'python', 'sr', 'done', %s, "
            "false, %s, NOW() FROM classes WHERE id = %s RETURNING id",
            (Jsonb(outcome), ["sorted", "max"], class_id),
        ).fetchone()
        assert row is not None
        conn.commit()
        return int(row[0])


def test_a_draft_whose_reference_uses_a_banned_name_says_which(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    class_id = seed_class(e2e_db)
    draft_id = insert_banned_draft(e2e_db, class_id)
    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)

    page.goto(f"{base_url}/teacher/draft/{draft_id}?kurs={class_id}")

    alert = page.locator(".hr-alert", has_text="Nije proveren")
    expect(alert).to_contain_text(
        "Rešenje koristi zabranjeno: max (redovi 2, 5), sorted (red 4)."
    )
    expect(alert.locator("code")).to_have_text(["max", "sorted"])


def add_step(e2e_db: str, draft_id: int, step_no: int) -> None:
    with psycopg.connect(e2e_db) as conn:
        conn.execute(
            "INSERT INTO draft_steps (draft_id, step_no, kind, name, started_at, "
            "duration_ms, summary) VALUES (%s, %s, 'tool', 'run_cases', NOW(), 900, 'ok')",
            (draft_id, step_no),
        )
        conn.commit()


def test_the_steps_stay_open_while_a_waiting_draft_gets_new_steps(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    class_id = seed_class(e2e_db)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "INSERT INTO assignment_drafts (teacher_id, topic, language, ui_language, "
            "status) SELECT teacher_id, 'Tema za korake', 'python', 'sr', 'running' "
            "FROM classes WHERE id = %s RETURNING id",
            (class_id,),
        ).fetchone()
        assert row is not None
        draft_id = int(row[0])
        conn.commit()
    add_step(e2e_db, draft_id, 1)
    # Paused so the worker does not take the hand-made draft while the page is open.
    with worker.paused():
        try:
            page = browser.new_page()
            login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
            page.goto(f"{base_url}/teacher/draft/{draft_id}")
            summary = page.locator("summary", has_text="Šta je agent radio")
            summary.click()
            expect(page.locator("details[data-steps]")).to_have_attribute("open", "")

            add_step(e2e_db, draft_id, 2)

            expect(summary).to_contain_text("2 koraka", timeout=10_000)
            expect(page.locator("details[data-steps]")).to_have_attribute("open", "")
            expect(page.get_by_role("cell", name="2", exact=True)).to_be_visible()
        finally:
            with psycopg.connect(e2e_db) as conn:
                conn.execute("DELETE FROM assignment_drafts WHERE id = %s", (draft_id,))
                conn.commit()
