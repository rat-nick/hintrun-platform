"""NFR-20 (ticket 187): moving between pages does not load a new document, every page
script works on a page reached by a link, and Back shows current data.

Each test sets a marker on `window` once; it is still there at the end only if no
navigation in between loaded a new document."""

import re
import time

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    RunningWorker,
    Student,
    code_text,
    fill_code,
    login,
)
from e2e.test_ai_checks import make_assignment, open_step_two_when_the_example_passes
from hintrun.test_case_form import CaseRow, to_test_file

pytestmark = pytest.mark.e2e

WIDE = {"viewport": {"width": 1600, "height": 780}}
ASSIGNMENT_TITLE = "Zbir brojeva"
RUN_TIMEOUT_MS = 90_000


def mark(page: Page) -> None:
    page.evaluate("() => { window.__same_document = true; }")


def assert_same_document(page: Page) -> None:
    assert page.evaluate("() => window.__same_document === true"), (
        "a page change loaded a new document"
    )


def student_page(
    browser: Browser, base_url: str, student: Student, **options: object
) -> Page:
    page = browser.new_context(**options).new_page()  # type: ignore[arg-type]
    login(page, base_url, student.username, student.password)
    mark(page)
    return page


def open_assignment_by_links(page: Page) -> None:
    link = page.get_by_role("link", name=ASSIGNMENT_TITLE).first
    if not link.is_visible():
        # A student of one class is taken from Moji predmeti straight to the class.
        page.get_by_label("Glavni meni").get_by_role(
            "link", name="Moji predmeti"
        ).click()
    link.click()
    expect(page.locator(".hr-editor__cm .cm-content")).to_be_visible(timeout=15_000)


def test_login_and_links_never_load_a_new_document(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = browser.new_context(**WIDE).new_page()  # type: ignore[arg-type]
    page.goto(f"{base_url}/login")
    mark(page)
    page.fill("input[name=username]", student.username)
    page.fill("input[name=password]", student.password)
    page.click("button[type=submit]")
    page.wait_for_url(lambda url: "/login" not in url)
    open_assignment_by_links(page)
    expect(page).to_have_title(re.compile(ASSIGNMENT_TITLE))
    assert_same_document(page)
    # The page's body class came with the swap, so the stylesheet draws the workspace.
    expect(page.locator("body")).to_have_class(re.compile("hr-body--split"))
    page.get_by_label("Glavni meni").get_by_role("link", name="Moji predmeti").click()
    expect(page.locator("body")).not_to_have_class(re.compile("hr-body--split"))
    assert_same_document(page)


def test_workspace_scripts_work_on_a_page_reached_by_a_link(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = student_page(
        browser, base_url, student, viewport={"width": 1600, "height": 780}
    )
    open_assignment_by_links(page)
    # tabs.js
    expect(page.locator(".hr-work")).to_have_class(re.compile("hr-work--tabs"))
    page.locator("#tab-testovi").click()
    expect(page.locator("#tab-testovi")).to_have_attribute("aria-selected", "true")
    # dividers.js: the line between the columns is there and moves with the keyboard
    divider = page.locator(".hr-work [role=separator]").first
    expect(divider).to_be_visible()
    before = divider.bounding_box()
    divider.focus()
    page.keyboard.press("ArrowRight")
    after = divider.bounding_box()
    assert before is not None and after is not None and after["x"] != before["x"]
    # the editor bundle
    fill_code(page, "print(1)\n")
    expect(page.locator(".hr-editor__cm .cm-content")).to_contain_text("print(1)")
    assert_same_document(page)


def test_a_draft_typed_before_following_a_link_is_there_after_back(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = student_page(
        browser, base_url, student, viewport={"width": 1600, "height": 780}
    )
    drafts: list[str] = []
    page.on(
        "request",
        lambda r: (
            drafts.append(r.url) if r.method == "POST" and "/draft" in r.url else None
        ),
    )
    # Twice through the page: its scripts run again and must not run twice.
    open_assignment_by_links(page)
    page.get_by_label("Glavni meni").get_by_role("link", name="Moji predmeti").click()
    open_assignment_by_links(page)
    typed = "x = 'NACRT_PRE_LINKA'\n"
    fill_code(page, typed)
    page.get_by_label("Glavni meni").get_by_role("link", name="Moji predmeti").click()
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    assert len(drafts) == 1, drafts  # one save, sent before the link was followed

    page.wait_for_url(lambda url: "/assignment/" not in url)
    page.go_back()
    expect(page.locator(".hr-editor__cm .cm-content")).to_contain_text(
        "NACRT_PRE_LINKA"
    )
    assert code_text(page) == typed
    assert_same_document(page)


def test_back_shows_a_change_made_after_the_page_was_first_drawn(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    page = browser.new_context(**WIDE).new_page()  # type: ignore[arg-type]
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    mark(page)
    title = f"Pre Back {time.monotonic_ns()}"
    with psycopg.connect(e2e_db) as conn:
        conn.execute("UPDATE classes SET name = name WHERE id = %s", (SEEDED_CLASS_ID,))
        row = conn.execute(
            "SELECT name FROM classes WHERE id = %s", (SEEDED_CLASS_ID,)
        ).fetchone()
        assert row is not None
        old_name = str(row[0])
        conn.execute(
            "UPDATE classes SET name = %s WHERE id = %s", (title, SEEDED_CLASS_ID)
        )
        conn.commit()
    try:
        page.locator(f'a[href$="/teacher/class/{SEEDED_CLASS_ID}"]').first.click()
        expect(page.get_by_role("heading", level=1)).to_contain_text(title)
        with psycopg.connect(e2e_db) as conn:
            conn.execute(
                "UPDATE classes SET name = %s WHERE id = %s",
                (old_name, SEEDED_CLASS_ID),
            )
            conn.commit()
        page.wait_for_url("**/teacher/class/*")
        page.go_back()
        expect(page.get_by_role("heading", level=1)).to_have_text("Kursevi")
        page.wait_for_url("**/teacher/")
        page.wait_for_timeout(300)  # htmx is still settling the page it just restored
        page.go_forward()
        page.wait_for_url("**/teacher/class/*")
        # Forward asks the server again: the name changed back.
        expect(page.get_by_role("heading", level=1)).to_contain_text(old_name)
        assert_same_document(page)
    finally:
        with psycopg.connect(e2e_db) as conn:
            conn.execute(
                "UPDATE classes SET name = %s WHERE id = %s",
                (old_name, SEEDED_CLASS_ID),
            )
            conn.commit()


def test_the_result_comes_in_after_a_submit_without_a_new_document(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    page = student_page(
        browser, base_url, student, viewport={"width": 1600, "height": 780}
    )
    open_assignment_by_links(page)
    fill_code(page, "print(sum(map(int, input().split())))\n")
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")
    # result-live.js and the polling run on a page reached by a submitted form.
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=20_000)
    expect(page.locator(".hr-wait")).to_have_count(0)
    assert_same_document(page)


def test_the_theme_follows_the_user_across_boosted_pages_and_back(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = student_page(
        browser,
        base_url,
        student,
        viewport={"width": 1600, "height": 780},
        color_scheme="light",
    )
    page.get_by_role("button", name=re.compile("^Tema")).click()
    with page.expect_response("**/theme") as saved:
        page.get_by_role("menuitemradio", name=re.compile("Tamna")).click()
    assert saved.value.status == 204
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.wait_for_timeout(500)  # the save goes out in the background
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    expect(page.locator(".hr-editor__cm .cm-content")).to_be_visible()
    page.get_by_label("Glavni meni").get_by_role("link", name="Moji predmeti").click()
    expect(page.get_by_role("link", name=ASSIGNMENT_TITLE).first).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    # The menu of the new header works, and a new choice reaches the next page.
    page.get_by_role("button", name=re.compile("^Tema")).click()
    with page.expect_response("**/theme") as saved2:
        page.get_by_role("menuitemradio", name=re.compile("Svetla")).click()
    assert saved2.value.status == 204
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.wait_for_timeout(500)
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    expect(page.locator(".hr-editor__cm .cm-content")).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.wait_for_url("**/assignment/*")
    page.go_back()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    assert_same_document(page)


def test_login_page_scripts_work_when_reached_by_the_header_link(
    browser: Browser, base_url: str
) -> None:
    page = browser.new_context(**WIDE).new_page()  # type: ignore[arg-type]
    page.goto(f"{base_url}/")
    mark(page)
    page.get_by_role("link", name="Prijava").first.click()
    page.wait_for_url("**/login")
    # password.js
    field = page.locator("input[name=password]")
    field.fill("tajna")
    page.locator("[data-peek]").click()
    expect(field).to_have_attribute("type", "text")
    # login-caps.js
    field.focus()
    page.evaluate(
        """() => document.getElementById("pass").dispatchEvent(
            new KeyboardEvent("keydown", {key: "a", modifierCapsLock: true, bubbles: true}))"""
    )
    expect(page.locator("#caps-note")).to_have_text("Uključen je Caps Lock.")
    assert_same_document(page)


def test_a_refused_form_is_drawn_as_the_answer(browser: Browser, base_url: str) -> None:
    page = browser.new_context(**WIDE).new_page()  # type: ignore[arg-type]
    page.goto(f"{base_url}/login")
    mark(page)
    page.fill("input[name=username]", "nije-ucenik")
    page.fill("input[name=password]", "pogresna-lozinka")
    page.click("button[type=submit]")
    expect(page.locator(".hr-alert, [role=alert]").first).to_be_visible()
    assert_same_document(page)


def test_copy_button_works_on_a_page_reached_by_a_link(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    title = f"Kopiranje {time.monotonic_ns()}"
    test_file = to_test_file([CaseRow("primer", False, "a\nb\n", "x")])
    with psycopg.connect(e2e_db) as conn:
        conn.execute(
            "INSERT INTO assignments (class_id, title, description, test_file, "
            "time_limit_ms, memory_limit_mb, open) "
            "SELECT class_id, %s, 'Opis.', %s, time_limit_ms, memory_limit_mb, TRUE "
            "FROM assignments WHERE class_id = %s ORDER BY id LIMIT 1",
            (title, test_file, SEEDED_CLASS_ID),
        )
        conn.commit()
    permissions = (
        ["clipboard-read", "clipboard-write"]
        if browser.browser_type.name == "chromium"
        else []
    )
    page = student_page(
        browser,
        base_url,
        student,
        viewport={"width": 1600, "height": 780},
        permissions=permissions,
    )
    page.get_by_role("link", name=title).first.click()
    button = page.get_by_label("Primer", exact=True).locator("[data-copy]")
    button.click()
    expect(button.locator(".i-check")).to_be_visible()
    assert_same_document(page)


def test_roster_import_drop_zone_works_when_reached_by_a_link(
    browser: Browser, base_url: str, tmp_path: object
) -> None:
    page = browser.new_context(**WIDE).new_page()  # type: ignore[arg-type]
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    mark(page)
    page.get_by_label("Glavni meni").get_by_role("link", name="Uvoz učenika").click()
    page.locator("[data-drop] input[type=file]").set_input_files(
        {"name": "razred-test.csv", "mimeType": "text/csv", "buffer": b"a;b\n"}
    )
    expect(page.locator("[data-drop-title]")).to_have_text("razred-test.csv")
    assert_same_document(page)


def test_teacher_pages_scripts_work_when_reached_by_links(
    browser: Browser, base_url: str, e2e_db: str
) -> None:
    title = f"Linkovi {time.monotonic_ns()}"
    with psycopg.connect(e2e_db) as conn:
        conn.execute(
            "INSERT INTO assignments (class_id, title, description, test_file, "
            "time_limit_ms, memory_limit_mb, open) "
            "SELECT class_id, %s, 'Opis.', test_file, time_limit_ms, memory_limit_mb, TRUE "
            "FROM assignments WHERE class_id = %s ORDER BY id LIMIT 1",
            (title, SEEDED_CLASS_ID),
        )
        conn.commit()
    page = browser.new_context(**WIDE).new_page()  # type: ignore[arg-type]
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    mark(page)
    page.get_by_label("Glavni meni").get_by_role("link", name="Kursevi").click()
    page.locator(f'a[href$="/teacher/class/{SEEDED_CLASS_ID}"]').first.click()
    # napredak-live.js: the clock of the grid's last refresh ticks
    ticking = page.locator("[data-at]").first
    if ticking.count():
        first = ticking.inner_text()
        page.wait_for_timeout(2500)
        assert ticking.inner_text() != first
    page.get_by_role("link", name="Zadaci").first.click()
    page.wait_for_url("**/zadaci*")
    page.get_by_role("link", name=title).first.click()
    # assignment-head.js: the menu opens and Escape closes it
    menu = page.locator("[data-menu]")
    menu.locator("summary").click()
    expect(menu).to_have_attribute("open", "")
    page.keyboard.press("Escape")
    expect(menu).not_to_have_attribute("open", "")
    menu.locator("summary").click()
    page.get_by_role("link", name="Izmeni zadatak").click()
    # form-autosave.js: typing saves by itself
    page.fill("#naslov", f"{title} izmena")
    expect(page.locator("[data-form-note]")).to_contain_text(
        re.compile("Sve izmene su sačuvane"), timeout=10_000
    )
    # Following a link with an unsaved change waits for the save.
    page.fill("#naslov", f"{title} druga izmena")
    page.get_by_label("Glavni meni").get_by_role("link", name="Kursevi").click()
    page.wait_for_url(lambda url: "/edit/" not in url)
    page.go_back()
    expect(page.locator("#naslov")).to_have_value(f"{title} druga izmena")
    assert_same_document(page)


def test_ai_form_scripts_work_on_steps_reached_by_links(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    """check-fix-line.js (Ispraviću rešenje) and tests-review.js (the review table) on
    the solution step, reached by the form's own Dalje button, not by an address."""
    assignment_id = make_assignment(e2e_db, "NESLAGANJE")
    page = browser.new_context(**WIDE).new_page()  # type: ignore[arg-type]
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    open_step_two_when_the_example_passes(page, base_url, assignment_id)
    mark(page)
    # Away and back through the pages' own links, so step 2 is drawn by a swap.
    page.get_by_label("Glavni meni").get_by_role("link", name="Kursevi").click()
    page.wait_for_url("**/teacher/")
    expect(page.get_by_role("heading", level=1)).to_have_text("Kursevi")
    page.locator(f'a[href$="/teacher/class/{SEEDED_CLASS_ID}"]').first.click()
    page.wait_for_url(f"**/teacher/class/{SEEDED_CLASS_ID}")
    page.get_by_role("link", name="Zadaci").first.click()
    page.wait_for_url("**/zadaci*")
    page.locator(f'a[href$="/teacher/assignment/{assignment_id}"]').first.click()
    page.get_by_role("link", name="Izmeni zadatak").or_(
        page.locator("[data-menu] summary")
    ).first.click()
    page.get_by_role("link", name="Izmeni zadatak").click()
    page.get_by_role("button", name=re.compile("^Dalje")).click()
    page.wait_for_url("**/edit/resenje")
    expect(page.locator("#ref")).to_be_attached()
    assert_same_document(page)

    # The answer of the check redraws the page itself (HX-Refresh), so the marker ends here.
    page.get_by_role("button", name="Proveri moje rešenje").click()
    alert = page.get_by_role("alert").filter(has_text="drugo rešenje se ne slaže")
    expect(alert).to_contain_text("se ne slaže na 9 od 9 ulaza", timeout=RUN_TIMEOUT_MS)
    alert.get_by_role("link", name="Ispraviću rešenje").click()
    expect(page.locator(".cm-activeLine.hr-error-line")).to_have_count(1)


def test_the_tests_review_table_counts_after_navigation(
    browser: Browser, base_url: str, worker: RunningWorker, e2e_db: str
) -> None:
    assignment_id = make_assignment(e2e_db, "Pregled")
    page = browser.new_context(**WIDE).new_page()  # type: ignore[arg-type]
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)
    open_step_two_when_the_example_passes(page, base_url, assignment_id)
    mark(page)
    page.get_by_role("button", name="Generiši testove").click()
    expect(
        page.get_by_role("heading", name=re.compile("Pregled predloga"))
    ).to_be_visible(timeout=RUN_TIMEOUT_MS)
    # The review came with a reload (HX-Refresh). Leave by a link and come back with Back:
    # the table is then drawn by a swap and its script must count again.
    page.get_by_label("Glavni meni").get_by_role("link", name="Kursevi").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Kursevi")
    mark(page)
    page.wait_for_url("**/teacher/")
    page.go_back()
    expect(
        page.get_by_role("heading", name=re.compile("Pregled predloga"))
    ).to_be_visible()
    add = page.locator("[data-add-button]")
    before = add.inner_text()
    page.locator("[data-pick]:not([disabled])").first.uncheck()
    expect(add).not_to_have_text(before)
    assert_same_document(page)
