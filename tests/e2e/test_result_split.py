"""The result page's regions (FR-70, ticket 053; the layout is FR-91's since ticket 101:
the task on the left, the editor on top right, the results below it).

Layout is measured with bounding boxes, not looked at. The pages are seeded straight
into the database, so the numbers of tests, lines and the hint are exactly what each
check needs.
"""

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import RunningWorker, Student, login

pytestmark = pytest.mark.e2e

# The classroom PCs are 1600x900; minus the browser's own bars. The smaller one is the
# 1366x768 laptop, which only has to split and not scroll sideways (ticket 054).
CLASSROOM = {"width": 1600, "height": 780}
SCHOOL = {"width": 1366, "height": 650}
# Three lines at the width of the right pane on the classroom screen.
HINT = (
    "Pogledaj šta tvoj program ispisuje kad je ulaz prazan, a zatim uporedi taj ispis "
    "sa očekivanim izlazom red po red. Obrati pažnju na višak razmaka ili novi red "
    "na kraju ispisa."
)
FIVE_LINES = "a\nb\nc\nd\ne"

FIELD_BOXES = """() => {
  const box = (el) => { const r = el.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, right: r.right}; };
  const q = (s) => document.querySelector(s);
  return {
    side: box(q('.hr-split__side')), code: box(q('.hr-split__code')),
    scrolls: document.documentElement.scrollHeight > window.innerHeight + 1,
  };
}"""


def seed_result_page(
    e2e_db: str,
    student: Student,
    *,
    tests: int = 3,
    code_lines: int = 40,
    hint_on: int | None = 1,
    status: str = "done",
) -> int:
    """A failed attempt of `student` on a new assignment with `tests` visible tests, each
    with a five-line input and output, and a hint about test number `hint_on` (0-based).
    Returns the submission id."""
    names = [f"test {n + 1}" for n in range(tests)]
    cases = "\n".join(
        f"  - name: {name}\n    input: |\n      {FIVE_LINES.replace(chr(10), chr(10) + '      ')}\n"
        f"    expected_output: |\n      {FIVE_LINES.replace(chr(10), chr(10) + '      ')}\n"
        for name in names
    )
    code = "\n".join(f"x{n} = {n}" for n in range(code_lines))
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT id FROM students WHERE username = %s", (student.username,)
        ).fetchone()
        assert row is not None
        assignment = conn.execute(
            "INSERT INTO assignments (class_id, title, description, test_file, "
            "reference_solution, time_limit_ms, memory_limit_mb, open) "
            "VALUES (1, 'Podela ekrana', 'opis', %s, 'print(1)', 1000, 64, TRUE) RETURNING id",
            ("cases:\n" + cases,),
        ).fetchone()
        assert assignment is not None
        submission = conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, code, status) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (assignment[0], row[0], code, status),
        ).fetchone()
        assert submission is not None
        if status == "done":
            for name in names:
                conn.execute(
                    "INSERT INTO test_results (submission_id, test_name, outcome, output, "
                    "duration_ms, hidden) VALUES (%s, %s, 'failed', %s, 5, FALSE)",
                    (submission[0], name, "wrong\n" + FIVE_LINES),
                )
            if hint_on is not None:
                conn.execute(
                    "INSERT INTO hints (submission_id, text, target_test, prompt_version, "
                    "model, leak_check_passed, attempts) VALUES (%s, %s, %s, 'v4', 'm', TRUE, 1)",
                    (submission[0], HINT, names[hint_on]),
                )
    return int(submission[0])


def open_page(
    browser: Browser,
    base_url: str,
    student: Student,
    submission_id: int,
    viewport: dict[str, int],
    java_script: bool = True,
) -> Page:
    page = browser.new_context(
        viewport={"width": viewport["width"], "height": viewport["height"]},
        java_script_enabled=java_script,
    ).new_page()
    login(page, base_url, student.username, student.password)
    page.goto(f"{base_url}/results/{submission_id}")
    return page


def inside(page: Page, selector: str) -> None:
    """The element is wholly inside the window, with the page scrolled to the top."""
    box = page.locator(selector).first.bounding_box()
    size = page.viewport_size
    assert box is not None and size is not None, selector
    assert box["y"] >= 0 and box["y"] + box["height"] <= size["height"], (selector, box)
    assert box["x"] >= 0 and box["x"] + box["width"] <= size["width"], (selector, box)


def test_hint_hinted_test_first_code_line_and_button_fit_the_classroom_screen(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page = open_page(
        browser,
        base_url,
        student,
        seed_result_page(e2e_db, student, tests=4, code_lines=60),
        CLASSROOM,
    )
    # The hint is two lines or more, so the check means something.
    hint = page.locator(".hr-hint__text").bounding_box()
    assert hint is not None and hint["height"] >= 2 * 24

    # The test the hint names starts open (it is in the results region, which scrolls).
    opened = "details.hr-testcase[open]"
    expect(page.locator(opened)).to_have_count(1)
    expect(page.locator(opened)).to_contain_text("test 2")
    inside(page, ".hr-hint__text")
    inside(page, ".hr-editor__cm")
    inside(page, "button:has-text('Predaj ponovo')")
    assert not page.evaluate(FIELD_BOXES)["scrolls"]


@pytest.mark.parametrize("width", [1366, 1920])
def test_two_panes_that_scroll_on_their_own(
    browser: Browser, base_url: str, student: Student, e2e_db: str, width: int
) -> None:
    page = open_page(
        browser,
        base_url,
        student,
        seed_result_page(e2e_db, student, tests=14, code_lines=300),
        {"width": width, "height": 650},
    )
    boxes = page.evaluate(FIELD_BOXES)
    side = page.locator(".hr-split__side").bounding_box()
    assert side is not None
    assert side["x"] + side["width"] <= boxes["code"]["left"] + 1
    # The left column (tabs and panel) is about 45% of the width, the code the rest.
    total = boxes["code"]["right"] - side["x"]
    assert 0.35 < side["width"] / total < 0.5
    assert not boxes["scrolls"]

    # The results have more to show than fits, and scrolling them leaves the code alone.
    page.evaluate("document.querySelector('.hr-split__side').scrollTop = 300")
    assert page.evaluate("document.querySelector('.hr-split__side').scrollTop") > 0
    assert (
        page.evaluate("document.querySelector('.hr-editor__cm .cm-scroller').scrollTop")
        == 0
    )
    # And the other way round.
    page.evaluate(
        "document.querySelector('.hr-editor__cm .cm-scroller').scrollTop = 500"
    )
    assert page.evaluate("document.querySelector('.hr-split__side').scrollTop") == 300
    # The code scrolls inside the editor to its last line; the button never moves.
    page.evaluate(
        "t = document.querySelector('.hr-editor__cm .cm-scroller'); t.scrollTop = t.scrollHeight"
    )
    assert page.evaluate(
        "t = document.querySelector('.hr-editor__cm .cm-scroller'); t.scrollTop + t.clientHeight >= t.scrollHeight - 1"
    )
    inside(page, "button:has-text('Predaj ponovo')")
    assert not page.evaluate(FIELD_BOXES)["scrolls"]


def test_below_1200_the_page_is_stacked_as_before(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page = open_page(
        browser,
        base_url,
        student,
        seed_result_page(e2e_db, student),
        {"width": 1100, "height": 900},
    )
    boxes = page.evaluate(FIELD_BOXES)
    assert boxes["side"]["bottom"] <= boxes["code"]["top"] + 1
    assert boxes["scrolls"]
    # The score leads the results here as well.
    expect(page.locator(".hr-scorehead")).to_be_visible()
    # One test open here as well.
    expect(page.locator("details.hr-testcase[open]")).to_have_count(1)


def test_the_laptop_screen_splits_and_does_not_scroll_sideways(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page = open_page(
        browser,
        base_url,
        student,
        seed_result_page(e2e_db, student, tests=4, code_lines=60),
        SCHOOL,
    )

    boxes = page.evaluate(FIELD_BOXES)
    side = page.locator(".hr-split__side").bounding_box()
    assert side is not None and side["x"] + side["width"] <= boxes["code"]["left"] + 1
    assert not boxes["scrolls"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    inside(page, "button:has-text('Predaj ponovo')")


def test_the_split_uses_the_whole_width_and_the_head_has_the_links(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page = open_page(
        browser,
        base_url,
        student,
        seed_result_page(e2e_db, student),
        {"width": 1920, "height": 780},
    )

    # The panels use the window's width (the page's margin, no centring cap); the logo
    # sits at the header's own 16 px, the panels at the board's 24 px (ticket 167).
    code = page.locator(".hr-split__code").bounding_box()
    logo = page.locator(".hr-header__brand").bounding_box()
    tabs = page.locator(".hr-split__tabs").bounding_box()
    assert code is not None and logo is not None and tabs is not None
    assert 1920 - 24 <= code["x"] + code["width"] <= 1920
    assert abs(logo["x"] - 16) <= 2
    assert abs(tabs["x"] - 24) <= 2
    # The links are in the head, on the title's line; the fix button is not shown.
    title = page.locator(".hr-pagehead__title").bounding_box()
    link = page.get_by_role("link", name="Svi pokušaji").bounding_box()
    assert title is not None and link is not None
    assert (
        abs((title["y"] + title["height"] / 2) - (link["y"] + link["height"] / 2)) < 10
    )
    expect(page.get_by_text("Popravi ovo rešenje")).to_be_hidden()
    expect(page.locator(".hr-split__side").get_by_role("link")).to_have_count(0)
    # The boxes of the open test start their text at the same height.
    tops = {
        round(b["y"])
        for b in (
            page.locator("details[open] .hr-io__body").nth(n).bounding_box()
            for n in range(3)
        )
        if b is not None
    }
    assert len(tops) == 1, tops
    # Every button is at least 44 px tall.
    for button in page.locator(".hr-split__side .hr-btn:visible").all():
        box = button.bounding_box()
        assert box is not None and box["height"] >= 43.5


def test_the_score_is_one_line_in_the_head_when_split(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page = open_page(
        browser, base_url, student, seed_result_page(e2e_db, student), SCHOOL
    )

    expect(page.locator(".hr-scorehead__line")).to_contain_text("od 3 testova prošlo")
    expect(page.locator(".hr-scorehead__num")).to_have_text("0")
    expect(page.locator(".hr-segs__seg")).to_have_count(3)


def test_a_long_output_scrolls_in_its_own_box(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    submission_id = seed_result_page(e2e_db, student)
    with psycopg.connect(e2e_db) as conn:
        conn.execute(
            "UPDATE test_results SET output = %s WHERE submission_id = %s",
            ("\n".join(str(n) for n in range(200)), submission_id),
        )
    page = open_page(browser, base_url, student, submission_id, SCHOOL)

    output = page.locator("details.hr-testcase[open] .hr-io__body").nth(2)
    height = output.bounding_box()
    assert height is not None and height["height"] <= 240
    assert output.evaluate("e => e.scrollHeight > e.clientHeight")


def test_the_split_needs_no_javascript(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    page = open_page(
        browser,
        base_url,
        student,
        seed_result_page(e2e_db, student),
        CLASSROOM,
        java_script=False,
    )

    task = page.locator(".hr-split__task").bounding_box()
    code = page.locator(".hr-split__code").bounding_box()
    assert code is not None and task is not None
    assert task["x"] + task["width"] <= code["x"] + 1
    inside(page, "textarea[name=code]")
    inside(page, "button:has-text('Predaj ponovo')")
    inside(page, ".hr-hint__text")


def test_waiting_uses_the_split_and_a_reload_does_not_move_it(
    browser: Browser,
    base_url: str,
    student: Student,
    e2e_db: str,
    worker: RunningWorker,
) -> None:
    with worker.paused():
        submission_id = seed_result_page(e2e_db, student, status="queued")
        page = open_page(browser, base_url, student, submission_id, SCHOOL)
        expect(page.locator(".hr-split__side .hr-wait")).to_be_visible()
        before = [page.locator(s).bounding_box() for s in measured(page)]
        page.reload()
        expect(page.locator(".hr-split__side .hr-wait")).to_be_visible()
        after = [page.locator(s).bounding_box() for s in measured(page)]

    code = before[0]
    side = before[1]
    assert code is not None and side is not None
    assert side["x"] + side["width"] <= code["x"] + 1
    assert before == after


@pytest.mark.parametrize("width", [360, 1100])
def test_stacked_page_does_not_scroll_sideways_for_a_long_line(
    browser: Browser, base_url: str, student: Student, e2e_db: str, width: int
) -> None:
    submission_id = seed_result_page(e2e_db, student)
    with psycopg.connect(e2e_db) as conn:
        conn.execute(
            "UPDATE submissions SET code = %s WHERE id = %s",
            ("x = '" + "y" * 200 + "'", submission_id),
        )
    page = open_page(
        browser, base_url, student, submission_id, {"width": width, "height": 800}
    )

    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def measured(_page: Page) -> list[str]:
    """The read-only code block: a waiting page has no editor."""
    return [".hr-split__code", ".hr-split__side", ".hr-wait", "#predaja .hr-code"]


def test_the_language_picker_keeps_its_height_and_the_editor_fills_the_pane(
    browser: Browser, base_url: str, student: Student, e2e_db: str
) -> None:
    """Reviewer fix: the split's "grow to fill" rule also caught the picker's field, so a
    class with two languages got a tall empty picker and a squashed editor. The
    attempt moves to a class of its own, so no other test sees its languages."""
    submission_id = seed_result_page(e2e_db, student, tests=4, code_lines=60)
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "INSERT INTO classes (teacher_id, name, class_code, languages) "
            "SELECT teacher_id, 'Dva jezika', 'DVAJ' || lpad(%s::text, 6, '0'), "
            "'{python,fakelang}' FROM classes WHERE id = 1 RETURNING id",
            (submission_id,),
        ).fetchone()
        assert row is not None
        conn.execute(
            "UPDATE assignments SET class_id = %s WHERE id = "
            "(SELECT assignment_id FROM submissions WHERE id = %s)",
            (row[0], submission_id),
        )
        conn.execute(
            "INSERT INTO enrollments (class_id, student_id) SELECT %s, student_id "
            "FROM submissions WHERE id = %s",
            (row[0], submission_id),
        )
    page = open_page(browser, base_url, student, submission_id, CLASSROOM)

    picker = page.locator("select[name=language]").bounding_box()
    editor = page.locator(".hr-editor").bounding_box()
    assert picker is not None and editor is not None
    assert picker["height"] <= 60, picker
    assert editor["height"] >= 150, editor
    inside(page, "button:has-text('Predaj ponovo')")
