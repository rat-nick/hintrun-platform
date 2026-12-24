"""Record the demo video (ticket 071): `make demo-video`, output in build/demo/.

A teacher and a student use the real app, the real worker and the real configured LLM
on a throwaway database that only this script uses. Every name, account and line of
code is invented here; nothing is read from the dev, test or any other database. Only
the code the script types reaches the LLM, and a run costs a few cents.

The pages and the hint are English (FR-85, ticket 077): the teacher uses the header
switch, the class is set to English. Only teacher-written text stays Serbian. The
captions are a fixed element this script injects into each page. Three files come out:
hintrun-demo.mp4 (teacher, student, teacher), hintrun-demo-teacher.mp4 and
hintrun-demo-student.mp4, plus build/demo/frames/ with one frame per caption.
"""

import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from playwright.sync_api import Browser, BrowserContext, Locator, Page, StorageState
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "tests"))

from env_file import load_env_file
from fresh_db import MIGRATIONS_DIR, read_up_sql

from hintrun.cli import create_teacher
from hintrun.config import load_settings, sandbox_images
from hintrun.db_classes import set_class_languages, set_class_ui_language

# No empty host: libpq would then take PGHOST from the environment, which may be remote.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
DEMO_SUFFIX = "_demo"
MAX_DB_NAME_BYTES = 63
OUTPUT_DIR = REPO_ROOT / "build" / "demo"

WIDTH, HEIGHT = 1920, 1080
# The pages are laid out for a 1600 px laptop; zoomed, they fill a 1080p frame without
# looking empty.
PAGE_ZOOM = 1.25
CAPTION_STRIP_PX = 96
FPS = 30
MIN_CAPTION_S = 3.2
TYPE_DELAY_MS = 55
SUBMIT_COOLDOWN_S = 11  # FR-12 refuses a second submission within 10 s
STARTUP_TIMEOUT_S = 30
LOG_TAIL_LINES = 30
HINT_TIMEOUT_MS = 90_000
RESULT_TIMEOUT_MS = 60_000
MAX_VIDEO_S = 180

TEACHER_EMAIL = "demo.nastavnik@example.com"
TEACHER_NAME = "Demo Nastavnik"
TEACHER_PASSWORD = "demo-nastavnik-lozinka"  # noqa: S105 - an invented account in a throwaway database
CLASS_NAME = "Demo class 1A (Python)"
ASSIGNMENT_TITLE = "Largest of three numbers"
ASSIGNMENT_DESCRIPTION = """Write a program that reads three integers and prints the largest of them.

Input: three lines, one integer on each.

Output: one line with the largest of the three numbers.

Example input:

4
9
2

Example output:

9

The numbers may be negative, and some may be equal.
"""
TESTS_YAML = """cases:
  - name: largest in the middle
    input: |
      4
      9
      2
    expected_output: |
      9

  - name: largest at the end
    input: |
      1
      2
      3
    expected_output: |
      3

  - name: negative numbers
    input: |
      -7
      -2
      -5
    expected_output: |
      -2

  - name: equal numbers
    hidden: true
    input: |
      5
      5
      1
    expected_output: |
      5
"""
# Invented people: the usernames and names say so.
STUDENTS = [
    ("demo-ana", "Ana", "Primer", "ana-demo-lozinka"),
    ("demo-bora", "Bora", "Primer", "bora-demo-lozinka"),
    ("demo-cica", "Cica", "Primer", "cica-demo-lozinka"),
]
ROSTER_CSV = "username,firstname,lastname,password\n" + "".join(
    f"{u},{f},{last},{p}\n" for u, f, last, p in STUDENTS
)
DEMO_STUDENT, _, _, DEMO_STUDENT_PASSWORD = STUDENTS[0]

# No indentation, so the editor's auto-indent cannot change what is typed.
BUGGY_LINE = "print(max(a, b))"
FIXED_LINE = "print(max(a, b, c))"
READ_LINES = "a = int(input())\nb = int(input())\nc = int(input())\n"
BUGGY_CODE = READ_LINES + BUGGY_LINE
CORRECT_CODE = READ_LINES + FIXED_LINE


class DemoError(RuntimeError):
    """The recording cannot continue; the message says what to do."""


# --- Guards -----------------------------------------------------------------------


def demo_database_name(dev_url: str) -> str:
    """The demo database's name: the dev database's, with _dev swapped for _demo."""
    name = str(conninfo_to_dict(dev_url).get("dbname", ""))
    if not name:
        raise DemoError("DATABASE_URL names no database.")
    stem = name.removesuffix("_dev")
    return f"{stem[: MAX_DB_NAME_BYTES - len(DEMO_SUFFIX)]}{DEMO_SUFFIX}"


def require_demo_database(url: str) -> str:
    """The database name of url, refusing anything but a local database of ours.

    The script drops and recreates this database, so the name must end in _demo (the
    dev and test databases never do) and the server must be on this machine.
    """
    info = conninfo_to_dict(url)
    host = str(info.get("host") or "")
    if host not in LOCAL_HOSTS:
        raise DemoError(f"Refusing to use a database on {host!r}: local only.")
    name = str(info.get("dbname", ""))
    if not name.endswith(DEMO_SUFFIX) or name == DEMO_SUFFIX:
        raise DemoError(
            f"Refusing to use database {name!r}: the demo database name ends in "
            f"{DEMO_SUFFIX!r}."
        )
    other_urls = (os.environ.get("DATABASE_URL"), os.environ.get("TEST_DATABASE_URL"))
    for other in other_urls:
        if other and conninfo_to_dict(other).get("dbname") == name:
            raise DemoError(f"Refusing to use {name!r}: it is a dev or test database.")
    return name


def demo_database_url() -> str:
    dev_url = os.environ.get("DATABASE_URL")
    if not dev_url:
        raise DemoError(
            "DATABASE_URL is not set (the demo database is derived from it)."
        )
    url = make_conninfo(dev_url, dbname=demo_database_name(dev_url))
    require_demo_database(url)
    return url


# --- Setup: database, app, worker -------------------------------------------------


def create_demo_database(
    url: str,
    teacher: tuple[str, str, str] = (TEACHER_EMAIL, TEACHER_NAME, TEACHER_PASSWORD),
) -> None:
    """Fresh database with the migrations and one teacher (email, name, password)."""
    name = require_demo_database(url)
    admin_url = make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(name)
            )
        )
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with psycopg.connect(url) as conn:
        for migration in sorted(MIGRATIONS_DIR.glob("*.sql")):
            conn.execute(read_up_sql(migration))
        # Everything else (class, roster, assignment) the teacher does on screen.
        create_teacher(conn, *teacher)


def drop_demo_database(url: str) -> None:
    name = require_demo_database(url)
    admin_url = make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(name)
            )
        )


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def service_env(database_url: str) -> dict[str, str]:
    if not os.environ.get("OPENAI_API_KEY"):
        raise DemoError("OPENAI_API_KEY is not set: the demo needs real hints (.env).")
    env = dict(os.environ)
    env.update(
        {
            "DATABASE_URL": database_url,
            "FLASK_SECRET_KEY": "demo-" + "x" * 32,
            "SESSION_COOKIE_SECURE": "false",  # plain http on localhost
            "HINTRUN_SANDBOX__OWNER_LABEL": "demo-video",
        }
    )
    env.pop("HINTRUN_CONFIG", None)  # the repo's config.toml, with the real LLM
    return env


def require_sandbox_images() -> None:
    for image in sandbox_images(load_settings(REPO_ROOT / "config.toml")):
        found = subprocess.run(  # noqa: S603
            ["docker", "image", "inspect", image],  # noqa: S607
            capture_output=True,
            check=False,
        )
        if found.returncode != 0:
            raise DemoError(
                f"sandbox image {image} not found: run `make sandbox-image`"
            )


def wait_for(
    check: Callable[[], bool], what: str, process: subprocess.Popen[bytes], log: Path
) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise DemoError(f"{what} exited at startup:\n{log.read_text()}")
        if check():
            return
        time.sleep(0.2)
    raise DemoError(
        f"{what} did not start in {STARTUP_TIMEOUT_S} s:\n{log.read_text()}"
    )


def answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=1):  # noqa: S310 - our own localhost
            return True
    except (urllib.error.URLError, OSError):
        return False


def stop(process: subprocess.Popen[bytes]) -> None:
    process.send_signal(signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


# --- Captions, cursor, typing -----------------------------------------------------


def overlay_script() -> str:
    script = (Path(__file__).parent / "demo_overlay.js").read_text()
    for name, value in {
        "ZOOM": PAGE_ZOOM,
        "WIDTH": WIDTH,
        "HEIGHT": HEIGHT,
        "STRIP": CAPTION_STRIP_PX,
    }.items():
        script = script.replace(name, str(value))
    return script


SET_CAPTION_JS = """
(text) => {
  sessionStorage.setItem('demoCaption', text);
  const el = document.getElementById('demo-caption');
  if (el) el.textContent = text;
}
"""


@dataclass
class Narrator:
    """Puts one caption at a time on screen, each for at least MIN_CAPTION_S."""

    segment: str
    started: float = field(default_factory=time.monotonic)
    last_change: float = 0.0
    marks: list[tuple[float, str]] = field(default_factory=list)
    # When each caption's step was done, so a frame shows what the caption describes.
    ends: list[float] = field(default_factory=list)

    def say(self, page: Page, text: str) -> None:
        self.mark_end()
        wait = self.last_change + MIN_CAPTION_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        for attempt in range(5):
            try:
                page.evaluate(SET_CAPTION_JS, text)
                break
            except Exception:
                if attempt == 4:
                    raise
                page.wait_for_load_state("domcontentloaded")
                time.sleep(0.3)
        self.last_change = time.monotonic()
        self.marks.append((self.last_change - self.started, text))

    def mark_end(self) -> None:
        # Once per caption: the first call, from hold or from the next say, is when the step is done.
        if len(self.ends) < len(self.marks):
            now = time.monotonic() - self.started - 0.1
            # The video starts a little before the clock, so a frame needs some margin
            # after the caption appeared to show it.
            self.ends.append(max(now, self.marks[-1][0] + 1.5))

    def hold(self) -> None:
        wait = self.last_change + MIN_CAPTION_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.mark_end()


def move_to(page: Page, locator: Locator) -> None:
    locator.scroll_into_view_if_needed()
    box = locator.bounding_box()
    if box is None:
        raise DemoError("an element to click has no box")
    page.mouse.move(
        box["x"] + box["width"] / 2,
        box["y"] + box["height"] / 2,
        steps=30,
    )
    time.sleep(0.4)


def click(page: Page, locator: Locator) -> None:
    move_to(page, locator)
    locator.click()


def type_into(page: Page, locator: Locator, text: str) -> None:
    click(page, locator)
    locator.press_sequentially(text, delay=TYPE_DELAY_MS)
    time.sleep(0.5)


def fill_into(page: Page, locator: Locator, text: str) -> None:
    """A paste: the text appears at once."""
    click(page, locator)
    locator.fill(text)
    time.sleep(0.8)


# --- The story --------------------------------------------------------------------


@dataclass
class Segment:
    name: str
    webm: Path
    narrator: Narrator


def new_context(
    browser: Browser,
    out_dir: Path,
    storage_state: StorageState | None = None,
    overlay: str | None = None,
    locale: str = "en-US",
) -> BrowserContext:
    context = browser.new_context(
        viewport={"width": WIDTH, "height": HEIGHT},
        record_video_dir=str(out_dir),
        record_video_size={"width": WIDTH, "height": HEIGHT},
        storage_state=storage_state,
        locale=locale,
    )
    context.add_init_script(overlay or overlay_script())
    return context


def login(
    page: Page,
    narrator: Narrator,
    base_url: str,
    who: str,
    username: str,
    password: str,
) -> None:
    page.goto(f"{base_url}/login")
    narrator.say(page, who)
    type_into(page, page.locator("input[name=username]"), username)
    type_into(page, page.locator("input[name=password]"), password)
    click(page, page.locator("button[type=submit]"))
    page.wait_for_load_state("networkidle")


def teacher_part_one(page: Page, n: Narrator, base_url: str, database_url: str) -> int:
    """Log in, class, roster, assignment, open it. Returns the assignment id."""
    # The teacher picks English with the header switch (FR-85); the cookie then also
    # carries into the second teacher segment through the saved login state.
    page.goto(f"{base_url}/login")
    click(page, page.get_by_role("link", name="English"))
    page.wait_for_load_state("networkidle")
    login(
        page,
        n,
        base_url,
        "hintrun: coding practice with tests and AI hints. A teacher logs in",
        TEACHER_EMAIL,
        TEACHER_PASSWORD,
    )

    n.say(page, "The teacher creates a class")
    type_into(page, page.locator("#naziv"), CLASS_NAME)
    click(page, page.get_by_role("button", name="Create class"))
    page.wait_for_load_state("networkidle")
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "SELECT id FROM classes WHERE name = %s", (CLASS_NAME,)
        ).fetchone()
        if row is None:
            raise DemoError("the class was not created")
        class_id = int(row[0])
        # Python only, so students see no language picker.
        set_class_languages(conn, class_id, ["python"])
        # FR-85: this class's students see English pages and get English hints.
        set_class_ui_language(conn, class_id, "en")
        conn.commit()
    if f"/teacher/class/{class_id}" not in page.url:
        click(page, page.get_by_role("link", name=CLASS_NAME))
        page.wait_for_load_state("networkidle")

    n.say(page, "...and imports the class roster from a CSV file")
    click(
        page, page.locator("main a[href*='class=']", has_text="Import students").first
    )
    page.wait_for_load_state("networkidle")
    csv_path = Path(tempfile.mkdtemp(prefix="demo-roster-")) / "ucenici.csv"
    csv_path.write_text(ROSTER_CSV)
    page.locator("#csv").set_input_files(str(csv_path))
    time.sleep(1.0)
    click(page, page.get_by_role("button", name=re.compile("Import students")))
    page.wait_for_load_state("networkidle")
    time.sleep(1.5)
    shutil.rmtree(csv_path.parent)
    with psycopg.connect(database_url) as conn:
        # The students' first-login password change is not part of this story.
        conn.execute("UPDATE students SET must_change_password = FALSE")
        conn.commit()

    n.say(page, "Then a new Python assignment, with its tests")
    page.goto(f"{base_url}/teacher/class/{class_id}")
    click(page, page.get_by_role("link", name="New assignment").first)
    page.wait_for_load_state("networkidle")
    type_into(page, page.locator("#naslov"), ASSIGNMENT_TITLE)
    fill_into(page, page.locator("#opis"), ASSIGNMENT_DESCRIPTION.strip())
    n.say(page, "The reference solution is typed in")
    page.locator("#ref").scroll_into_view_if_needed()
    type_into(page, page.locator("#ref"), CORRECT_CODE)
    time.sleep(1.5)  # the frame for this caption must show the finished code
    n.say(page, "The tests are pasted as YAML")
    click(page, page.get_by_text("Tests from YAML"))
    fill_into(page, page.locator("#yaml-paste"), TESTS_YAML)
    click(page, page.get_by_role("button", name="Load into tests"))
    page.wait_for_load_state("networkidle")
    # Loading the tests reloads the form; the typed fields must have survived.
    if page.locator("#ref").input_value().strip() != CORRECT_CODE:
        raise DemoError("the reference solution did not survive loading the tests")
    n.say(page, "Four tests: three visible, one hidden from students")
    page.locator("#case-0-name").scroll_into_view_if_needed()
    time.sleep(1.0)
    click(page, page.locator("button.hr-btn--primary[value=save]"))
    page.wait_for_load_state("networkidle")

    n.say(page, "The assignment is opened for submissions")
    open_button = page.get_by_role("button", name="Open for submissions")
    if open_button.count():
        click(page, open_button)
        page.wait_for_load_state("networkidle")
    n.hold()
    match = re.search(r"/assignment/(\d+)", page.url)
    if match is None:
        raise DemoError(f"cannot read the assignment id from {page.url}")
    return int(match.group(1))


def student_part(page: Page, n: Narrator, base_url: str, database_url: str) -> None:
    login(
        page,
        n,
        base_url,
        "Now a student logs in",
        DEMO_STUDENT,
        DEMO_STUDENT_PASSWORD,
    )
    n.say(page, "The student opens the assignment from the class")
    click(page, page.get_by_role("link", name=CLASS_NAME).first)
    page.wait_for_load_state("networkidle")
    click(page, page.get_by_role("link", name=ASSIGNMENT_TITLE).first)
    page.wait_for_load_state("networkidle")
    time.sleep(1.5)

    n.say(page, "She writes a solution, but it has a bug")
    page.locator("#code").scroll_into_view_if_needed()
    type_into(page, page.locator("#code"), BUGGY_CODE)
    n.say(page, "and submits it")
    click(page, page.get_by_role("button", name="Submit solution"))
    submitted_at = time.monotonic()
    page.wait_for_url(re.compile(r"/results/\d+"))

    n.say(page, "The code runs in a locked-down sandbox against the teacher's tests")
    page.get_by_text("passed", exact=False).first.wait_for(timeout=RESULT_TIMEOUT_MS)
    time.sleep(1.0)
    n.say(page, "One test fails. The student can ask for a hint")
    ask = page.get_by_role("button", name="Ask for a hint")
    click(page, ask)

    n.say(page, "An LLM writes a hint: what is wrong, not the solution")
    # The shown hint has the rating buttons; the ask-for-a-hint text has the same class.
    hint = page.locator("button[name=rating][value=helpful]")
    try:
        hint.wait_for(timeout=HINT_TIMEOUT_MS)
    except Exception as error:
        raise DemoError(
            "No hint appeared (LLM failed, was too slow or the hint was rejected). "
            "Not recording a video without a hint."
        ) from error
    require_shown_hint(database_url)
    page.locator("#savet-s").scroll_into_view_if_needed()
    time.sleep(2.0)

    n.say(page, "The student rates the hint")
    click(page, page.locator("button[name=rating][value=helpful]"))
    page.wait_for_load_state("networkidle")

    n.say(page, "She fixes the bug and submits again")
    editor = page.locator("#code")
    click(page, editor)
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.press("Shift+Home")
    editor.press_sequentially(FIXED_LINE, delay=TYPE_DELAY_MS)
    wait = submitted_at + SUBMIT_COOLDOWN_S - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    click(page, page.get_by_role("button", name="Submit again"))
    page.get_by_text("4 of 4 passed").wait_for(timeout=RESULT_TIMEOUT_MS)
    n.say(page, "All tests pass")
    time.sleep(1.0)
    n.hold()


def require_shown_hint(database_url: str) -> None:
    """A hint passed the leak check. Only passed hints are shown, so this is the one on screen.

    The demo database has one student asking, so any passed hint is that one; a rejected
    first try followed by a passed retry is fine.
    """
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "SELECT count(*) FROM hints WHERE leak_check_passed"
        ).fetchone()
    if row is None or row[0] == 0:
        raise DemoError("The hint did not pass the leak check. Not recording it.")


def other_students_submit(browser: Browser, base_url: str, assignment_id: int) -> None:
    """Two classmates submit, unrecorded, so the teacher's list is not one student."""
    for (username, _, _, password), code in zip(
        STUDENTS[1:], [CORRECT_CODE, BUGGY_CODE], strict=True
    ):
        context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT})
        page = context.new_page()
        page.goto(f"{base_url}/login")
        page.fill("input[name=username]", username)
        page.fill("input[name=password]", password)
        page.click("button[type=submit]")
        page.goto(f"{base_url}/assignment/{assignment_id}")
        page.fill("#code", code)
        page.get_by_role("button", name="Submit solution").click()
        page.wait_for_url(re.compile(r"/results/\d+"))
        page.get_by_text("passed", exact=False).first.wait_for(
            timeout=RESULT_TIMEOUT_MS
        )
        context.close()


def teacher_part_two(
    page: Page, n: Narrator, base_url: str, assignment_id: int
) -> None:
    page.goto(f"{base_url}/teacher/assignment/{assignment_id}")
    n.say(page, "Back to the teacher: the class has submitted")
    n.hold()  # the caption describes this page, so stay on it before leaving
    click(page, page.get_by_role("link", name="All submissions").first)
    page.wait_for_load_state("networkidle")
    n.say(page, "Every attempt is listed, with its status and whether a hint was given")
    n.hold()
    first_attempt = page.locator("tr", has_text=DEMO_STUDENT).last
    click(page, first_attempt.locator("a").first)
    page.wait_for_load_state("networkidle")
    n.say(
        page,
        "The teacher sees the student's code, the failed test and the hint she got",
    )
    hint = page.locator(".hr-hintlog").first
    hint.scroll_into_view_if_needed()
    time.sleep(1.0)
    n.hold()


# --- Video files ------------------------------------------------------------------


def ffmpeg() -> str:
    import imageio_ffmpeg  # type: ignore[import-untyped]

    exe: str = imageio_ffmpeg.get_ffmpeg_exe()
    return exe


def run_ffmpeg(*args: str) -> None:
    result = subprocess.run(  # noqa: S603 - our own binary and paths
        [ffmpeg(), "-y", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise DemoError(f"ffmpeg failed:\n{result.stderr}")


def to_mp4(webm: Path, mp4: Path) -> None:
    run_ffmpeg(
        "-i", str(webm),
        "-vf", f"scale={WIDTH}:{HEIGHT},fps={FPS}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-preset", "medium",
        "-movflags", "+faststart", str(mp4),
    )  # fmt: skip


def concat(parts: list[Path], target: Path) -> None:
    listing = target.with_suffix(".txt")
    listing.write_text("".join(f"file '{p}'\n" for p in parts))
    run_ffmpeg("-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy",
               "-movflags", "+faststart", str(target))  # fmt: skip
    listing.unlink()


def duration_s(mp4: Path) -> float:
    result = subprocess.run(  # noqa: S603
        [ffmpeg(), "-i", str(mp4)], capture_output=True, text=True, check=False
    )
    found = re.search(r"Duration: (\d+):(\d+):([\d.]+)", result.stderr)
    if found is None:
        raise DemoError(f"cannot read the length of {mp4}")
    hours, minutes, seconds = found.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def extract_frames(segments: list[tuple[Segment, Path]], frames_dir: Path) -> None:
    """One frame per caption, taken when its step is done."""
    shutil.rmtree(frames_dir, ignore_errors=True)
    frames_dir.mkdir(parents=True)
    index = 0
    for segment, mp4 in segments:
        for offset in segment.narrator.ends:
            index += 1
            run_ffmpeg(
                "-ss", f"{offset:.2f}", "-i", str(mp4), "-frames:v", "1",
                str(frames_dir / f"{index:02d}-{segment.name}-{int(offset)}s.png"),
            )  # fmt: skip


def finish_videos(segments: list[Segment]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    mp4s: list[tuple[Segment, Path]] = []
    for segment in segments:
        mp4 = segment.webm.with_suffix(".mp4")
        to_mp4(segment.webm, mp4)
        mp4s.append((segment, mp4))
    by_name = {s.name: m for s, m in mp4s}
    concat(
        [by_name["teacher1"], by_name["teacher2"]],
        OUTPUT_DIR / "hintrun-demo-teacher.mp4",
    )
    shutil.copy(by_name["student"], OUTPUT_DIR / "hintrun-demo-student.mp4")
    concat(
        [by_name["teacher1"], by_name["student"], by_name["teacher2"]],
        OUTPUT_DIR / "hintrun-demo.mp4",
    )
    extract_frames(mp4s, OUTPUT_DIR / "frames")
    total = duration_s(OUTPUT_DIR / "hintrun-demo.mp4")
    print(f"hintrun-demo.mp4: {total:.0f} s")
    if total > MAX_VIDEO_S:
        raise DemoError(f"The video is {total:.0f} s; the limit is {MAX_VIDEO_S} s.")


def browser_env() -> dict[str, str | float | bool] | None:
    # Where the browser finds system libraries on a machine without them installed
    # (as in tests/e2e/conftest.py); given to the browser only.
    lib_path = os.environ.get("PLAYWRIGHT_LD_LIBRARY_PATH", "")
    if not lib_path:
        return None
    env: dict[str, str | float | bool] = dict(os.environ)
    env["LD_LIBRARY_PATH"] = lib_path
    return env


def record(database_url: str, base_url: str, work: Path) -> list[Segment]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(env=browser_env())
        try:
            teacher1, assignment_id, teacher_state = record_segment(
                browser, work, "teacher1", None,
                lambda page, n: teacher_part_one(page, n, base_url, database_url),
            )  # fmt: skip
            student, _, _ = record_segment(
                browser, work, "student", None,
                lambda page, n: student_part(page, n, base_url, database_url),
            )  # fmt: skip
            other_students_submit(browser, base_url, assignment_id)
            teacher2, _, _ = record_segment(
                browser, work, "teacher2", teacher_state,
                lambda page, n: teacher_part_two(page, n, base_url, assignment_id),
            )  # fmt: skip
        finally:
            browser.close()
    return [teacher1, student, teacher2]


def record_segment[T](
    browser: Browser,
    work: Path,
    name: str,
    storage_state: StorageState | None,
    body: Callable[[Page, Narrator], T],
    overlay: str | None = None,
    locale: str = "en-US",
    make_narrator: Callable[[str], Narrator] = Narrator,
) -> tuple[Segment, T, StorageState]:
    """Run body(page, narrator) in a recorded context. Returns (Segment, body's result, login state)."""
    context = new_context(browser, work / name, storage_state, overlay, locale)
    page = context.new_page()
    narrator = make_narrator(name)
    try:
        result = body(page, narrator)
        state = context.storage_state()
    finally:
        video = page.video
        context.close()  # the video file is complete only after this
    if video is None:
        raise DemoError("no video was recorded")
    return Segment(name, Path(video.path()), narrator), result, state


def print_log_tail(path: Path) -> None:
    lines = path.read_text(errors="replace").splitlines()[-LOG_TAIL_LINES:]
    print(f"--- {path.name} (last {len(lines)} lines) ---", file=sys.stderr)
    print("\n".join(lines), file=sys.stderr)


def run_recording(
    teacher: tuple[str, str, str],
    record_fn: Callable[[str, str, Path], list[Segment]],
    finish_fn: Callable[[list[Segment]], None],
) -> None:
    """The guards, the throwaway database, app and worker; then record_fn(database_url,
    base_url, work) and finish_fn(segments). Everything is cleaned up at the end."""
    load_env_file(REPO_ROOT / ".env")
    database_url = demo_database_url()
    # Cheap preconditions first, before anything is created.
    env = service_env(database_url)
    require_sandbox_images()
    work = Path(tempfile.mkdtemp(prefix="hintrun-demo-"))
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    app_log, worker_log = work / "app.log", work / "worker.log"
    processes: list[subprocess.Popen[bytes]] = []
    try:
        create_demo_database(database_url, teacher)
        with app_log.open("wb") as app_out, worker_log.open("wb") as worker_out:
            app = subprocess.Popen(  # noqa: S603
                [sys.executable, "-m", "flask", "--app", "hintrun.app:create_app()", "run",
                 "--host", "127.0.0.1", "--port", str(port), "--no-reload", "--no-debugger"],
                cwd=REPO_ROOT, env=env, stdout=app_out, stderr=subprocess.STDOUT,
            )  # fmt: skip
            processes.append(app)
            wait_for(lambda: answers(f"{base_url}/login"), "app", app, app_log)
            worker = subprocess.Popen(
                [sys.executable, "-m", "hintrun.worker"],
                cwd=REPO_ROOT, env=env, stdout=worker_out, stderr=subprocess.STDOUT,
            )  # fmt: skip
            processes.append(worker)
            wait_for(
                lambda: "worker_started" in worker_log.read_text(),
                "worker",
                worker,
                worker_log,
            )
            segments = record_fn(database_url, base_url, work)
        finish_fn(segments)
    except Exception:
        # The logs are the only way to tell an LLM failure from a changed page.
        for log in (app_log, worker_log):
            if log.exists():
                print_log_tail(log)
        raise
    finally:
        for process in processes:
            stop(process)
        try:
            drop_demo_database(database_url)
        finally:
            shutil.rmtree(work, ignore_errors=True)


def main() -> None:
    default_teacher = (TEACHER_EMAIL, TEACHER_NAME, TEACHER_PASSWORD)
    run_recording(default_teacher, record, finish_videos)
    print(f"Videos and frames are in {OUTPUT_DIR}")


if __name__ == "__main__":
    try:
        main()
    except DemoError as error:
        sys.exit(str(error))
