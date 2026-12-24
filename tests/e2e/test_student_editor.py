"""FR-91: the students' code box is CodeMirror 6 and behaves much like VS Code (ticket 103).

Each feature is used by keyboard or mouse, in Chromium and Firefox. The textarea behind
the editor stays the form field: what a form sends is the same with and without
JavaScript.
"""

from urllib.parse import parse_qs

import pytest
from playwright.sync_api import Browser, Page, Request, expect

from e2e.conftest import (
    Student,
    code_text,
    design_colour,
    fill_code,
    login,
    token_colour,
)

pytestmark = pytest.mark.e2e

ASSIGNMENT_TITLE = "Zbir brojeva"
CONTENT = ".hr-editor__cm .cm-content"


def open_editor(browser: Browser, base_url: str, student: Student) -> Page:
    page = browser.new_page(viewport={"width": 1100, "height": 800})
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    page.wait_for_selector(".hr-editor--cm")
    return page


def type_in_editor(page: Page, text: str) -> None:
    """Keystrokes, as a student types: Enter, auto-indent and bracket closing apply."""
    page.locator(CONTENT).click()
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.keyboard.type(text)


def test_line_numbers_active_line_and_the_counter(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student)
    type_in_editor(page, "a = 1\nb = 2\nc = 3")

    expect(page.locator(".cm-lineNumbers .cm-gutterElement")).to_contain_text(
        ["1", "2", "3"]
    )
    expect(page.locator(".cm-activeLine")).to_have_text("c = 3")
    page.keyboard.press("ArrowUp")
    expect(page.locator(".cm-activeLine")).to_have_text("b = 2")
    # The old counter is kept; the textarea follows the editor.
    expect(page.locator("[data-count]")).to_contain_text("/")
    assert code_text(page) == "a = 1\nb = 2\nc = 3"
    # The editor does not look like disabled text: it has its own background.
    editor_bg = page.eval_on_selector(
        ".cm-editor", "e => getComputedStyle(e).backgroundColor"
    )
    assert editor_bg == design_colour(page, "--surface")


def test_brackets_indent_comment_and_undo(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student)

    # Closing and stepping over a bracket, auto-indent after a colon.
    type_in_editor(page, "def f(a):\nreturn (a")
    expect(page.locator(".cm-matchingBracket").first).to_be_visible()
    page.keyboard.type(")")
    assert code_text(page) == "def f(a):\n    return (a)"

    # Ctrl+/ toggles a comment, Tab and Shift+Tab indent by 4 spaces.
    page.keyboard.press("Control+/")
    assert code_text(page) == "def f(a):\n    # return (a)"
    page.keyboard.press("Control+/")
    page.keyboard.press("Home")
    page.keyboard.press("Home")
    page.keyboard.press("Shift+Tab")
    assert code_text(page) == "def f(a):\nreturn (a)"
    page.keyboard.press("Tab")
    assert code_text(page) == "def f(a):\n    return (a)"

    # Undo history.
    page.keyboard.press("Control+Z")
    assert code_text(page) == "def f(a):\nreturn (a)"
    # Completion follows the assignment's setting (FR-93): test_editor_completion*.py.


def test_search_replace_several_cursors_and_folding(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student)
    type_in_editor(page, "x = 1\ny = x\ndef f():\nreturn x")

    page.keyboard.press("Control+F")
    expect(page.locator(".cm-search")).to_be_visible()
    page.keyboard.type("x")
    expect(page.locator(".cm-searchMatch").first).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(".cm-search")).to_have_count(0)

    # Ctrl+D selects the next occurrence: typing replaces all of them at once.
    page.locator(CONTENT).click()
    page.keyboard.press("Control+Home")
    page.keyboard.press("Shift+ArrowRight")
    page.keyboard.press("Control+D")
    page.keyboard.press("Control+D")
    page.keyboard.type("z")
    assert code_text(page) == "z = 1\ny = z\ndef f():\n    return z"

    # Alt+click adds a cursor.
    page.keyboard.press("Control+Home")
    page.locator(".cm-line").nth(1).click(
        modifiers=["Alt"], position={"x": 150, "y": 5}
    )
    expect(page.locator(".cm-cursor")).to_have_count(2)

    # A function can be folded, with the gutter's marker and with the keyboard.
    page.locator(".cm-foldGutter span[title='Sklopi red']").click()
    expect(page.locator(".cm-foldPlaceholder")).to_be_visible()
    page.locator(".cm-foldPlaceholder").click()
    expect(page.locator(".cm-foldPlaceholder")).to_have_count(0)
    page.locator(CONTENT).click()
    page.keyboard.press("Control+Home")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Control+Shift+BracketLeft")
    expect(page.locator(".cm-foldPlaceholder")).to_be_visible()


def test_one_tab_from_the_element_before_enters_the_editor(
    browser: Browser, base_url: str, student: Student
) -> None:
    """The editor is one tab stop: the scroller and the content are not two."""
    page = open_editor(browser, base_url, student)
    focused = page.evaluate(
        """() => {
      const stops = [...document.querySelectorAll('a[href], button, input, select, summary, [tabindex]')]
        .filter((e) => e.tabIndex >= 0 && e.getClientRects().length > 0);
      const at = stops.findIndex((e) => e.classList.contains('cm-content'));
      if (at < 1) return false;
      stops[at - 1].focus();
      return true;
    }"""
    )
    assert focused
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.classList.contains('cm-content')")


def test_esc_then_tab_leaves_the_editor_and_tab_alone_does_not(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student)
    type_in_editor(page, "a")
    page.keyboard.press("Tab")
    assert code_text(page) == "a   "
    expect(page.locator(".hr-editor__keys")).not_to_contain_text("Pritisni Tab")

    page.keyboard.press("Escape")
    expect(page.locator(".hr-editor__keys")).to_contain_text("Pritisni Tab da izađeš")
    page.keyboard.press("Tab")
    in_editor = page.evaluate("!!document.activeElement.closest('.cm-editor')")
    assert not in_editor
    assert code_text(page) == "a   "


def test_the_colours_are_the_read_only_views_tokens_in_light_and_dark(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student)
    code = 'def f(a):\n    # note\n    return len("x")\n'
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        fill_code(page, code)
        assert token_colour(page, "def") == design_colour(page, "--code-keyword")
        assert token_colour(page, "f") == design_colour(page, "--code-def")
        assert token_colour(page, "# note") == design_colour(page, "--code-comment")
        assert token_colour(page, "len") == design_colour(page, "--code-builtin")
        assert token_colour(page, '"x"') == design_colour(page, "--code-string")
    assert design_colour(page, "--code-keyword") != token_colour(page, "a")


def form_field(request: Request, name: str) -> str:
    """One field of the request's form, urlencoded or multipart (S-5 has a file field)."""
    body = request.post_data_buffer or b""
    content_type = request.headers.get("content-type", "")
    if not content_type.startswith("multipart/form-data"):
        return parse_qs(body.decode(), keep_blank_values=True)[name][0]
    boundary = content_type.split("boundary=")[1].encode()
    for part in body.split(b"--" + boundary):
        head, _, value = part.partition(b"\r\n\r\n")
        if f'name="{name}"'.encode() in head:
            return value.removesuffix(b"\r\n").decode()
    raise AssertionError(f"no field {name}")


def posted_code(page: Page) -> str:
    """Submit and return the `code` field of the request, which is then refused."""
    sent: list[Request] = []
    page.on("request", lambda r: sent.append(r) if r.method == "POST" else None)
    # Nothing is stored: the request is looked at and dropped (no submit cooldown).
    page.route(
        "**/*",
        lambda route: (
            route.abort() if route.request.method == "POST" else route.continue_()
        ),
    )
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_timeout(500)
    assert sent, "the form was not sent"
    return form_field(sent[-1], "code")


NASTY = "\tx = 1  \r\nprint('š đ ć ž 🙂')\t\r\n\r\n  y = 2  \r\n"


def test_the_submitted_code_is_the_same_with_and_without_javascript(
    browser: Browser, base_url: str, student: Student
) -> None:
    editor_page = open_editor(browser, base_url, student)
    editor_page.locator(CONTENT).click()
    editor_page.keyboard.press("Control+A")
    # A paste, as the code of a school PC's IDLE arrives (its lines end in CRLF).
    editor_page.evaluate(
        """(text) => {
          const data = new DataTransfer();
          data.setData('text/plain', text);
          document.querySelector('.cm-content').dispatchEvent(
            new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
        }""",
        NASTY,
    )
    if not code_text(editor_page):
        # Firefox does not take a synthetic paste's clipboard; a textarea's value never
        # holds CR anyway, so the same text with LF line ends is typed in instead.
        editor_page.keyboard.insert_text(NASTY.replace("\r\n", "\n"))
    with_editor = posted_code(editor_page)

    plain_context = browser.new_context(java_script_enabled=False)
    plain_page = plain_context.new_page()
    plain_page.goto(f"{base_url}/login")
    plain_page.fill("input[name=username]", student.username)
    plain_page.fill("input[name=password]", student.password)
    plain_page.click("button[type=submit]")
    plain_page.wait_for_url(lambda url: "/login" not in url)
    plain_page.goto(f"{base_url}/class/1")
    plain_page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    # Without JavaScript the plain text box works as before.
    expect(plain_page.locator(".hr-editor--cm")).to_have_count(0)
    plain_page.fill("textarea[name=code]", NASTY)
    without_script = posted_code(plain_page)
    plain_context.close()

    assert with_editor == without_script
    assert "\t" in with_editor and "  \r\n" in with_editor and "🙂" in with_editor
    assert with_editor.endswith("\r\n")


def test_a_refused_submit_shows_the_typed_code_in_the_editor(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student)
    # Over the 20000-character limit in few lines: Chromium takes minutes to paste 4000
    # lines into CodeMirror (quadratic), and the line count is not what this is about.
    too_long = ("x = 1" + " " * 95 + "\n") * 250
    fill_code(page, too_long)
    expect(page.locator("[data-count]")).to_have_class("hr-editor__count is-over")

    page.click("button:has-text('Predaj rešenje')")

    expect(page.locator(".hr-field--error")).to_be_visible()
    expect(page.locator(".hr-editor--cm")).to_be_attached()
    assert code_text(page) == too_long
    expect(page.locator(".cm-line").first).to_have_text("x = 1")

    # The error's link and the field's label take the keyboard to the editor, although
    # the textarea behind it is hidden.
    page.locator("a[href='#code']").click()
    expect(page.locator(".hr-editor__cm .cm-content")).to_be_focused()


def test_esc_then_shift_tab_leaves_backwards(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student)
    type_in_editor(page, "    a")
    page.keyboard.press("Escape")
    page.keyboard.press("Shift+Tab")
    assert not page.evaluate("!!document.activeElement.closest('.cm-editor')")
    assert code_text(page) == "    a"
