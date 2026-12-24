"""FR-91: S-5 and S-6 are one workspace: on the left the tabs "Zadatak" and "Testovi", on the
right the code alone, each region scrolling on its own and the page not at all (tickets
101 and 102). Measured with bounding boxes."""

import re

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import Student, login
from e2e.test_resubmit_from_result import COOLDOWN_MS
from e2e.test_result_split import CLASSROOM, seed_result_page

pytestmark = pytest.mark.e2e

# The compact workspace (ticket 102) shows this many code lines at 1366x768.
MIN_LINES = 23
LAPTOP = {"width": 1366, "height": 768}
RESULT_TAB = re.compile(r"^Rezultat · pokušaj \d+$")
PHONE = {"width": 360, "height": 740}

PAGE_SCROLLS = "() => { const e = document.scrollingElement; return e.scrollHeight > e.clientHeight + 1; }"
REGIONS = """() => {
  const box = (s) => { const r = document.querySelector(s).getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, right: r.right}; };
  return {task: box('.hr-split__task'), code: box('.hr-split__code'), side: box('.hr-split__side')};
}"""
VISIBLE_LINES = """() => {
  const scroller = document.querySelector('.hr-editor__cm .cm-scroller');
  const line = document.querySelector('.hr-editor__cm .cm-line').getBoundingClientRect().height;
  return scroller.clientHeight / line;
}"""


def assignment_of(e2e_db: str, submission_id: int) -> int:
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT assignment_id FROM submissions WHERE id = %s", (submission_id,)
        ).fetchone()
    assert row is not None
    return int(row[0])


def open_url(
    browser: Browser,
    base_url: str,
    student: Student,
    path: str,
    viewport: dict[str, int],
    java_script: bool = True,
) -> Page:
    page = browser.new_context(
        viewport={"width": viewport["width"], "height": viewport["height"]},
        java_script_enabled=java_script,
    ).new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}{path}")
    return page


def inside(page: Page, selector: str) -> None:
    box = page.locator(selector).first.bounding_box()
    size = page.viewport_size
    assert box is not None and size is not None, selector
    assert box["y"] >= 0 and box["y"] + box["height"] <= size["height"], (selector, box)
    assert box["x"] >= 0 and box["x"] + box["width"] <= size["width"], (selector, box)


def check_columns(page: Page, shown: str) -> None:
    """The shown left panel ("task" or "side") is a column of its own, left of the code."""
    regions = page.evaluate(REGIONS)
    left, code = regions[shown], regions["code"]
    assert left["right"] <= code["left"]
    assert left["bottom"] > left["top"]
    tabs = page.locator(".hr-split__tabs").bounding_box()
    assert tabs is not None and tabs["y"] + tabs["height"] <= left["top"] + 1
    assert not page.evaluate(PAGE_SCROLLS)


def selected_tab(page: Page) -> str:
    return page.locator('[role="tab"][aria-selected="true"]').inner_text()


@pytest.mark.parametrize("size", [CLASSROOM, LAPTOP], ids=["1600x780", "1366x768"])
def test_both_pages_fit_their_first_things_in_the_window(
    browser: Browser, base_url: str, student: Student, e2e_db: str, size: dict[str, int]
) -> None:
    submission = seed_result_page(e2e_db, student, tests=4, code_lines=60)
    assignment = assignment_of(e2e_db, submission)

    page = open_url(browser, base_url, student, f"/results/{submission}", size)
    check_columns(page, "side")
    inside(page, ".hr-split__tabs")
    inside(page, ".hr-scorehead")
    inside(page, "button:has-text('Predaj ponovo')")
    code_box = page.locator(".hr-split__code").bounding_box()
    button = page.locator("button:has-text('Predaj ponovo')").bounding_box()
    assert code_box is not None and button is not None
    assert button["y"] + button["height"] <= code_box["y"] + code_box["height"]
    # The hint's first two lines, and the first failing test's row, inside the panel.
    hint = page.locator(".hr-hint__text").bounding_box()
    region = page.locator(".hr-split__side").bounding_box()
    assert hint is not None and region is not None
    assert hint["y"] + 2 * 24 <= region["y"] + region["height"], (hint, region)
    inside(page, ".hr-split__side .hr-tests__row")
    row = page.locator(".hr-split__side .hr-tests__row").first.bounding_box()
    assert row is not None
    assert row["y"] + row["height"] <= region["y"] + region["height"], (row, region)
    assert page.evaluate(VISIBLE_LINES) >= MIN_LINES

    page.goto(f"{base_url}/assignment/{assignment}")
    check_columns(page, "task")
    inside(page, ".hr-split__tabs")
    inside(page, ".hr-split__task h2")
    inside(page, "button:has-text('Predaj rešenje')")
    assert page.evaluate(VISIBLE_LINES) >= MIN_LINES


def test_each_page_opens_its_own_tab(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    done = seed_result_page(e2e_db, student)
    waiting = seed_result_page(e2e_db, student, status="queued")
    assignment = assignment_of(e2e_db, done)
    page = open_url(browser, base_url, student, f"/assignment/{assignment}", CLASSROOM)
    expect(page.locator('[role="tab"][aria-selected="true"]')).to_have_text("Zadatak")
    expect(page.locator(".hr-split__side")).to_be_hidden()
    for path in (f"/results/{done}", f"/results/{waiting}"):
        page.goto(f"{page.url.split('/assignment')[0].split('/results')[0]}{path}")
        expect(page.locator('[role="tab"][aria-selected="true"]')).to_have_text(
            RESULT_TAB
        )
        expect(page.locator(".hr-split__task")).to_be_hidden()


def test_the_tabs_switch_by_mouse_and_keyboard(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    submission = seed_result_page(e2e_db, student)
    page = open_url(browser, base_url, student, f"/results/{submission}", CLASSROOM)
    tab_task = page.get_by_role("tab", name="Zadatak")
    tab_tests = page.get_by_role("tab", name=RESULT_TAB)
    assert page.locator('[role="tablist"]').count() == 1
    assert page.locator('[role="tabpanel"]').count() == 2

    tab_task.click()
    expect(page.locator(".hr-split__task")).to_be_visible()
    expect(page.locator(".hr-split__side")).to_be_hidden()
    check_columns(page, "task")
    # Only the selected tab is in the tab order.
    assert tab_task.get_attribute("tabindex") == "0"
    assert tab_tests.get_attribute("tabindex") == "-1"

    page.keyboard.press("ArrowRight")
    assert RESULT_TAB.match(selected_tab(page))
    expect(tab_tests).to_be_focused()
    expect(page.locator(".hr-split__side")).to_be_visible()
    page.keyboard.press("ArrowRight")  # wraps round
    assert selected_tab(page) == "Zadatak"
    page.keyboard.press("End")
    assert RESULT_TAB.match(selected_tab(page))
    page.keyboard.press("Home")
    assert selected_tab(page) == "Zadatak"
    assert tab_task.get_attribute("aria-controls") == "panel-zadatak"
    assert (
        page.locator("#panel-zadatak").get_attribute("aria-labelledby") == "tab-zadatak"
    )


def test_the_chosen_tab_is_remembered_per_kind_of_page(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    done = seed_result_page(e2e_db, student)
    waiting = seed_result_page(e2e_db, student, status="queued")
    assignment = assignment_of(e2e_db, done)
    page = open_url(browser, base_url, student, f"/assignment/{assignment}", CLASSROOM)
    root = page.url.split("/assignment")[0]
    selected = page.locator('[role="tab"][aria-selected="true"]')
    # Loading a page stores nothing.
    assert page.evaluate("() => Object.keys(localStorage)") == []

    page.get_by_role("tab", name="Testovi").click()
    page.reload()
    expect(selected).to_have_text("Testovi")
    assert page.evaluate("() => localStorage.getItem('hr-tab-write')") == "side"

    # The S-5 choice does not touch S-6, whose tabs open on the result.
    page.goto(f"{root}/results/{done}")
    expect(selected).to_have_text(RESULT_TAB)
    page.get_by_role("tab", name="Zadatak").click()
    page.reload()  # the same attempt keeps the pick
    expect(selected).to_have_text("Zadatak")
    page.goto(f"{root}/results/{waiting}")  # another attempt: no choice, so the result
    expect(selected).to_have_text(RESULT_TAB)
    page.goto(f"{root}/assignment/{assignment}")
    expect(selected).to_have_text("Testovi")
    assert sorted(page.evaluate("() => Object.keys(localStorage)")) == [
        "hr-tab-done",
        "hr-tab-write",
    ]

    # A link into the other tab wins over the stored choice, and is not stored.
    page.goto(f"{root}/results/{done}#testovi-h")
    expect(selected).to_have_text(RESULT_TAB)
    assert page.evaluate("() => localStorage.getItem('hr-tab-done')") == (
        f"task@submission-{done}"
    )


def test_a_new_attempt_opens_its_result_tab_and_going_back_keeps_the_old_pick(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    """FR-121: the tab picked on a result page holds for that attempt only."""
    first = seed_result_page(e2e_db, student)
    page = open_url(browser, base_url, student, f"/results/{first}", CLASSROOM)
    selected = page.locator('[role="tab"][aria-selected="true"]')
    page.get_by_role("tab", name="Zadatak").click()
    page.reload()
    expect(selected).to_have_text("Zadatak")

    page.wait_for_timeout(COOLDOWN_MS)
    page.click("button:has-text('Predaj ponovo')")
    page.wait_for_url(
        lambda url: "/results/" in url and url != f"{base_url}/results/{first}"
    )
    expect(page.locator(".hr-crumbs [aria-current=page]")).to_have_text("Pokušaj 2")
    expect(selected).to_have_text(RESULT_TAB)
    page.go_back()
    expect(page.locator(".hr-crumbs [aria-current=page]")).to_have_text("Pokušaj 1")
    expect(selected).to_have_text("Zadatak")
    page.go_forward()
    expect(page.locator(".hr-crumbs [aria-current=page]")).to_have_text("Pokušaj 2")
    # The page refreshing itself (or a reload) keeps what was picked on this attempt.
    page.get_by_role("tab", name="Zadatak").click()
    page.reload()
    expect(selected).to_have_text("Zadatak")


def test_the_stored_tab_and_position_are_there_before_any_deferred_script(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    """The waiting page reloads itself: the stored tab must not flash. With tabs.js and
    dividers.js blocked, only workspace-early.js has run, and the page already shows the
    chosen panel and the stored column width."""
    submission = seed_result_page(e2e_db, student, status="queued")
    page = open_url(browser, base_url, student, f"/results/{submission}", CLASSROOM)
    page.evaluate(
        f"() => {{ localStorage.setItem('hr-tab-done', 'task@submission-{submission}');"
        " localStorage.setItem('hr-divider-cols', '30'); }"
    )
    page.route(re.compile(r"/static/(tabs|dividers)\.js"), lambda route: route.abort())
    # What the page looked like when the document was parsed, before the load event
    # (workspace-early.js gives the classes up on load if tabs.js never came).
    page.add_init_script(
        "document.addEventListener('DOMContentLoaded', () => { window.__first = {"
        " cls: document.documentElement.className,"
        " side: getComputedStyle(document.querySelector('.hr-split__side')).display,"
        " task: getComputedStyle(document.querySelector('.hr-split__task')).display,"
        " tabs: getComputedStyle(document.querySelector('.hr-split__tabs')).display,"
        " tabsW: document.querySelector('.hr-split__tabs').getBoundingClientRect().width,"
        " codeW: document.querySelector('.hr-split__code').getBoundingClientRect().width }; });"
    )
    page.reload()
    first = page.evaluate("window.__first")
    assert "hr-pre-task" in first["cls"]
    assert (
        first["side"] == "none" and first["task"] != "none" and first["tabs"] != "none"
    )
    share = first["tabsW"] / (first["tabsW"] + first["codeW"])
    assert share == pytest.approx(0.30, abs=0.02)


def test_a_link_into_the_tab_that_is_not_shown_opens_it(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    submission = seed_result_page(e2e_db, student)
    page = open_url(
        browser, base_url, student, f"/results/{submission}#opis-h", CLASSROOM
    )
    expect(page.locator('[role="tab"][aria-selected="true"]')).to_have_text("Zadatak")
    expect(page.locator("#opis-h")).to_be_visible()
    page.evaluate("() => { location.hash = '#testovi-h'; }")
    expect(page.locator('[role="tab"][aria-selected="true"]')).to_have_text(RESULT_TAB)


def test_the_assignment_page_lists_the_visible_tests_without_outcomes(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    submission = seed_result_page(e2e_db, student, tests=3)
    assignment = assignment_of(e2e_db, submission)
    page = open_url(browser, base_url, student, f"/assignment/{assignment}", CLASSROOM)
    page.get_by_role("tab", name="Testovi").click()
    rows = page.locator(".hr-split__side .hr-tests__row")
    assert rows.count() == 3
    assert page.locator(".hr-split__side .hr-tests__row .hr-tag").count() == 0
    rows.first.locator("summary").click()
    expect(rows.first.locator(".hr-io__body").first).to_be_visible()
    # The latest attempt's link stays above the list.
    expect(page.get_by_role("link", name="Otvori rezultat")).to_be_visible()


def test_one_column_under_1200_px(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    submission = seed_result_page(e2e_db, student)
    assignment = assignment_of(e2e_db, submission)

    page = open_url(browser, base_url, student, f"/results/{submission}", PHONE)
    # S-6: results, editor, then the task folded and closed.
    side = page.locator(".hr-split__side").bounding_box()
    code = page.locator(".hr-split__code").bounding_box()
    fold = page.locator(".hr-work__fold")
    assert side is not None and code is not None
    assert side["y"] < code["y"] < fold.bounding_box()["y"]  # type: ignore[index]
    assert fold.get_attribute("open") is None
    expect(page.locator(".hr-split__task")).to_be_hidden()
    expect(page.locator(".hr-split__tabs")).to_be_hidden()
    assert page.locator('[role="tabpanel"]').count() == 0
    assert not page.evaluate("document.scrollingElement.scrollWidth > innerWidth")

    page.goto(f"{base_url}/assignment/{assignment}")
    task = page.locator(".hr-split__task").bounding_box()
    code = page.locator(".hr-split__code").bounding_box()
    side = page.locator(".hr-split__side").bounding_box()
    assert task is not None and code is not None and side is not None
    assert task["y"] < code["y"] < side["y"]
    expect(page.locator(".hr-work__tests")).to_be_hidden()
    assert not page.evaluate("document.scrollingElement.scrollWidth > innerWidth")


def test_without_javascript_both_panels_show_one_above_the_other(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    submission = seed_result_page(e2e_db, student)
    assignment = assignment_of(e2e_db, submission)
    page = open_url(
        browser, base_url, student, f"/results/{submission}", CLASSROOM, False
    )
    expect(page.locator(".hr-split__tabs")).to_be_hidden()
    regions = page.evaluate(REGIONS)
    # S-6: the tests first, the task below, the code in its own column.
    assert regions["side"]["bottom"] <= regions["task"]["top"] + 1
    assert regions["task"]["right"] <= regions["code"]["left"]
    assert regions["task"]["bottom"] > regions["task"]["top"]
    assert not page.evaluate(PAGE_SCROLLS)

    page.goto(f"{base_url}/assignment/{assignment}")
    regions = page.evaluate(REGIONS)
    assert regions["task"]["bottom"] <= regions["side"]["top"] + 1
    assert regions["side"]["right"] <= regions["code"]["left"]
    assert not page.evaluate(PAGE_SCROLLS)
