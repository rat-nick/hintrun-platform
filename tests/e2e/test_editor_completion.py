"""FR-93: word completion in the student editor, only when the page turns it on (ticket 107).

These tests rewrite the served page so they can run on the seeded assignment whatever its
setting: they remove `data-completion="on"` from the editor element and add it back when a
test wants completion, which is exactly what the macro renders. `test_editor_completion_setting.py` checks the real page follows the stored
setting.
"""

import pytest
from playwright.sync_api import Browser, Page, Route, expect

from e2e.conftest import Student, code_text, login

pytestmark = pytest.mark.e2e

ASSIGNMENT_TITLE = "Zbir brojeva"
CONTENT = ".hr-editor__cm .cm-content"
LIST = ".cm-tooltip-autocomplete"


def open_editor(
    browser: Browser,
    base_url: str,
    student: Student,
    *,
    completion: bool,
    teacher: bool = False,
    lang: str = "",
    viewport: tuple[int, int] = (1100, 800),
    scheme: str = "light",
) -> Page:
    page = browser.new_page(
        viewport={"width": viewport[0], "height": viewport[1]},
        color_scheme=scheme,  # type: ignore[arg-type]
    )
    login(page, base_url, student.username, student.password)

    def rewrite(route: Route) -> None:
        response = route.fetch()
        # The seeded assignment has completion on since ticket 111: start from off.
        body = response.text().replace(' data-completion="on"', "", 1)
        attrs = "data-teacher-editor" if teacher else "data-student-editor"
        if completion:
            attrs += ' data-completion="on"'
        body = body.replace("data-student-editor", attrs, 1)
        if lang:
            body = body.replace('data-lang="python"', f'data-lang="{lang}"', 1)
        route.fulfill(response=response, body=body)

    page.route("**/assignment/*", rewrite)
    page.goto(f"{base_url}/class/1")
    page.get_by_role("link", name=ASSIGNMENT_TITLE).first.click()
    page.wait_for_selector(".hr-editor--cm")
    return page


def type_in_editor(page: Page, text: str) -> None:
    page.locator(CONTENT).click()
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.keyboard.type(text)


def test_python_list_shows_builtins_and_own_names_and_enter_picks(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student, completion=True)
    type_in_editor(page, "pri")
    expect(page.locator(LIST)).to_contain_text("print")
    expect(page.locator(LIST)).to_contain_text("ugrađeno")
    page.wait_for_timeout(
        200
    )  # CodeMirror ignores Enter within 75 ms of the list opening
    page.keyboard.press("Enter")
    assert code_text(page) == "print"

    type_in_editor(page, "zbir_brojeva = 1\ndef pomnozi(broj):\n    return zb")
    expect(page.locator(LIST)).to_contain_text("zbir_brojeva")
    expect(page.locator(LIST)).to_contain_text("iz tvog koda")
    page.wait_for_timeout(200)
    page.keyboard.press("Enter")
    assert code_text(page).endswith("return zbir_brojeva")

    type_in_editor(page, "def f(parametar):\n    return para")
    expect(page.locator(LIST)).to_contain_text("parametar")


def test_a_finished_word_keeps_its_enter_and_tab_and_esc_work(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student, completion=True)
    # "print" is a whole word: Enter is a newline, not a taken entry.
    type_in_editor(page, "print")
    page.wait_for_timeout(300)
    page.keyboard.press("Enter")
    assert code_text(page) == "print\n"

    # "pri" is a whole name of the student's code although "print" is also listed.
    type_in_editor(page, "pri = 1\npri")
    page.wait_for_timeout(300)
    page.keyboard.press("Enter")
    assert code_text(page) == "pri = 1\npri\n"

    # Tab indents; it does not take an entry.
    type_in_editor(page, "pri")
    expect(page.locator(LIST)).to_be_visible()
    page.keyboard.press("Tab")
    assert code_text(page) == "pri "

    # Esc closes the list, then Tab leaves the editor.
    type_in_editor(page, "pri")
    expect(page.locator(LIST)).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(LIST)).to_have_count(0)
    assert code_text(page) == "pri"
    page.keyboard.press("Tab")
    assert not page.evaluate("!!document.activeElement.closest('.cm-editor')")


def test_nasm_and_c_lists(browser: Browser, base_url: str, student: Student) -> None:
    page = open_editor(browser, base_url, student, completion=True, lang="nasm")
    type_in_editor(page, "petlja:\n    PRINT_")
    expect(page.locator(LIST)).to_contain_text("PRINT_DEC")
    page.keyboard.press("Escape")
    type_in_editor(page, "petlja:\n    jmp pet")
    expect(page.locator(LIST)).to_contain_text("petlja")
    type_in_editor(page, "    mov ea")
    expect(page.locator(LIST)).to_contain_text("eax")

    page = open_editor(browser, base_url, student, completion=True, lang="c")
    type_in_editor(page, "int brojac;\nprin")
    expect(page.locator(LIST)).to_contain_text("printf")
    page.keyboard.press("Escape")
    type_in_editor(page, "int brojac;\nbroj")
    expect(page.locator(LIST)).to_contain_text("brojac")

    page = open_editor(browser, base_url, student, completion=True, lang="cpp")
    type_in_editor(page, "std::co")
    expect(page.locator(LIST)).to_contain_text("cout")


def test_without_the_attribute_there_is_no_list_and_ctrl_space_does_nothing(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student, completion=False)
    type_in_editor(page, "pri")
    page.keyboard.press("Control+Space")
    page.wait_for_timeout(400)
    expect(page.locator(LIST)).to_have_count(0)
    assert code_text(page) == "pri"


def test_a_teacher_editor_never_gets_a_list(
    browser: Browser, base_url: str, student: Student
) -> None:
    page = open_editor(browser, base_url, student, completion=True, teacher=True)
    type_in_editor(page, "pri")
    page.keyboard.press("Control+Space")
    page.wait_for_timeout(400)
    expect(page.locator(LIST)).to_have_count(0)


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("size", [(1600, 780), (360, 740)])
def test_list_follows_the_theme(
    browser: Browser,
    base_url: str,
    student: Student,
    scheme: str,
    size: tuple[int, int],
) -> None:
    page = open_editor(
        browser, base_url, student, completion=True, viewport=size, scheme=scheme
    )
    type_in_editor(page, "def pomnozi(broj):\n    return pr")
    expect(page.locator(LIST)).to_be_visible()
    background = page.evaluate(
        "getComputedStyle(document.querySelector('.cm-tooltip-autocomplete')).backgroundColor"
    )
    surface = page.evaluate(
        "(() => { const e = document.createElement('i'); e.style.color = 'var(--surface)';"
        " document.body.appendChild(e); return getComputedStyle(e).color; })()"
    )
    assert background == surface
