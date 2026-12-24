"""Browser tests: the real app and the real worker, each its own process, on a fresh database.

`make e2e` runs them. Nothing here is shared with another run: the database is this
worktree's test database with `_e2e` before `_test`, the port is a free one, and the
worker's sandbox containers carry an owner label, so its startup cleanup removes only
its own (sandbox.owner_label). Needs Docker, the sandbox image and Playwright's browsers.
"""

import ctypes
import itertools
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO

import psycopg
import pytest
from conftest import say_outside_capture
from fresh_db import fresh_database, worker_database_url
from playwright.sync_api import Browser, Page, Playwright, expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from web_helpers import seed_student

from hintrun.config import load_settings, sandbox_images
from hintrun.db_classes import enroll_student
from hintrun.sandbox import remove_leftover_containers

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_SCRIPT = REPO_ROOT / "scripts" / "seed_dev.py"
WORKER_SCRIPT = Path(__file__).parent / "fake_llm_worker.py"
STARTUP_TIMEOUT_S = 20
WORKER_READY_EVENT = "worker_started"
STUDENT_PASSWORD = "e2e-lozinka"  # an invented account in a throwaway database
# The seed's class (scripts/seed_dev.py restarts ids, so it is always 1).
SEEDED_CLASS_ID = 1
# scripts/seed_dev.py prints this login; a fake account in a throwaway database.
TEACHER_EMAIL = "nastavnik@example.com"
TEACHER_PASSWORD = "nastavnik-demo"
# FR-95: the waitlist is open only with a data holder configured. Invented.
WAITLIST_HOLDER_NAME = "Petar Izmišljeni"
WAITLIST_HOLDER_EMAIL = "lista@primer.test"
# A made-up profile after Python and NASM, for a language the editor does not know
# (plain text). It runs like Python, in the Python image (so the worker's image check
# passes), with no upload endings of its own, no highlighting and no hints. e2e_config
# adds the image: the python profile's, also when HINTRUN_LANGUAGES__PYTHON__IMAGE
# names a worktree's own image.
FAKE_PROFILE = """
[languages.fakelang]
label = "fakelang"
test_kind = "stdin"
hint_prompt = ""
hint_prompt_en = ""
leak_rules = "python"
error_style = ""
crash_notes = ""
banned_names_check = ""
min_memory_limit_mb = 8
source_file = "solution.py"
run_command = ["python3", "{source}"]
baseline_command = ["python3", "-c", "import sys; print('ready', flush=True); sys.stdin.read()"]
"""
# Optional: where the browsers find system libraries on a machine without them
# installed (no sudo). Given to the browser processes only, not to the app or the worker.
LD_PATH_ENV_VAR = "PLAYWRIGHT_LD_LIBRARY_PATH"
PR_SET_PDEATHSIG = 1  # linux/prctl.h


@dataclass(frozen=True)
class Student:
    username: str
    password: str


@dataclass(frozen=True)
class RunningWorker:
    process: subprocess.Popen[bytes]
    log_path: Path

    def require_alive(self) -> None:
        if self.process.poll() is not None:
            pytest.fail(f"worker exited:\n{self.log_path.read_text()}")

    @contextmanager
    def paused(self) -> Iterator[None]:
        """Freeze the worker, so a test can see the page wait before the result comes.

        Without it the worker can finish before the results page has loaded, and a
        page that never refreshes itself would still pass.
        """
        self.require_alive()
        self.process.send_signal(signal.SIGSTOP)
        try:
            yield
        finally:
            self.process.send_signal(signal.SIGCONT)


def e2e_database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        raise RuntimeError("TEST_DATABASE_URL is not set. Run through `make e2e`.")
    name = str(conninfo_to_dict(url).get("dbname", ""))
    # Its own database, so `make check` on the same worktree can run at the same time.
    own = make_conninfo(url, dbname=name.removesuffix("_test") + "_e2e_test")
    # Under pytest-xdist (`make e2e` with workers) each worker has its own database, app
    # and worker process, so no test shares rows or a queue with another worker's.
    return worker_database_url(own, os.environ.get("PYTEST_XDIST_WORKER"))


def free_port() -> int:
    # Another process could take the port between here and the app's bind; on a dev
    # machine that is rare enough, and the app's start would fail loudly.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def e2e_config(owner_label: str) -> Path:
    """config.toml plus FAKE_PROFILE, written once per run (the label is the run's)."""
    path = Path(tempfile.gettempdir()) / f"hintrun-e2e-{owner_label}.toml"
    config = REPO_ROOT / "config.toml"
    python_image = load_settings(config).languages["python"].image
    # The last table is FAKE_PROFILE's, so this key is its own.
    image_line = f"image = {json.dumps(python_image)}\n"
    path.write_text(config.read_text() + FAKE_PROFILE + image_line)
    return path


def service_env(database_url: str, owner_label: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "DATABASE_URL": database_url,
            "FLASK_SECRET_KEY": "e2e-" + "x" * 32,
            # Plain http on localhost: a Secure cookie would never come back.
            "SESSION_COOKIE_SECURE": "false",
            "HINTRUN_SANDBOX__OWNER_LABEL": owner_label,
            "HINTRUN_CONFIG": str(e2e_config(owner_label)),
            # An invented data holder, so the landing page shows the waitlist form.
            "HINTRUN_WAITLIST__HOLDER_NAME": WAITLIST_HOLDER_NAME,
            "HINTRUN_WAITLIST__HOLDER_EMAIL": WAITLIST_HOLDER_EMAIL,
            # The stub agent's fixed example: the browser tests are about the pages,
            # and the canned LLM cannot play the graph agent's several prompts.
            "HINTRUN_DRAFTS__AGENT": "stub",
        }
    )
    # Hints come from the canned LLM; a real key must never be used by a test.
    env.pop("OPENAI_API_KEY", None)
    return env


def die_with_parent() -> None:
    """Ask Linux to kill this child when the test process dies. A run stopped with
    SIGTERM skips the fixtures' cleanup, and its app and worker would keep running."""
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL)


def start_process(
    command: list[str], env: dict[str, str], log: IO[bytes]
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        command,
        cwd=REPO_ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        preexec_fn=die_with_parent,  # noqa: PLW1509
    )


def stop_process(process: subprocess.Popen[bytes]) -> None:
    process.send_signal(signal.SIGCONT)  # a paused worker cannot handle SIGTERM
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def wait_until_up(url: str, process: subprocess.Popen[bytes], log_path: Path) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            pytest.fail(f"app exited at startup:\n{log_path.read_text()}")
        try:
            with urllib.request.urlopen(url, timeout=1):  # noqa: S310 - our own localhost
                return
        # OSError covers a refused connection and a read that timed out.
        except (urllib.error.URLError, OSError):
            time.sleep(0.2)
    pytest.fail(f"app did not answer {url} in {STARTUP_TIMEOUT_S} s")


def wait_until_worker_started(worker: RunningWorker) -> None:
    # The worker logs this after its startup cleanup, once its threads run.
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    while time.monotonic() < deadline:
        worker.require_alive()
        if WORKER_READY_EVENT in worker.log_path.read_text():
            return
        time.sleep(0.2)
    pytest.fail(
        f"worker did not start in {STARTUP_TIMEOUT_S} s:\n{worker.log_path.read_text()}"
    )


def require_sandbox_image() -> None:
    for image in sandbox_images(load_settings(REPO_ROOT / "config.toml")):
        found = subprocess.run(
            ["docker", "image", "inspect", image], capture_output=True, check=False
        )
        if found.returncode != 0:
            pytest.fail(f"sandbox image {image} not found: run `make sandbox-image`")


@pytest.fixture(scope="session")
def e2e_db(pytestconfig: pytest.Config) -> Iterator[str]:
    with fresh_database(e2e_database_url(), say_outside_capture(pytestconfig)) as url:
        env = dict(os.environ, DATABASE_URL=url)
        seeded = subprocess.run(
            [sys.executable, str(SEED_SCRIPT)],
            cwd=REPO_ROOT,
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        if seeded.returncode != 0:
            pytest.fail(f"seed_dev.py failed:\n{seeded.stdout}\n{seeded.stderr}")
        # The seeded class stays Python only, so its students see the pages as a
        # one-language school does (no picker). test_languages.py makes its own.
        with psycopg.connect(url) as conn:
            conn.execute(
                "UPDATE classes SET languages = '{python}' WHERE id = %s",
                (SEEDED_CLASS_ID,),
            )
        yield url


@pytest.fixture(scope="session")
def worker(
    e2e_db: str, sandbox_owner_label: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[RunningWorker]:
    require_sandbox_image()
    log_path = tmp_path_factory.mktemp("worker") / "worker.log"
    with log_path.open("wb") as log:
        process = start_process(
            [sys.executable, str(WORKER_SCRIPT)],
            service_env(e2e_db, sandbox_owner_label),
            log,
        )
        running = RunningWorker(process, log_path)
        try:
            wait_until_worker_started(running)
            yield running
        finally:
            stop_process(process)
            remove_leftover_containers(sandbox_owner_label)


@pytest.fixture(scope="session")
def base_url(
    e2e_db: str, sandbox_owner_label: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[str]:
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    log_path = tmp_path_factory.mktemp("app") / "app.log"
    with log_path.open("wb") as log:
        process = start_process(
            [
                sys.executable,
                "-m",
                "flask",
                "--app",
                "hintrun.app:create_app()",
                "run",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-reload",
                "--no-debugger",
            ],
            service_env(e2e_db, sandbox_owner_label),
            log,
        )
        try:
            wait_until_up(f"{url}/login", process, log_path)
            yield url
        finally:
            stop_process(process)


_usernames = (f"2526-1e-{n:02d}" for n in itertools.count(1))


@pytest.fixture
def student(e2e_db: str) -> Student:
    """A new student in the seeded class, one per test.

    One per test because of the submit cooldown (FR-12): two tests as the same student
    within 10 s would be refused.
    """
    username = next(_usernames)
    with psycopg.connect(e2e_db) as conn:
        # Already past the forced password change (D46), as in the other page tests.
        student_id = seed_student(conn, username, STUDENT_PASSWORD)
        enroll_student(conn, student_id, SEEDED_CLASS_ID)
    return Student(username, STUDENT_PASSWORD)


@pytest.fixture(scope="session")
def playwright() -> Iterator[Playwright]:
    with sync_playwright() as instance:
        yield instance


def browser_env() -> dict[str, str | float | bool] | None:
    lib_path = os.environ.get(LD_PATH_ENV_VAR, "")
    if not lib_path:
        return None
    env: dict[str, str | float | bool] = dict(os.environ)
    env["LD_LIBRARY_PATH"] = lib_path
    return env


@pytest.fixture(scope="session", params=["chromium", "firefox-blocked-refresh"])
def launched_browser(
    request: pytest.FixtureRequest, playwright: Playwright
) -> Iterator[Browser]:
    """Chromium, and Firefox with meta refresh blocked (the teacher's browser, 022).

    Launched once per session and browser (not per test: launching costs 0.2 s in
    Chromium and 1 s in Firefox). Tests get a fresh context each, see `browser`.
    """
    env = browser_env()
    if request.param == "chromium":
        launched = playwright.chromium.launch(env=env)
    else:
        launched = playwright.firefox.launch(
            env=env, firefox_user_prefs={"accessibility.blockautorefresh": True}
        )
    try:
        yield launched
    finally:
        launched.close()


@pytest.fixture
def browser(launched_browser: Browser) -> Iterator[Browser]:
    """The session's browser. Every context a test opens (also through new_page) is
    closed after it, so cookies, storage and pages never reach the next test."""
    try:
        yield launched_browser
    finally:
        for context in launched_browser.contexts:
            context.close()


def login(page: Page, base_url: str, username: str, password: str) -> None:
    page.goto(f"{base_url}/login")
    page.fill("input[name=username]", username)
    page.fill("input[name=password]", password)
    page.click("button[type=submit]")
    # Wait for the login to land: a goto now would cancel the POST.
    page.wait_for_url(lambda url: "/login" not in url)


def ask_for_hint(page: Page) -> None:
    """Press "Zatraži savet" once and see the request taken: the "being written" box or
    the hint. A press is never lost to a swap of the result page (ticket 185), so there
    is no second try."""
    page.get_by_role("button", name="Zatraži savet").click()
    expect(page.locator("#savet-w, #savet-s").first).to_be_visible(timeout=15000)


def fill_editor(page: Page, field: str, text: str) -> None:
    """Replace the text of the CodeMirror editor on the textarea `field` (a selector
    such as "#sql"; tickets 103 and 104). The textarea is hidden and only follows the
    editor. Pasting in one go (insert_text) is how a paste arrives, so the editor's
    auto-indent does not add to the text."""
    frame = page.locator(field).locator(
        "xpath=ancestor::*[contains(@class, 'hr-editor__frame')]"
    )
    content = frame.locator(".cm-content")
    content.click()
    # Keys go to whatever has focus; on a loaded machine Firefox applies the click's
    # focus a moment late and the first keys were lost.
    expect(content).to_be_focused()
    page.keyboard.press("Control+A")
    if text:
        page.keyboard.insert_text(text)
    else:
        page.keyboard.press("Delete")


def fill_code(page: Page, text: str) -> None:
    """Type `text` into the students' code editor, replacing what is there."""
    fill_editor(page, "#code", text)


def code_text(page: Page) -> str:
    """The text the students' editor holds, read from the form field behind it."""
    return page.locator("textarea[name=code]").input_value()


def token_colour(page: Page, token: str, field: str = "") -> str:
    """The colour of the first piece of the editor's text that is exactly `token`.
    `field` (a textarea selector such as "#sql") picks the editor on a page with several."""
    return str(
        page.evaluate(
            """([token, field]) => {
          const root = field ? document.querySelector(field).closest('.hr-editor') : document;
          const spans = root.querySelectorAll('.hr-editor__cm .cm-line span');
          for (const span of spans) {
            if (span.children.length === 0 && span.textContent === token) {
              return getComputedStyle(span).color;
            }
          }
          return '';
        }""",
            [token, field],
        )
    )


def design_colour(page: Page, name: str) -> str:
    """What the design token `name` (for example --code-keyword) is right now."""
    return str(
        page.evaluate(
            """(name) => {
          const probe = document.createElement('i');
          probe.style.color = 'var(' + name + ')';
          document.body.appendChild(probe);
          const colour = getComputedStyle(probe).color;
          probe.remove();
          return colour;
        }""",
            name,
        )
    )
