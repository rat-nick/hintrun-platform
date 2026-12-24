"""FR-91 (ticket 102): the student moves the line between the workspace's two columns by
mouse or keyboard and the browser remembers it. Measured with bounding boxes; one browser
context per test, so every test starts without a stored position."""

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import Student, code_text, fill_code, login
from e2e.test_result_split import CLASSROOM, FIVE_LINES, seed_result_page
from e2e.test_workspace import PHONE, assignment_of, open_url

pytestmark = pytest.mark.e2e

COLS = '[role="separator"][aria-orientation="vertical"]'
SHARE = """() => {
  const t = document.querySelector('.hr-split__tabs').getBoundingClientRect();
  const c = document.querySelector('.hr-split__code').getBoundingClientRect();
  return 100 * t.width / (t.width + c.width);
}"""


def share(page: Page) -> float:
    return float(page.evaluate(SHARE))


def centre(page: Page, selector: str) -> tuple[float, float]:
    box = page.locator(selector).bounding_box()
    assert box is not None, selector
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def drag_to(page: Page, x: float) -> None:
    """Drag the line until the pointer is at `x`, with a stop on the way."""
    start_x, y = centre(page, COLS)
    page.mouse.move(start_x, y)
    page.mouse.down()
    page.mouse.move((start_x + x) / 2, y)
    page.mouse.move(x, y)
    page.mouse.up()


def workspace(
    browser: Browser, base_url: str, student: Student, e2e_db: str, status: str = "done"
) -> tuple[Page, int, int]:
    submission = seed_result_page(e2e_db, student, tests=3, status=status)
    assignment = assignment_of(e2e_db, submission)
    page = open_url(browser, base_url, student, f"/results/{submission}", CLASSROOM)
    expect(page.locator(COLS)).to_be_visible()
    return page, submission, assignment


def test_the_line_moves_by_mouse_and_keeps_a_minimum(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page, _, _ = workspace(browser, base_url, student, e2e_db)
    before = share(page)
    assert before == pytest.approx(45, abs=1)

    x, _ = centre(page, COLS)
    drag_to(page, x + 200)
    assert share(page) > before + 5

    drag_to(page, 5)
    assert share(page) == pytest.approx(20, abs=0.5)
    drag_to(page, 1595)
    assert share(page) == pytest.approx(80, abs=0.5)
    assert not page.evaluate(
        "() => { const e = document.scrollingElement; return e.scrollHeight > e.clientHeight + 1; }"
    )


def test_the_line_is_dragged_by_touch(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    if browser.browser_type.name != "chromium":
        pytest.skip("touch events are dispatched through the Chromium protocol")
    submission = seed_result_page(e2e_db, student)
    context = browser.new_context(
        viewport={"width": CLASSROOM["width"], "height": CLASSROOM["height"]},
        has_touch=True,
    )
    page = context.new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/results/{submission}")
    expect(page.locator(COLS)).to_be_visible()
    before = share(page)
    x, y = centre(page, COLS)
    session = context.new_cdp_session(page)
    for kind, px in (("touchStart", x), ("touchMove", x + 150), ("touchEnd", x + 150)):
        points = [] if kind == "touchEnd" else [{"x": px, "y": y}]
        session.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
    assert share(page) > before + 5
    context.close()


def test_the_keyboard_moves_the_line_and_the_roles_are_right(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page, _, _ = workspace(browser, base_url, student, e2e_db)
    line = page.locator(COLS)
    for name, value in (("aria-valuemin", "20"), ("aria-valuemax", "80")):
        assert line.get_attribute(name) == value
    assert line.get_attribute("tabindex") == "0"
    assert line.get_attribute("aria-label")
    default = share(page)
    assert int(line.get_attribute("aria-valuenow") or 0) == round(default)

    line.focus()
    page.keyboard.press("ArrowRight")
    assert share(page) == pytest.approx(default + 5, abs=0.5)
    assert int(line.get_attribute("aria-valuenow") or 0) == round(default + 5)
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    assert share(page) == pytest.approx(default - 5, abs=0.5)
    page.keyboard.press("Home")
    assert share(page) == pytest.approx(20, abs=0.5)
    page.keyboard.press("End")
    assert share(page) == pytest.approx(80, abs=0.5)
    page.keyboard.press("Enter")
    assert share(page) == pytest.approx(default, abs=0.5)

    # The focus ring is drawn.
    line.focus()
    outline = line.evaluate(
        "e => getComputedStyle(e).outlineStyle + ' ' + getComputedStyle(e).outlineWidth"
    )
    assert outline == "solid 3px"


def test_the_line_has_a_grab_area_of_at_least_24_px(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page, _, _ = workspace(browser, base_url, student, e2e_db)
    box = page.locator(COLS).bounding_box()
    assert box is not None
    y = box["y"] + box["height"] / 2
    left_edge = box["x"]
    hit = "([x, y]) => document.elementFromPoint(x, y)?.getAttribute('role')"
    # The gap is the board's 20 px; the grab area adds 4 px over the code panel's edge.
    assert page.evaluate(hit, [left_edge + 22, y]) == "separator"
    assert page.evaluate(hit, [left_edge + 26, y]) != "separator"
    assert page.evaluate(hit, [left_edge - 2, y]) != "separator"
    assert box["width"] < 24  # the visible gap is not widened


def test_a_click_without_a_drag_stores_nothing(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page, _, _ = workspace(browser, base_url, student, e2e_db)
    x, y = centre(page, COLS)
    page.mouse.click(x, y)
    assert page.evaluate("() => Object.keys(localStorage)") == []


def test_a_double_click_resets_the_line(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page, _, _ = workspace(browser, base_url, student, e2e_db)
    default = share(page)
    x, _ = centre(page, COLS)
    drag_to(page, x + 150)
    assert share(page) > default + 5
    page.locator(COLS).dblclick()
    assert share(page) == pytest.approx(default, abs=0.5)
    page.reload()
    assert share(page) == pytest.approx(default, abs=0.5)


def test_the_position_is_kept_on_reload_and_on_another_page(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page, _, assignment = workspace(browser, base_url, student, e2e_db)
    x, _ = centre(page, COLS)
    drag_to(page, x + 200)
    moved = share(page)

    page.reload()
    expect(page.locator(COLS)).to_be_visible()
    assert share(page) == pytest.approx(moved, abs=0.5)

    root = page.url.split("/results")[0]
    page.goto(f"{root}/assignment/{assignment}")
    assert share(page) == pytest.approx(moved, abs=0.5)

    other = seed_result_page(e2e_db, student)
    page.goto(f"{root}/results/{other}")
    assert share(page) == pytest.approx(moved, abs=0.5)
    assert page.evaluate("() => Object.keys(localStorage)") == ["hr-divider-cols"]


def test_a_stored_value_outside_the_limits_is_ignored(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page, _, _ = workspace(browser, base_url, student, e2e_db)
    default = share(page)
    for bad in ("5", "abc", "30px"):
        page.evaluate("(v) => localStorage.setItem('hr-divider-cols', v)", bad)
        page.reload()
        expect(page.locator(COLS)).to_be_visible()
        assert share(page) == pytest.approx(default, abs=0.5)
    page.evaluate("() => localStorage.setItem('hr-divider-cols', '30')")
    page.reload()
    assert share(page) == pytest.approx(30, abs=0.5)


def test_without_javascript_or_under_1200_px_there_is_no_line(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    submission = seed_result_page(e2e_db, student)
    plain = open_url(
        browser, base_url, student, f"/results/{submission}", CLASSROOM, False
    )
    assert plain.locator('[role="separator"]').count() == 0

    narrow = open_url(browser, base_url, student, f"/results/{submission}", PHONE)
    narrow.evaluate("() => localStorage.setItem('hr-divider-cols', '30')")
    narrow.reload()
    expect(narrow.locator(COLS)).to_be_hidden()
    assert not narrow.evaluate("document.scrollingElement.scrollWidth > innerWidth")


def test_the_line_stays_while_the_waiting_page_polls_and_after_the_result_arrives(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    # "running" with no lease: the e2e worker never claims it, so the test decides
    # when the result arrives (a "queued" one raced the real worker).
    page, submission, _ = workspace(browser, base_url, student, e2e_db, "running")
    expect(page.locator(".hr-wait")).to_be_visible()
    x, _ = centre(page, COLS)
    drag_to(page, x - 150)
    moved = share(page)
    page.wait_for_timeout(2500)  # two polls at least
    assert share(page) == pytest.approx(moved, abs=0.5)

    # The check finishes: the results arrive on the same page.
    with psycopg.connect(e2e_db) as conn:
        conn.execute(
            "INSERT INTO test_results (submission_id, test_name, outcome, output, "
            "duration_ms, hidden) VALUES (%s, 'test 1', 'failed', %s, 5, FALSE)",
            (submission, "wrong\n" + FIVE_LINES),
        )
        conn.execute(
            "UPDATE submissions SET status = 'done' WHERE id = %s", (submission,)
        )
    # The poll reloads the page (HX-Refresh): the line comes back from the browser's memory.
    expect(page.locator(".hr-wait")).to_have_count(0, timeout=15_000)
    expect(page.locator(COLS)).to_be_visible()
    assert share(page) == pytest.approx(moved, abs=0.5)

    # Once the editor is there, a line moved after typing keeps the typed code.
    fill_code(page, "print('moj kod')")
    x, _ = centre(page, COLS)
    drag_to(page, x - 60)
    assert share(page) < moved - 2
    assert code_text(page).strip() == "print('moj kod')"
