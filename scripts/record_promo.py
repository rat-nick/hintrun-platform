"""Record the promo video for teachers, in Serbian (ticket 108): `make promo-video`.

Output: build/promo/hintrun-promo.mp4 (1920x1080, H.264, no audio) and one frame per
caption in build/promo/frames/. Same guards, throwaway database, app, worker and real
LLM as the English demo (scripts/record_demo.py, ticket 071), which supplies them. All
people, accounts and code are invented here. Only the code the script types reaches
the LLM; a run costs a few cents.

The hint on screen is checked first (`hint_problem`): a hint that misses the bug stops
the run with a message to run it again, and no video is written.
"""

import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

import psycopg
from playwright.sync_api import Browser, Locator, Page
from playwright.sync_api import Error as PlaywrightError

sys.path.insert(0, str(Path(__file__).resolve().parent))

import record_demo as demo
from record_demo import DemoError, Narrator, Segment

from hintrun.db_classes import set_class_languages

OUTPUT_DIR = demo.REPO_ROOT / "build" / "promo"
VIDEO_NAME = "hintrun-promo.mp4"
MAX_VIDEO_S = 165  # 136-151 s measured; the LLM and sandbox times vary
# A viewer needs time to read a caption and to see typing; nothing may flash past.
MIN_CAPTION_S = 3.4
TYPE_DELAY_MS = 45
TITLE_CARD_S = 5.0
CLOSING_CARD_S = 8.0
MOVE_STEPS = 45

TEACHER = ("marko.markovic@example.com", "Marko Marković", "marko-lozinka-123")
STUDENTS = [
    ("2526-1a-01", "Petar", "Petrović", "petar-lozinka-1"),
    ("2526-1a-02", "Ana", "Anić", "ana-lozinka-12"),
    ("2526-1a-03", "Jovan", "Jovanović", "jovan-lozinka-1"),
]
PETAR, ANA, JOVAN = STUDENTS
CLASS_NAME = "Programiranje I-1"
ASSIGNMENT_TITLE = "Najveći od tri broja"
ASSIGNMENT_DESCRIPTION = """Napišite program koji učitava tri cela broja, svaki u posebnom redu, i ispisuje najveći od njih.

Primer ulaza:

4
9
2

Primer izlaza:

9

Brojevi mogu biti negativni, a neki mogu biti i jednaki.
"""
FAILING_TEST = "dvocifreni brojevi"
TESTS_YAML = """cases:
  - name: primer
    input: |
      4
      9
      2
    expected_output: |
      9

  - name: dvocifreni brojevi
    input: |
      10
      9
      2
    expected_output: |
      10

  - name: negativni brojevi
    input: |
      -7
      -2
      -5
    expected_output: |
      -2

  - name: jednaki brojevi
    hidden: true
    input: |
      5
      5
      1
    expected_output: |
      5
"""
ROSTER_CSV = "username,firstname,lastname,password\n" + "".join(
    f"{u},{f},{last},{p}\n" for u, f, last, p in STUDENTS
)
# No indentation, so the editor's auto-indent cannot change what is typed.
CORRECT_CODE = (
    "a = int(input())\nb = int(input())\nc = int(input())\nprint(max(a, b, c))"
)
BUGGY_CODE = "a = input()\nb = input()\nc = input()\nprint(max(a, b, c))"

TITLE_CARD_HTML = (
    "<h1>hintrun</h1><p>Učenici vežbaju programiranje. Testovi proveravaju svaki "
    "pokušaj. Savet objašnjava grešku, a ne daje rešenje.</p>"
)
CLOSING_CARD_HTML = """<h1>hintrun</h1><div class="cols">
<div><h2>Za nastavnike</h2><ul>
<li>zadatak sa testovima za nekoliko minuta</li>
<li>svaki pokušaj proveren automatski</li>
<li>pregled celog odeljenja i svakog saveta</li></ul></div>
<div><h2>Za učenike</h2><ul>
<li>rezultat za nekoliko sekundi</li>
<li>savet koji vodi do rešenja, ne gotovo rešenje</li>
<li>editor kao pravi</li></ul></div></div>"""

# What a useful hint for this bug talks about: text versus numbers.
# Word starts, so "interpunkcija" or "instrukcija" do not count; "str" and "int" only as words.
HINT_PATTERN = re.compile(r"\b(tekst|string|broj|pretvor)|\b(str|int)\b")
HINT_FORBIDDEN = "int(input())"
# A hint written without diacritics ("Sta vrsi") would look careless in a video.
SERBIAN_LETTERS = "čćšžđ"


def hint_problem(text: str) -> str | None:
    """Why this hint must not go into the video, or None when it is fine."""
    lowered = text.lower()
    if HINT_FORBIDDEN in lowered.replace(" ", ""):
        return f"the hint contains {HINT_FORBIDDEN}"
    if not any(letter in lowered for letter in SERBIAN_LETTERS):
        return "the hint has no Serbian letters (č, ć, š, ž, đ)"
    if HINT_PATTERN.search(lowered) is None:
        return "the hint does not mention text versus numbers"
    return None


# --- Overlay, cursor, typing ------------------------------------------------------


class PromoNarrator(Narrator):
    """A Narrator that also saves a browser screenshot of each caption's finished step.

    The screenshot shows the page and the caption exactly as the viewer sees them
    when the step is done, in OUTPUT_DIR/frames and listed in captions.txt.
    """

    shots: int = 0
    page: Page | None = None

    def say(self, page: Page, text: str) -> None:
        self.snap()
        self.page = page
        super().say(page, text)

    def hold(self) -> None:
        super().hold()
        self.snap()

    def snap(self) -> None:
        # Once per caption, after its step: the first call, from hold or the next say.
        if self.page is None or self.shots >= len(self.marks):
            return
        text = self.marks[self.shots][1]
        self.shots += 1
        frames = OUTPUT_DIR / "frames"
        frames.mkdir(parents=True, exist_ok=True)
        name = f"{self.segment}-{self.shots:02d}"
        try:
            self.page.screenshot(path=str(frames / f"{name}.png"))
        except PlaywrightError:  # a review frame is not worth the whole recording
            return
        with (frames / "captions.txt").open("a") as listing:
            listing.write(f"{name}: {text}\n")


def overlay_script() -> str:
    script = (Path(__file__).parent / "promo_overlay.js").read_text()
    for name, value in {
        "__ZOOM__": demo.PAGE_ZOOM,
        "__WIDTH__": demo.WIDTH,
        "__HEIGHT__": demo.HEIGHT,
        "__STRIP__": demo.CAPTION_STRIP_PX,
    }.items():
        script = script.replace(name, str(value))
    return script


def move_to(page: Page, locator: Locator) -> None:
    locator.scroll_into_view_if_needed()
    box = locator.bounding_box()
    if box is None:
        raise DemoError("an element to click has no box")
    page.mouse.move(
        box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=MOVE_STEPS
    )
    time.sleep(0.5)


def click(page: Page, locator: Locator) -> None:
    move_to(page, locator)
    locator.click()
    snap_first_click(page)


def snap_first_click(page: Page) -> None:
    """One screenshot just after a click, to check the click mark in review."""
    target = OUTPUT_DIR / "frames" / "click-mark.png"
    if target.exists():
        return
    time.sleep(0.15)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        page.screenshot(path=str(target))
    except PlaywrightError:  # the click navigated away; the next click gets its turn
        return


def code_editor(page: Page, field: str) -> Locator:
    """The CodeMirror content of the editor on the textarea `field` (such as "#code")."""
    frame = page.locator(field).locator(
        "xpath=ancestor::*[contains(@class, 'hr-editor__frame')]"
    )
    return frame.locator(".cm-content")


def type_code(page: Page, field: str, code: str) -> None:
    """Type code key by key, then check the form field holds exactly that text."""
    editor = code_editor(page, field)
    click(page, editor)
    editor.press_sequentially(code, delay=TYPE_DELAY_MS)
    time.sleep(0.6)
    typed = page.locator(field).input_value().strip()
    if typed != code:
        raise DemoError(f"the editor holds {typed!r}, not the typed code {code!r}")


def paste_code(page: Page, field: str, code: str) -> None:
    editor = code_editor(page, field)
    click(page, editor)
    page.keyboard.press("Control+A")
    page.keyboard.insert_text(code)


def wrap_inputs_in_int(page: Page, field: str) -> None:
    """Visible edits: each `x = input()` becomes `x = int(input())`."""
    editor = code_editor(page, field)
    click(page, editor)
    page.keyboard.press("Control+Home")
    for _ in range(3):
        page.keyboard.press("Home")
        for _ in range(4):  # past "a = "
            page.keyboard.press("ArrowRight")
        page.keyboard.type("int(", delay=TYPE_DELAY_MS * 2)
        page.keyboard.press("End")
        page.keyboard.type(")", delay=TYPE_DELAY_MS * 2)
        page.keyboard.press("ArrowDown")
        time.sleep(0.4)
    time.sleep(0.6)
    typed = page.locator(field).input_value().strip()
    if typed != CORRECT_CODE:
        raise DemoError(f"the fixed code reads {typed!r}")


def show_card(page: Page, html: str, seconds: float, hide: bool = True) -> None:
    page.evaluate("(html) => window.__promoCard(html)", html)
    time.sleep(seconds)
    if hide:
        page.evaluate("() => window.__promoCardHide()")


def highlight(
    page: Page, selector: str, seconds: float = 2.5, outside: bool = False
) -> None:
    page.evaluate(
        "([sel, outside]) => window.__promoRing(sel, outside)", [selector, outside]
    )
    time.sleep(seconds)


def unhighlight(page: Page) -> None:
    page.evaluate("() => window.__promoRingClear()")


def settle(page: Page) -> None:
    page.wait_for_load_state("networkidle")
    time.sleep(0.5)


# --- The story --------------------------------------------------------------------


def teacher_part_one(
    page: Page, n: Narrator, base_url: str, database_url: str
) -> tuple[int, int]:
    """Cards, login, class, roster, assignment, open it. Returns (class id, assignment id)."""
    page.goto(f"{base_url}/login")
    show_card(page, TITLE_CARD_HTML, TITLE_CARD_S)
    email, _, password = TEACHER
    demo.login(page, n, base_url, "Nastavnik se prijavljuje", email, password)

    n.say(page, "Pravi odeljenje")
    demo.type_into(page, page.locator("#naziv"), CLASS_NAME)
    click(page, page.get_by_role("button", name="Napravi kurs"))
    settle(page)
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "SELECT id FROM classes WHERE name = %s", (CLASS_NAME,)
        ).fetchone()
        if row is None:
            raise DemoError("the class was not created")
        class_id = int(row[0])
        # Python only, so students see no language picker.
        set_class_languages(conn, class_id, ["python"])
        conn.commit()
    if f"/teacher/class/{class_id}" not in page.url:
        click(page, page.get_by_role("link", name=CLASS_NAME).first)
        settle(page)

    n.say(
        page,
        "Uvozi spisak učenika iz CSV fajla: nalozi su odmah spremni",
    )
    click(page, page.get_by_role("link", name="Uvezi učenike").first)
    settle(page)
    csv_path = Path(tempfile.mkdtemp(prefix="promo-roster-")) / "odeljenje.csv"
    csv_path.write_text(ROSTER_CSV)
    page.locator("#csv").set_input_files(str(csv_path))
    time.sleep(1.0)
    click(page, page.get_by_role("button", name="Uvezi učenike"))
    settle(page)
    time.sleep(1.5)
    shutil.rmtree(csv_path.parent)
    with psycopg.connect(database_url) as conn:
        # The students' first-login password change is not part of this story.
        conn.execute("UPDATE students SET must_change_password = FALSE")
        conn.commit()

    page.goto(f"{base_url}/teacher/class/{class_id}")
    n.say(page, "Pravi zadatak: naslov i tekst")
    click(page, page.get_by_role("link", name="Novi zadatak").first)
    settle(page)
    demo.type_into(page, page.locator("#naslov"), ASSIGNMENT_TITLE)
    demo.fill_into(page, page.locator("#opis"), ASSIGNMENT_DESCRIPTION.strip())
    page.locator("#opis").evaluate(
        "e => { e.scrollTop = 0; }"
    )  # show the start, not the end
    time.sleep(0.5)

    n.say(page, "Upisuje svoje rešenje. Učenici ga ne vide")
    type_code(page, "#ref", CORRECT_CODE)
    time.sleep(1.0)

    n.say(page, "Testovi: ulaz i očekivani izlaz, nalepljeni odjednom")
    click(page, page.get_by_text("Testovi iz YAML-a"))
    demo.fill_into(page, page.locator("#yaml-paste"), TESTS_YAML)
    click(page, page.get_by_role("button", name="Učitaj u testove"))
    settle(page)
    if page.locator("#ref").input_value().strip() != CORRECT_CODE:
        raise DemoError("the reference solution did not survive loading the tests")

    n.say(page, "Četiri testa: tri vidljiva, jedan skriven od učenika")
    page.locator("#case-0-name").scroll_into_view_if_needed()
    time.sleep(1.0)
    click(page, page.locator("button.hr-btn--primary[value=save]"))
    settle(page)

    n.say(page, "Zadatak je otvoren za predaju")
    open_button = page.get_by_role("button", name="Otvori za predaje")
    if open_button.count():
        click(page, open_button)
        settle(page)
    n.hold()
    match = re.search(r"/assignment/(\d+)", page.url)
    if match is None:
        raise DemoError(f"cannot read the assignment id from {page.url}")
    return class_id, int(match.group(1))


def read_hint(page: Page) -> str:
    return page.locator(".hr-hint--shown .hr-hint__text").inner_text()


def wait_for_score(page: Page, passed: int, total: int) -> None:
    """The page is split at this width, so the score is the line, not the large figure."""
    line = page.locator(".hr-score-line strong")
    line.wait_for(timeout=demo.RESULT_TIMEOUT_MS)
    text = " ".join((line.text_content() or "").split())
    if not text.startswith(f"{passed} / {total} "):
        raise DemoError(f"expected {passed} of {total} tests, the page says {text!r}")


def student_part(page: Page, n: Narrator, base_url: str, database_url: str) -> str:
    """Petar's story. Returns the hint text that was on screen."""
    username, _, _, password = PETAR
    demo.login(page, n, base_url, "Učenik Petar se prijavljuje", username, password)

    n.say(page, "Otvara zadatak")
    click(page, page.get_by_role("link", name=CLASS_NAME).first)
    settle(page)
    click(page, page.get_by_role("link", name=ASSIGNMENT_TITLE).first)
    settle(page)
    time.sleep(1.0)

    n.say(page, "Piše rešenje, sa greškom koju početnici često prave")
    type_code(page, "#code", BUGGY_CODE)

    n.say(page, "Predaje rešenje")
    click(page, page.get_by_role("button", name="Predaj rešenje"))
    submitted_at = time.monotonic()
    page.wait_for_url(re.compile(r"/results/\d+"))
    n.say(
        page,
        "Kod se izvršava u izolovanom okruženju, na nastavnikovim testovima",
    )
    wait_for_score(page, 2, 4)
    time.sleep(1.0)

    n.say(page, "Dva testa ne prolaze: za 10, 9 i 2 program ispisuje 9")
    failing = page.locator("details.hr-testcase", has_text=FAILING_TEST)
    click(page, failing.locator("summary"))
    time.sleep(1.5)

    n.say(page, "Petar traži savet za test koji ne prolazi")
    click(page, page.get_by_role("button", name=f"Savet za ovaj test: {FAILING_TEST}"))
    hint_box = page.locator(".hr-hint--shown")
    try:
        hint_box.wait_for(timeout=demo.HINT_TIMEOUT_MS)
    except Exception as error:
        raise DemoError(
            "No hint appeared (LLM failed, was too slow or the hint was rejected). "
            "Run it again; no video is written."
        ) from error
    demo.require_shown_hint(database_url)
    hint = read_hint(page)
    problem = hint_problem(hint)
    if problem is not None:
        raise DemoError(f"{problem}; run it again. No video is written. Hint: {hint!r}")

    n.say(page, "Savet objašnjava šta je pogrešno, a ne daje gotovo rešenje")
    hint_box.scroll_into_view_if_needed()
    highlight(page, ".hr-hint--shown", seconds=1.0)
    n.hold()
    unhighlight(page)

    n.say(page, "Petar ocenjuje savet")
    click(page, page.get_by_role("button", name=re.compile("Pomogao je")))
    settle(page)

    n.say(page, "Pretvara ulaz u broj")
    wrap_inputs_in_int(page, "#code")

    n.say(page, "Predaje ponovo")
    wait = submitted_at + demo.SUBMIT_COOLDOWN_S - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    first_url = page.url
    click(page, page.get_by_role("button", name="Predaj ponovo"))
    page.wait_for_url(lambda url: "/results/" in url and url != first_url)
    wait_for_score(page, 4, 4)

    n.say(page, "Svi testovi prolaze")
    highlight(page, ".hr-score-line", seconds=1.0)
    n.hold()
    unhighlight(page)
    return hint


def other_students_submit(browser: Browser, base_url: str, assignment_id: int) -> None:
    """Ana solves it, Jovan has the same bug; unrecorded, so the class is not one student."""
    for (username, _, _, password), code, passed in (
        (ANA, CORRECT_CODE, 4),
        (JOVAN, BUGGY_CODE, 2),
    ):
        context = browser.new_context(
            viewport={"width": demo.WIDTH, "height": demo.HEIGHT}
        )
        try:
            page = context.new_page()
            page.goto(f"{base_url}/login")
            page.fill("input[name=username]", username)
            page.fill("input[name=password]", password)
            page.click("button[type=submit]")
            page.wait_for_url(lambda url: "/login" not in url)
            page.goto(f"{base_url}/assignment/{assignment_id}")
            code_editor(page, "#code").click()
            page.keyboard.press("Control+A")
            page.keyboard.insert_text(code)
            page.get_by_role("button", name="Predaj rešenje").click()
            page.wait_for_url(re.compile(r"/results/\d+"))
            # The class grid the teacher sees must match what the captions say.
            wait_for_score(page, passed, 4)
        finally:
            context.close()


def teacher_part_two(
    page: Page, n: Narrator, base_url: str, class_id: int, assignment_id: int
) -> None:
    page.goto(f"{base_url}/teacher/class/{class_id}")
    n.say(page, "Nastavnik vidi celo odeljenje na jednom ekranu")
    # The heading is already partly on screen, so only an explicit scroll brings the grid up.
    page.locator("#nap-h").evaluate(
        "e => e.scrollIntoView({block: 'start', behavior: 'smooth'})"
    )
    time.sleep(1.0)
    highlight(page, ".hr-grid-section .hr-table-wrap", seconds=1.0, outside=True)
    n.hold()
    unhighlight(page)

    click(page, page.get_by_role("link", name=ASSIGNMENT_TITLE).first)
    settle(page)
    click(page, page.get_by_role("link", name="Sve predaje").first)
    settle(page)
    n.say(page, "Vidi Petrov kod, test koji nije prošao i savet koji je dobio")
    first_attempt = page.locator("tr", has_text=PETAR[0]).filter(
        has=page.locator("td.hr-num", has_text=re.compile(r"^\s*1\s*$"))
    )
    click(page, first_attempt.locator("a").first)
    settle(page)
    page.locator(".hr-hintlog").first.scroll_into_view_if_needed()
    time.sleep(1.0)
    n.hold()

    # The video ends on this card: the recording stops right after.
    show_card(page, CLOSING_CARD_HTML, CLOSING_CARD_S, hide=False)


# --- Recording and finishing -------------------------------------------------------


def record(database_url: str, base_url: str, work: Path) -> list[Segment]:
    from playwright.sync_api import sync_playwright

    # Only now, with the app and worker up: an early failure leaves the old files alone.
    shutil.rmtree(OUTPUT_DIR / "frames", ignore_errors=True)
    (OUTPUT_DIR / VIDEO_NAME).unlink(missing_ok=True)
    overlay = overlay_script()
    locale = "sr-Latn-RS"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(env=demo.browser_env())
        try:
            teacher1, ids, teacher_state = demo.record_segment(
                browser, work, "teacher1", None,
                lambda page, n: teacher_part_one(page, n, base_url, database_url),
                overlay, locale, PromoNarrator,
            )  # fmt: skip
            class_id, assignment_id = ids
            student, hint, _ = demo.record_segment(
                browser, work, "student", None,
                lambda page, n: student_part(page, n, base_url, database_url),
                overlay, locale, PromoNarrator,
            )  # fmt: skip
            print(f"The hint on screen:\n{hint}")
            other_students_submit(browser, base_url, assignment_id)
            teacher2, _, _ = demo.record_segment(
                browser, work, "teacher2", teacher_state,
                lambda page, n: teacher_part_two(
                    page, n, base_url, class_id, assignment_id
                ),
                overlay, locale, PromoNarrator,
            )  # fmt: skip
        finally:
            browser.close()
    return [teacher1, student, teacher2]


def extract_frames(target: Path, frames_dir: Path) -> None:
    """Frames of the finished video for review: the two cards and one every few seconds.

    The frames of the captions come from PromoNarrator (exact, taken by the browser);
    the recording runs a varying time behind the script's clock, so a frame cut from
    the video at a computed time would often show the step before or after.
    """
    total = demo.duration_s(target)
    times = {"title-card": 2.5, "closing-card": total - 3.0}
    times.update({f"video-{int(t):03d}s": t for t in range(8, int(total) - 4, 8)})
    for name, at in times.items():
        demo.run_ffmpeg(
            "-ss", f"{at:.2f}", "-i", str(target), "-frames:v", "1",
            str(frames_dir / f"{name}.png"),
        )  # fmt: skip


def finish_video(segments: list[Segment]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    mp4s: list[tuple[Segment, Path]] = []
    for segment in segments:
        mp4 = segment.webm.with_suffix(".mp4")
        demo.to_mp4(segment.webm, mp4)
        mp4s.append((segment, mp4))
    target = OUTPUT_DIR / VIDEO_NAME
    demo.concat([mp4 for _, mp4 in mp4s], target)
    extract_frames(target, OUTPUT_DIR / "frames")
    total = demo.duration_s(target)
    print(f"{VIDEO_NAME}: {total:.0f} s")
    if total > MAX_VIDEO_S:
        raise DemoError(f"The video is {total:.0f} s; the limit is {MAX_VIDEO_S} s.")


def main() -> None:
    # The demo's helpers read these module settings; the promo paces itself slower.
    demo.MIN_CAPTION_S = MIN_CAPTION_S
    demo.TYPE_DELAY_MS = TYPE_DELAY_MS
    demo.move_to = move_to
    demo.click = click
    demo.run_recording(TEACHER, record, finish_video)
    print(f"Video and frames are in {OUTPUT_DIR}")


if __name__ == "__main__":
    try:
        main()
    except DemoError as error:
        sys.exit(str(error))
