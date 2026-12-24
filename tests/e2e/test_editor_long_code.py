"""FR-33: the code editor stays usable when the code is longer than its box (ticket 034).

The bug: the line-number column grew with the code and stretched the highlight layer,
so the visible text stopped scrolling while the transparent textarea scrolled on. The
caret drifted away from the text and the end of the code could not be seen.
"""

import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import Student, fill_code

pytestmark = pytest.mark.e2e

ASSIGNMENT_TITLE = "Zbir brojeva"
LINES = 300
# The last line is wider than the box, so the textarea may get a horizontal scrollbar.
LONG_CODE = "\n".join(
    f"x{i} = {i}  # red {i + 1}" + ("  # " + "y" * 200 if i == LINES - 1 else "")
    for i in range(LINES)
)

SCROLLER = """() => {
  const scroller = document.querySelector('.hr-editor__cm .cm-scroller');
  const box = document.querySelector('.hr-editor__cm').getBoundingClientRect();
  const caret = document.querySelector('.cm-cursor');
  const at = caret ? caret.getBoundingClientRect() : null;
  return {
    top: scroller.scrollTop, left: scroller.scrollLeft,
    height: scroller.clientHeight, scroll_height: scroller.scrollHeight,
    box_top: box.top, box_bottom: box.bottom,
    caret_top: at ? at.top : null, caret_bottom: at ? at.bottom : null,
  };
}"""


def open_assignment(browser: Browser, base_url: str, student: Student) -> Page:
    page = browser.new_page(viewport={"width": 1100, "height": 900})
    page.goto(f"{base_url}/login")
    page.fill("input[name=username]", student.username)
    page.fill("input[name=password]", student.password)
    page.click("button[type=submit]")
    page.wait_for_url(lambda url: "/login" not in url)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    page.wait_for_selector(".hr-editor--cm")
    return page


def test_the_caret_stays_in_view_at_the_end_of_long_code(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_assignment(browser, base_url, student)
    fill_code(page, LONG_CODE)
    page.keyboard.press("Control+End")
    page.wait_for_timeout(100)

    state = page.evaluate(SCROLLER)

    # The editor is the size of its box, the code is longer and scrolls inside it.
    assert state["scroll_height"] > state["height"]
    assert state["top"] > 0
    # The caret is on the last line and inside the box: it did not drift away (ticket 034).
    assert state["caret_top"] >= state["box_top"]
    assert state["caret_bottom"] <= state["box_bottom"] + 1
    expect(page.locator(".cm-activeLine")).to_contain_text("y" * 200)
    expect(page.locator(".cm-lineNumbers")).to_contain_text(str(LINES))


def test_scrolling_back_to_the_top_shows_the_first_line(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_assignment(browser, base_url, student)
    fill_code(page, LONG_CODE)
    page.keyboard.press("Control+End")
    page.keyboard.press("Control+Home")
    page.wait_for_timeout(100)

    state = page.evaluate(SCROLLER)

    # The caret's line keeps its padding in view, so the top is not always exactly 0.
    assert state["top"] < 30
    assert state["left"] < 30
    expect(page.locator(".cm-activeLine")).to_contain_text("x0 = 0")
