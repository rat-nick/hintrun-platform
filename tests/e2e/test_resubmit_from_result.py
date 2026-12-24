"""FR-72: fix and resubmit from the result page, and typed code survives the page
reloading itself when a hint arrives."""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, Route, expect

from e2e.conftest import RunningWorker, Student, ask_for_hint, fill_code, login

pytestmark = pytest.mark.e2e

REFERENCE_SOLUTION = (
    Path(__file__).resolve().parents[2] / "docs/examples/assignment_sum/solution.py"
)
ASSIGNMENT_TITLE = "Zbir brojeva"
WRONG = "print(1)\n"
RESULT_TIMEOUT_MS = 20_000
# FR-12: the second submit of a student is refused inside the cooldown.
# config.toml submissions.cooldown_s is 10; one second more.
COOLDOWN_MS = 11_000


def failed_result_page(
    browser: Browser, base_url: str, student: Student, worker: RunningWorker
) -> Page:
    """Logged in, a wrong solution submitted, its result page showing the failure."""
    # Stacked (under 1200 px): only there the "Popravi ovo rešenje" link is shown (ticket 054).
    page = browser.new_page(viewport={"width": 1100, "height": 800})
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    fill_code(page, WRONG)
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)
    return page


def test_fix_on_the_result_page_and_submit_a_new_attempt(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    page = failed_result_page(browser, base_url, student, worker)
    first_url = page.url
    editor = page.locator(".hr-editor__cm .cm-content")

    # The code of this attempt is in the editor, with line numbers.
    expect(page.locator("textarea[name=code]")).to_have_value(WRONG.rstrip("\n") + "\n")
    expect(page.locator(".cm-lineNumbers")).to_be_visible()

    # "Popravi ovo rešenje" stays on the page and puts the caret in the editor.
    page.get_by_role("link", name="Popravi ovo rešenje").click()
    expect(editor).to_be_focused()
    assert page.url.split("#")[0] == first_url.split("#")[0]

    page.wait_for_timeout(COOLDOWN_MS)
    fill_code(page, REFERENCE_SOLUTION.read_text())
    page.click("button:has-text('Predaj ponovo')")
    page.wait_for_url(lambda url: "/results/" in url and url != first_url)

    expect(page.locator(".hr-crumbs [aria-current=page]")).to_have_text("Pokušaj 2")
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)
    expect(page.locator(".hr-solved")).to_be_visible()

    # The accepted submit removed the draft: the old attempt shows its own code again.
    page.goto(first_url)
    expect(page.locator("textarea[name=code]")).to_have_value(WRONG)


def test_opening_the_attempt_again_shows_the_unsent_edit_as_the_draft(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    """FR-110: an edit left unsent is the student's draft on the server. Opened again,
    the attempt's editor holds it and says it is the draft, not "kod iz pokušaja N".
    Nothing is kept in the tab's storage (shared PCs)."""
    page = failed_result_page(browser, base_url, student, worker)
    result_url = page.url.split("#")[0]
    fill_code(page, "x = 'NEPREDATA_IZMENA'\n")

    page.get_by_role("link", name="Svi pokušaji").first.click()
    page.get_by_role("link", name="Otvori rezultat").first.click()
    page.wait_for_url(result_url)
    expect(page.locator("textarea[name=code]")).to_have_value(
        "x = 'NEPREDATA_IZMENA'\n"
    )
    expect(page.locator("#code-help")).to_contain_text("Ovde je tvoj nacrt")
    stored = page.evaluate("sessionStorage.length + localStorage.length")
    assert stored == 0, "code was kept in the browser's storage"


def test_a_hint_arrives_in_place_and_the_editor_is_not_touched(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    """Ticket 121: the hint and the test rows update in place. The typed code, the
    cursor and the width of the code pane are as they were, and the page never reloaded."""
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    fill_code(page, WRONG)
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")
    expect(page.locator(".hr-scorehead")).to_be_attached(timeout=RESULT_TIMEOUT_MS)
    typed = "x = 'MOJ_KOD_JOS_NIJE_PREDAT'\n"

    with worker.paused():
        expect(page.locator(".hr-pick").first).to_be_visible()
        ask_for_hint(page)
        expect(page.get_by_text("Savet se piše")).to_be_visible()
        # A marker that a reload would wipe, so the test cannot pass without one.
        page.evaluate("window.__notReloaded = true")
        fill_code(page, typed)
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("ArrowLeft")
        width = page.locator(".hr-split__code").bounding_box()
        selection = page.evaluate(
            "document.querySelector('textarea[name=code]').value.length"
        )

    expect(page.locator(".hr-hint--shown")).to_be_visible(timeout=RESULT_TIMEOUT_MS)
    assert page.evaluate("window.__notReloaded") is True, "the page reloaded"
    expect(page.locator("textarea[name=code]")).to_have_value(typed)
    expect(page.locator(".hr-editor__cm .cm-content")).to_be_focused()
    # The cursor is still two characters before the end (before the closing quote): typing lands there.
    page.keyboard.type("Z")
    assert (
        page.locator("textarea[name=code]").input_value()
        == typed[:-2] + "Z" + typed[-2:]
    )
    assert selection == len(typed)
    assert page.locator(".hr-split__code").bounding_box() == width
    # The "ask about this test" buttons went with the offer to ask.
    expect(page.locator(".hr-pick")).to_have_count(0)
    # The hint lands in a live region that was on the page before it arrived.
    region = page.locator("#hint-area")
    expect(region).to_have_attribute("aria-live", "polite")
    expect(region.locator(".hr-hint--shown")).to_be_visible()


@pytest.mark.parametrize("pick_a_test", [False, True])
def test_typed_code_survives_asking_for_a_hint(
    browser: Browser,
    base_url: str,
    worker: RunningWorker,
    student: Student,
    pick_a_test: bool,
) -> None:
    """FR-72: asking for a hint is a POST and a redirect, a new navigation, yet the
    edits stay in the editor, with the language the student picked."""
    page = failed_result_page(browser, base_url, student, worker)
    typed = "x = 'MOJ_KOD_PRE_SAVETA'\n"

    with worker.paused():
        fill_code(page, typed)
        if pick_a_test:
            page.locator(".hr-tests__row--hidden .hr-pick").click()
        else:
            ask_for_hint(page)
        expect(page.get_by_text("Savet se piše")).to_be_visible()
        expect(page.locator("textarea[name=code]")).to_have_value(typed)

    expect(page.locator(".hr-hint--shown")).to_be_visible(timeout=RESULT_TIMEOUT_MS)
    expect(page.locator("textarea[name=code]")).to_have_value(typed)
    expect(page.locator(".hr-editor__cm .cm-content")).to_contain_text(
        "MOJ_KOD_PRE_SAVETA"
    )


def test_typed_code_survives_rating_a_hint(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    """Ticket 121: rating is not a navigation, so code typed after reading the hint
    is still in the editor, and the page was never reloaded."""
    page = failed_result_page(browser, base_url, student, worker)
    ask_for_hint(page)
    expect(page.locator(".hr-hint--shown")).to_be_visible(timeout=RESULT_TIMEOUT_MS)
    typed = "x = 'KOD_POSLE_SAVETA'\n"
    fill_code(page, typed)
    page.evaluate("window.__notNavigated = true")

    page.get_by_role("button", name="Pomogao je").click()

    expect(page.locator(".hr-rate__done")).to_contain_text("Hvala")
    expect(page.locator("textarea[name=code]")).to_have_value(typed)
    expect(page.locator(".hr-editor__cm .cm-content")).to_contain_text(
        "KOD_POSLE_SAVETA"
    )
    assert page.evaluate("window.__notNavigated") is True, "the page navigated"


def _start_waiting_result(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student, code: str
) -> Page:
    """A wide page showing the waiting box for `code`, the worker frozen by the caller."""
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    fill_code(page, code)
    page.click("button:has-text('Predaj rešenje')")
    page.wait_for_url("**/results/**")
    return page


EDITOR_ATTRS = (
    "e => [...e.attributes].map(a => a.name + '=' + a.value).sort().join(' ')"
)


def test_a_failed_check_turns_the_code_into_the_editor_in_place(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    """Ticket 122: the waiting page becomes the failed result without a navigation: the
    code is the editor as a fresh load shows it, the divider stays and submitting works."""
    with worker.paused():
        page = _start_waiting_result(browser, base_url, worker, student, WRONG)
        expect(page.locator(".hr-wait")).to_be_visible()
        expect(page.locator("textarea[name=code]")).to_have_count(0)
        expect(page.locator("#result-announce")).to_have_attribute(
            "aria-live", "polite"
        )
        page.evaluate("window.__notReloaded = true")
        width = page.locator(".hr-split__code").bounding_box()

    expect(page.locator(".hr-editor__cm .cm-content")).to_be_attached(
        timeout=RESULT_TIMEOUT_MS
    )
    assert page.evaluate("window.__notReloaded") is True, "the page reloaded"
    expect(page.locator("textarea[name=code]")).to_have_value(WRONG)
    expect(page.locator("#result-announce")).to_contain_text("testova prošlo")
    assert page.locator(".hr-split__code").bounding_box() == width
    expect(page.locator(".hr-work")).to_have_class(re.compile("hr-work--done"))
    work_class = sorted((page.locator(".hr-work").get_attribute("class") or "").split())
    editor_attrs = page.locator(".hr-editor").evaluate(EDITOR_ATTRS)
    score = page.locator(".hr-scorehead__num").text_content()
    tag = page.locator(".hr-pagehead__meta .hr-tag").text_content()
    first_url = page.url

    # The editor takes the typed code and submits it.
    page.wait_for_timeout(COOLDOWN_MS)
    fill_code(page, REFERENCE_SOLUTION.read_text())
    page.click("button:has-text('Predaj ponovo')")
    page.wait_for_url(lambda url: "/results/" in url and url != first_url)

    # The same page loaded afresh is the same page.
    page.goto(first_url)
    assert (
        sorted((page.locator(".hr-work").get_attribute("class") or "").split())
        == work_class
    )
    assert page.locator(".hr-editor").evaluate(EDITOR_ATTRS) == editor_attrs
    assert page.locator(".hr-scorehead__num").text_content() == score
    assert page.locator(".hr-pagehead__meta .hr-tag").text_content() == tag


def test_a_hint_still_arrives_in_place_after_the_result_came_in_place(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    with worker.paused():
        page = _start_waiting_result(browser, base_url, worker, student, WRONG)
    expect(page.locator(".hr-editor__cm .cm-content")).to_be_attached(
        timeout=RESULT_TIMEOUT_MS
    )
    with worker.paused():
        ask_for_hint(page)
        expect(page.get_by_text("Savet se piše")).to_be_visible()
        # Asking is a POST and a redirect, so the marker goes on after it.
        page.evaluate("window.__notReloaded = true")
    expect(page.locator(".hr-hint--shown")).to_be_visible(timeout=RESULT_TIMEOUT_MS)
    assert page.evaluate("window.__notReloaded") is True


def waiting_then_failed_page(
    browser: Browser, base_url: str, student: Student, worker: RunningWorker
) -> Page:
    """A wrong solution submitted while the worker is frozen, so the page is the polling
    one (the script and htmx are loaded); then the check finishes in place and the
    "Zatraži savet" form is on the page."""
    page = browser.new_page(viewport={"width": 1600, "height": 780})
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    fill_code(page, WRONG)
    with worker.paused():
        page.click("button:has-text('Predaj rešenje')")
        page.wait_for_url("**/results/**")
        expect(page.locator(".hr-wait")).to_be_visible()
    expect(page.get_by_role("button", name="Zatraži savet")).to_be_visible(
        timeout=RESULT_TIMEOUT_MS
    )
    return page


def swap_the_hint_area_again(page: Page, held: list[Route]) -> None:
    """Make the page receive, now, the answer a second poll gets when it was sent before
    the first answer came: the same state drawn once more. The answer is held by the
    test, so the swap lands at a moment the test chooses."""
    submission = re.search(r"/results/(\d+)", page.url)
    assert submission is not None
    page.route(
        "**/poll?shown=*",
        lambda route: held.append(route),
    )
    page.evaluate(
        "url => { window.__swapped = htmx.ajax('GET', url, {swap: 'none'}); }",
        f"/results/{submission.group(1)}/poll?shown=done.hint-none",
    )
    expect_held = 50
    while not held and expect_held:
        page.wait_for_timeout(100)
        expect_held -= 1
    assert held, "the poll was not sent"


def let_the_swap_land(page: Page, held: list[Route]) -> None:
    held[0].continue_()
    page.evaluate("window.__swapped")


def test_a_press_during_a_swap_still_asks_for_the_hint(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    """Ticket 185: the mouse goes down on "Zatraži savet", the region is swapped, the
    mouse goes up. That used to post nothing (the button the mouse came up on was a new
    one); now the request is taken on that one press."""
    page = waiting_then_failed_page(browser, base_url, student, worker)
    button = page.get_by_role("button", name="Zatraži savet")
    button.hover()  # waits until the button stopped moving
    page.mouse.down()
    held: list[Route] = []
    swap_the_hint_area_again(page, held)
    let_the_swap_land(page, held)
    page.mouse.up()
    expect(page.locator("#savet-w, #savet-s").first).to_be_visible(timeout=15000)


def test_an_answer_that_changes_nothing_leaves_the_form_in_place(
    browser: Browser, base_url: str, worker: RunningWorker, student: Student
) -> None:
    """Ticket 185: the same state drawn again does not replace the form the student may
    be about to press, or its chosen test."""
    page = waiting_then_failed_page(browser, base_url, student, worker)
    page.evaluate("window.__form = document.getElementById('hint-form')")
    held: list[Route] = []
    swap_the_hint_area_again(page, held)
    let_the_swap_land(page, held)
    same = page.evaluate("window.__form === document.getElementById('hint-form')")
    assert same, "the hint form was replaced by an identical one"
