"""FR-85 (ticket 075) in the browser: a teacher who switches to English creates a class,
imports a roster with one bad row, makes a Python assignment with tests and opens the
submissions, one submission and the hint list, and sees no Serbian text on the way.

The class, the students and the assignment are made here with ASCII names, so any
Serbian word on a page comes from the application and not from the data.
"""

import re
import uuid

import psycopg
import pytest
from playwright.sync_api import Browser, FilePayload, Page, expect

from e2e.assignment_form import fill_case, go_to_settings
from e2e.conftest import TEACHER_EMAIL, TEACHER_PASSWORD, login

pytestmark = pytest.mark.e2e

SERBIAN_MARKS = re.compile(
    r"[čćšžđČĆŠŽĐ]|\b(kurs|zadat|učen|predaj|savet|nastavnik|sačuvaj|pokušaj|"
    r"rešenj|ulaz|izlaz|lozink|nov[aoi])\w*",
    re.IGNORECASE,
)


def assert_english(page: Page) -> None:
    """The page's main content has no Serbian word or letter."""
    page.wait_for_load_state()
    # Code samples (the roster example) and course names (other tests' classes on the
    # same teacher, one named "Predaje ...") are data, not page text.
    text = page.evaluate(
        "() => { const m = document.querySelector('main').cloneNode(true);"
        " m.querySelectorAll('pre, .hr-check__text').forEach(p => p.remove()); return m.innerText; }"
    )
    found = SERBIAN_MARKS.search(text)
    assert found is None, f"Serbian text {found.group(0)!r} on {page.url}"


def csv_upload(rows: list[str]) -> FilePayload:
    body = "username,firstname,lastname,password\n" + "\n".join(rows) + "\n"
    return {"name": "class.csv", "mimeType": "text/csv", "buffer": body.encode()}


def test_a_teacher_works_through_the_class_pages_in_english(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    tag = uuid.uuid4().hex[:8]
    class_name = f"English class {tag}"
    good_user, bad_user = f"en-good-{tag}", f"en-bad-{tag}"

    page = browser.new_page()
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    page.get_by_role("link", name="English", exact=True).click()
    expect(page.get_by_role("button", name="Log out")).to_be_visible()

    page.fill("#naziv", class_name)
    page.get_by_role("button", name="Create class").click()
    expect(page.get_by_role("heading", name=class_name)).to_be_visible()
    class_id = int(re.search(r"/teacher/class/(\d+)", page.url).group(1))  # type: ignore[union-attr]
    assert_english(page)

    # The roster: one bad row is reported in English and nothing is imported.
    page.goto(f"{base_url}/roster/import?class={class_id}")
    assert_english(page)
    page.set_input_files(
        "#csv",
        csv_upload([f"{good_user},Ann,Lee,start-1234", f"{bad_user},Bob,Ray,short"]),
    )
    page.get_by_role("button", name="Next: Preview").click()
    expect(
        page.get_by_text("The password must have at least 8 characters.")
    ).to_be_visible()
    assert_english(page)

    # Ticket 156: the file is uploaded once; its preview has the button that imports it.
    page.get_by_role("link", name="Send a corrected file").click()
    page.set_input_files("#csv", csv_upload([f"{good_user},Ann,Lee,start-1234"]))
    page.get_by_label(class_name).check()
    page.get_by_role("button", name="Next: Preview").click()
    expect(page.get_by_text("Ready, no errors")).to_be_visible()
    assert re.search(r"/roster/import/[0-9a-f-]{36}$", page.url)
    assert_english(page)
    page.get_by_role("button", name=re.compile(r"^Import 1 student")).click()
    expect(page.get_by_text("Imported: 1 new account")).to_be_visible()
    assert_english(page)

    # A Python assignment with two tests.
    page.goto(f"{base_url}/teacher/class/{class_id}/assignments/new")
    assert_english(page)
    page.fill("#naslov", f"Sum {tag}")
    page.fill("#opis", "Add two numbers.")
    page.get_by_role("button", name="Next: Solution and tests").click()
    assert_english(page)
    for index, (name, case_input, expected) in enumerate(
        [("small", "2\n3", "5"), ("large", "10\n20", "30")]
    ):
        fill_case(page, index, name, case_input, expected, False, "Add test")
    go_to_settings(page, "Next: Settings")
    assert_english(page)
    page.get_by_role("button", name="Keep closed").click()
    expect(page.get_by_role("heading", name=f"Sum {tag}")).to_be_visible()
    assignment_id = int(re.search(r"/teacher/assignment/(\d+)", page.url).group(1))  # type: ignore[union-attr]
    assert_english(page)

    # A checked submission with a rejected hint, put in directly: this test is about
    # the teacher's pages, not the worker.
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT id FROM students WHERE username = %s", (good_user,)
        ).fetchone()
        assert row is not None
        submission = conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code, status) "
            "VALUES (%s, %s, 'print(1)', 'done') RETURNING id",
            (assignment_id, row[0]),
        ).fetchone()
        assert submission is not None
        conn.execute(
            "INSERT INTO hints (submission_id, text, target_test, prompt_version, "
            "model, leak_check_passed, leak_check_reason, attempts) "
            "VALUES (%s, 'Hint text', 'small', 'v4', 'm', FALSE, 'code_block', 1)",
            (submission[0],),
        )

    for path in (
        f"/teacher/assignment/{assignment_id}/submissions",
        f"/teacher/submission/{submission[0]}",
        f"/teacher/assignment/{assignment_id}/hints",
        f"/teacher/assignment/{assignment_id}/edit/tekst",
        f"/teacher/assignment/{assignment_id}/edit/resenje",
        f"/teacher/assignment/{assignment_id}/edit/podesavanja",
        f"/teacher/assignment/{assignment_id}/copy",
        f"/teacher/class/{class_id}",
        f"/teacher/class/{class_id}/zadaci",
        f"/teacher/class/{class_id}/ucenici",
        f"/teacher/class/{class_id}/podesavanja",
        f"/teacher/class/{class_id}/student/{row[0]}/password",
    ):
        page.goto(f"{base_url}{path}")
        assert_english(page)
        # Text the page scripts show lives in attributes the main-text check cannot see.
        attributes = page.evaluate(
            "() => [...document.querySelectorAll('[data-exit-text],[data-copied-text],"
            "[data-not-copied-text],[aria-label]:not(.hr-header__account)')].map(e => e.outerHTML.split('>')[0]).join(' ')"
        )
        assert not SERBIAN_MARKS.search(attributes), f"Serbian attribute on {path}"
    page.close()
