"""NFR-13: a worker and a sandbox image built from different runner.py versions.

The worker refuses to start, or stops once while running, instead of failing every
job. Docker is faked except in the two `malicious` tests, which use the real image.
"""

import hashlib
import importlib.util
import logging
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import psycopg
import pytest
from db_helpers import insert_submission
from sandbox_helpers import PYTHON_IMAGE, PYTHON_PROGRAM
from test_worker import (
    TEST_FILE,
    FakeSandbox,
    RecordingReady,
    _claim,
    _default_results,
    _submission,
)

from hintrun import runner, worker
from hintrun.config import SandboxConfig, Settings, load_settings, sandbox_images
from hintrun.db_queue import ClaimedJob, release_job
from hintrun.runner import CaseInput, RunRequest, RunResult
from hintrun.sandbox import (
    RUNNER_HASH_LABEL,
    RunnerMismatch,
    SandboxError,
    check_runner_version,
    run_submission,
    runner_sha256,
)
from hintrun.worker import (
    EXIT_RUNNER_MISMATCH,
    RunnerGuard,
    claim_and_run_one,
    exit_if_image_differs,
)

REPO_ROOT = Path(__file__).parent.parent
WORKER_HASH = "a" * 64
IMAGE_HASH = "b" * 64


def _load_build_script() -> ModuleType:
    path = REPO_ROOT / "scripts" / "build_sandbox_images.py"
    spec = importlib.util.spec_from_file_location("build_sandbox_images", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_sandbox_images = _load_build_script()


@pytest.fixture
def settings() -> Settings:
    return load_settings(REPO_ROOT / "config.toml")


@pytest.fixture
def commited_conn(db_url: str) -> Iterator[psycopg.Connection]:
    conn = psycopg.connect(db_url)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.execute("TRUNCATE teachers, students CASCADE")
        conn.commit()
        conn.close()


def mismatch_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    found = []
    for record in caplog.records:
        if getattr(record, "event", None) == "sandbox_image_mismatch":
            assert not record.dropped, record.dropped  # type: ignore[attr-defined]
            found.append(record.fields)  # type: ignore[attr-defined]
    return found


def event_fields(caplog: pytest.LogCaptureFixture, event: str) -> dict[str, Any]:
    matching = [r for r in caplog.records if getattr(r, "event", None) == event]
    assert len(matching) == 1, f"{event} logged {len(matching)} times"
    return matching[0].fields  # type: ignore[attr-defined, no-any-return]


# --- Reading the label (Docker faked) --------------------------------------------------


class FakeDocker:
    """Stands in for subprocess.run; records commands, answers like the Docker CLI."""

    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], **kwargs: object) -> Any:
        self.commands.append(command)
        return subprocess.CompletedProcess(command, self.returncode, self.stdout, "")


def test_the_worker_hashes_runner_and_harness_like_cat_and_sha256sum() -> None:
    # `cat runner.py flask_harness.py | sha256sum` (ticket 057: the harness too).
    package = REPO_ROOT / "src" / "hintrun"
    both = (package / "runner.py").read_bytes() + (
        package / "flask_harness.py"
    ).read_bytes()

    assert runner_sha256() == hashlib.sha256(both).hexdigest()


def test_a_changed_harness_changes_the_hash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    package = REPO_ROOT / "src" / "hintrun"
    for name in ("runner.py", "flask_harness.py"):
        (tmp_path / name).write_bytes((package / name).read_bytes())
    monkeypatch.setattr(runner, "__file__", str(tmp_path / "runner.py"))
    before = runner_sha256()

    with (tmp_path / "flask_harness.py").open("a") as harness:
        harness.write("# a comment-only change still needs a rebuild (D53)\n")

    assert (
        before
        == hashlib.sha256(
            (package / "runner.py").read_bytes()
            + (package / "flask_harness.py").read_bytes()
        ).hexdigest()
    )
    assert runner_sha256() != before


def test_a_stale_flask_image_stops_the_worker(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    # The committed profiles: python and nasm match, flask was built from an older
    # harness, so its label differs.
    def docker(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        image = command[-1]
        label = IMAGE_HASH if image == "hintrun-sandbox-flask" else WORKER_HASH
        return subprocess.CompletedProcess(command, 0, stdout=label + "\n", stderr="")

    patch_main(monkeypatch, settings, [])
    monkeypatch.setattr(subprocess, "run", docker)
    caplog.set_level(logging.INFO)

    with pytest.raises(SystemExit) as exited:
        worker.main()

    assert exited.value.code == EXIT_RUNNER_MISMATCH
    [event] = mismatch_events(caplog)
    assert event["image"] == "hintrun-sandbox-flask"
    assert event["reason"] == "label_differs"


def test_the_image_build_labels_every_image_with_the_same_hash() -> None:
    # `make sandbox-image` runs scripts/build_sandbox_images.py (D53, D55).
    makefile = (REPO_ROOT / "Makefile").read_text()
    command = build_sandbox_images.build_command(
        "python", "img", sandbox_sha256=runner_sha256()
    )

    assert "scripts/build_sandbox_images.py" in makefile
    assert build_sandbox_images.runner_sha256 is runner_sha256
    # The build hashes the tree it builds from; here that is the imported package.
    assert build_sandbox_images.PACKAGE_DIR == REPO_ROOT / "src" / "hintrun"
    assert runner_sha256(build_sandbox_images.PACKAGE_DIR) == runner_sha256()
    label = command[command.index("--label") + 1]
    assert label == f"{RUNNER_HASH_LABEL}={runner_sha256()}"
    assert command[command.index("--file") + 1].endswith("sandbox/python.Dockerfile")


def test_every_configured_image_has_a_dockerfile() -> None:
    settings = load_settings(REPO_ROOT / "config.toml")

    for language in build_sandbox_images.images_to_build(settings.languages).values():
        assert build_sandbox_images.dockerfile_for(language).is_file(), language


def test_an_image_two_profiles_share_is_built_once_from_the_first() -> None:
    # FR-83: c and cpp run in one image, built from sandbox/c.Dockerfile.
    settings = load_settings(REPO_ROOT / "config.toml")

    images = build_sandbox_images.images_to_build(settings.languages)

    assert images == {
        "hintrun-sandbox-python": "python",
        "hintrun-sandbox-nasm": "nasm",
        "hintrun-sandbox-gcc": "c",
        "hintrun-sandbox-flask": "flask",
    }


def test_a_matching_label_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", FakeDocker(stdout=WORKER_HASH + "\n"))

    assert check_runner_version("hintrun-sandbox", WORKER_HASH) is None


def test_the_label_is_read_without_pulling_or_starting_a_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker = FakeDocker(stdout=WORKER_HASH)
    monkeypatch.setattr(subprocess, "run", docker)

    check_runner_version("hintrun-sandbox", WORKER_HASH)

    [command] = docker.commands
    assert command[:3] == ["docker", "image", "inspect"]
    assert RUNNER_HASH_LABEL in " ".join(command)
    assert command[-1] == "hintrun-sandbox"


def test_a_different_label_is_a_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", FakeDocker(stdout=IMAGE_HASH + "\n"))

    assert check_runner_version("hintrun-sandbox", WORKER_HASH) == RunnerMismatch(
        reason="label_differs", image_runner_sha256=IMAGE_HASH
    )


# Docker prints an empty line for a missing label, "<no value>" when there are none.
@pytest.mark.parametrize("printed", ["\n", "<no value>\n"])
def test_a_missing_label_is_a_mismatch(
    monkeypatch: pytest.MonkeyPatch, printed: str
) -> None:
    monkeypatch.setattr(subprocess, "run", FakeDocker(stdout=printed))

    assert check_runner_version("hintrun-sandbox", WORKER_HASH) == RunnerMismatch(
        reason="label_missing", image_runner_sha256=None
    )


def test_a_missing_image_is_a_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", FakeDocker(returncode=1))

    mismatch = check_runner_version("hintrun-sandbox", WORKER_HASH)

    assert mismatch is not None and mismatch.reason == "image_unreadable"


def test_a_missing_docker_is_a_mismatch_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_docker(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "run", no_docker)

    mismatch = check_runner_version("hintrun-sandbox", WORKER_HASH)

    assert mismatch is not None and mismatch.reason == "image_unreadable"


# --- At startup ------------------------------------------------------------------------


def test_startup_with_a_mismatch_logs_once_and_exits_non_zero(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(subprocess, "run", FakeDocker(stdout=IMAGE_HASH))
    caplog.set_level(logging.INFO)

    with pytest.raises(SystemExit) as exited:
        exit_if_image_differs(RunnerGuard(["hintrun-sandbox"], WORKER_HASH))

    assert exited.value.code == EXIT_RUNNER_MISMATCH != 0
    assert mismatch_events(caplog) == [
        {
            "reason": "label_differs",
            "image": "hintrun-sandbox",
            "worker_runner": WORKER_HASH[:12],
            "image_runner": IMAGE_HASH[:12],
            "fix": "make_sandbox-image",
        }
    ]


def test_startup_with_a_matching_label_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(subprocess, "run", FakeDocker(stdout=WORKER_HASH))

    exit_if_image_differs(RunnerGuard(["hintrun-sandbox"], WORKER_HASH))

    assert mismatch_events(caplog) == []


def test_every_configured_image_is_checked_and_the_wrong_one_is_named(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # One image per language (D55): a stale second image must stop the worker too.
    inspected: list[str] = []

    def docker(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        image = command[-1]
        inspected.append(image)
        label = WORKER_HASH if image == "img-python" else IMAGE_HASH
        return subprocess.CompletedProcess(command, 0, stdout=label + "\n", stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    caplog.set_level(logging.INFO)

    with pytest.raises(SystemExit):
        exit_if_image_differs(RunnerGuard(["img-python", "img-nasm"], WORKER_HASH))

    assert inspected == ["img-python", "img-nasm"]
    [event] = mismatch_events(caplog)
    assert event["image"] == "img-nasm"
    assert event["reason"] == "label_differs"


def test_the_worker_checks_the_image_of_every_profile(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    second = settings.languages["python"].model_copy(update={"image": "img-second"})
    settings = settings.model_copy(
        update={"languages": {**settings.languages, "second": second}}
    )
    patch_main(monkeypatch, settings, [])
    inspected: list[str] = []

    def docker(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        inspected.append(command[-1])
        return subprocess.CompletedProcess(command, 0, stdout=WORKER_HASH, stderr="")

    def no_threads(*args: object) -> None:
        raise SystemExit("stop before the threads")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(worker, "start_threads", no_threads)

    with pytest.raises(SystemExit):
        worker.main()

    # Each image once, however many profiles share it (c and cpp).
    every_image = list(
        dict.fromkeys(profile.image for profile in settings.languages.values())
    )
    assert every_image[-1] == "img-second"
    assert sandbox_images(settings) == every_image
    assert inspected == every_image


def patch_main(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, cleanups: list[str]
) -> None:
    """Everything main() touches outside this module, except the version check."""
    monkeypatch.setattr(worker, "load_settings", lambda: settings)
    monkeypatch.setattr(worker, "configure_logging", lambda config: None)
    monkeypatch.setattr(worker, "build_provider", lambda config: None)
    # CI has no OPENAI_API_KEY; locally .env hid that this one was unpatched.
    monkeypatch.setattr(worker, "build_draft_provider", lambda settings: None)
    monkeypatch.setattr(worker, "runner_sha256", lambda: WORKER_HASH)
    monkeypatch.setattr(worker, "remove_leftover_containers", cleanups.append)

    def remove_ready() -> int:
        cleanups.append("ready containers")
        return 0

    monkeypatch.setattr(worker, "remove_ready_containers", remove_ready)
    # main's exits set it; a fresh one keeps it from stopping later tests' job loops.
    monkeypatch.setattr(worker, "STOPPING", threading.Event())
    # No signal handlers in the test process (test_worker covers them).
    monkeypatch.setattr(worker, "remove_ready_containers_on_stop", lambda: None)
    # No LISTEN connection to whatever DATABASE_URL names (test_wakeup covers it).
    monkeypatch.setattr(worker, "start_listener", lambda settings, stop: None)


def test_a_worker_with_a_mismatch_starts_no_thread_and_claims_no_job(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    cleanups: list[str] = []
    patch_main(monkeypatch, settings, cleanups)
    monkeypatch.setattr(subprocess, "run", FakeDocker(stdout="<no value>"))

    def no_threads(*args: object) -> None:
        raise AssertionError("a job or hint thread was started")

    monkeypatch.setattr(worker, "start_threads", no_threads)

    with pytest.raises(SystemExit) as exited:
        worker.main()

    assert exited.value.code == EXIT_RUNNER_MISMATCH
    # Containers that killed threads left behind go even in a restart loop.
    assert cleanups == [settings.sandbox.owner_label]


def test_a_job_thread_that_finds_a_mismatch_stops_the_whole_worker(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cleanups: list[str] = []
    patch_main(monkeypatch, settings, cleanups)
    monkeypatch.setattr(subprocess, "run", FakeDocker(stdout=WORKER_HASH))

    def job_loop_that_finds_a_mismatch(
        s: Settings, guard: RunnerGuard, draft_llm: object
    ) -> None:
        guard.stop(RunnerMismatch("label_differs", IMAGE_HASH))

    monkeypatch.setattr(worker, "job_loop", job_loop_that_finds_a_mismatch)

    with pytest.raises(SystemExit) as exited:
        worker.main()

    assert exited.value.code == EXIT_RUNNER_MISMATCH
    # One line for the whole worker, not one per job thread.
    assert len(mismatch_events(caplog)) == 1
    # A thread still busy after the wait leaves no ready container behind (NFR-18).
    assert cleanups == [settings.sandbox.owner_label, "ready containers"]
    assert worker.STOPPING.is_set()


def test_a_worker_whose_thread_died_removes_the_ready_containers_before_exiting(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    cleanups: list[str] = []
    patch_main(monkeypatch, settings, cleanups)
    monkeypatch.setattr(subprocess, "run", FakeDocker(stdout=WORKER_HASH))

    def job_loop_that_dies(
        s: Settings, guard: RunnerGuard, draft_llm: Any = None
    ) -> None:
        return  # a thread that ended without a mismatch: it died

    monkeypatch.setattr(worker, "job_loop", job_loop_that_dies)

    with pytest.raises(SystemExit) as exited:
        worker.main()

    assert exited.value.code == 1
    assert cleanups == [settings.sandbox.owner_label, "ready containers"]


# --- While running ---------------------------------------------------------------------


class GuardWithFakeCheck(RunnerGuard):
    """A guard whose `docker image inspect` is a counter with a fixed answer."""

    def __init__(self, answer: RunnerMismatch | None) -> None:
        super().__init__(["hintrun-sandbox"], WORKER_HASH)
        self.answer = answer
        self.checks = 0

    def check(self) -> RunnerMismatch | None:
        self.checks += 1
        return self.answer


def rejecting_sandbox(
    settings: object, image: str, request: RunRequest, ready: object = None
) -> list[RunResult]:
    raise SandboxError("sandbox ended without results")


def claimed(conn: psycopg.Connection) -> ClaimedJob:
    insert_submission(conn, TEST_FILE)
    conn.commit()
    return _claim(conn)


def attempts_of(conn: psycopg.Connection, submission_id: int) -> int:
    row = conn.execute(
        "SELECT attempts FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def run_one_round(
    conn: psycopg.Connection, settings: Settings, guard: RunnerGuard
) -> int:
    """Queue one submission and let the job loop take one round. Returns its id."""
    submission_id, _ = insert_submission(conn, TEST_FILE)
    conn.commit()
    claim_and_run_one(conn, settings, guard)
    return submission_id


def test_a_rejected_request_with_a_mismatch_hands_the_job_back_uncharged(
    commited_conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(worker, "run_submission", rejecting_sandbox)
    guard = GuardWithFakeCheck(RunnerMismatch("label_differs", IMAGE_HASH))
    caplog.set_level(logging.INFO)

    submission_id = run_one_round(commited_conn, settings, guard)

    # Not failed for the student, and the attempt is given back.
    assert _submission(commited_conn, submission_id) == ("queued", None)
    assert attempts_of(commited_conn, submission_id) == 0
    assert guard.stopped.is_set()
    assert len(mismatch_events(caplog)) == 1
    assert event_fields(caplog, "job_released") == {
        "submission_id": submission_id,
        "reason": "sandbox_image_mismatch",
    }
    assert not [r for r in caplog.records if getattr(r, "event", "") == "job_error"]


def test_a_mismatch_starts_no_next_container_and_removes_the_ready_one(
    commited_conn: psycopg.Connection,
    settings: Settings,
    db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The job thread's own loop, on the test database.
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(worker, "run_submission", rejecting_sandbox)
    made: list[RecordingReady] = []

    def recording_ready(sandbox_settings: SandboxConfig) -> RecordingReady:
        made.append(RecordingReady(commited_conn, settings))
        return made[-1]

    monkeypatch.setattr(worker, "ReadyContainers", recording_ready)
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    guard = GuardWithFakeCheck(RunnerMismatch("label_differs", IMAGE_HASH))

    worker.job_loop(settings, guard)

    # NFR-13: the stale image's container goes, and none is started from it.
    assert guard.stopped.is_set()
    assert [ready.calls for ready in made] == [["close"]]


def test_the_next_thread_with_a_rejection_does_not_check_or_log_again(
    commited_conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(worker, "run_submission", rejecting_sandbox)
    guard = GuardWithFakeCheck(RunnerMismatch("label_differs", IMAGE_HASH))

    # The same job again, as another thread whose run was already in the sandbox.
    submission_id = run_one_round(commited_conn, settings, guard)
    claim_and_run_one(commited_conn, settings, guard)

    assert guard.checks == 1
    assert len(mismatch_events(caplog)) == 1
    assert _submission(commited_conn, submission_id) == ("queued", None)
    assert attempts_of(commited_conn, submission_id) == 0


def test_a_rejected_request_with_a_matching_label_is_an_ordinary_sandbox_error(
    commited_conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Docker or the student's program broke the run, not a version change.
    monkeypatch.setattr(worker, "run_submission", rejecting_sandbox)
    guard = GuardWithFakeCheck(answer=None)

    submission_id = run_one_round(commited_conn, settings, guard)

    assert guard.checks == 1
    assert not guard.stopped.is_set()
    # As before this ticket: the lease expires and the job is retried.
    assert _submission(commited_conn, submission_id) == ("running", None)
    assert attempts_of(commited_conn, submission_id) == 1
    assert event_fields(caplog, "job_error")["reason"] == "SandboxError"
    assert mismatch_events(caplog) == []


def test_an_image_docker_cannot_show_while_running_is_the_ordinary_retry(
    commited_conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A timeout or a busy daemon proves nothing about the version.
    monkeypatch.setattr(worker, "run_submission", rejecting_sandbox)
    guard = GuardWithFakeCheck(RunnerMismatch("image_unreadable", None))

    submission_id = run_one_round(commited_conn, settings, guard)

    assert not guard.stopped.is_set()
    assert _submission(commited_conn, submission_id) == ("running", None)
    assert attempts_of(commited_conn, submission_id) == 1
    assert event_fields(caplog, "job_error")["reason"] == "SandboxError"
    assert mismatch_events(caplog) == []


def test_a_released_job_measures_its_queue_wait_from_the_next_claim(
    commited_conn: psycopg.Connection,
) -> None:
    job = claimed(commited_conn)

    assert release_job(commited_conn, job.id, job.attempts) is True
    commited_conn.commit()

    row = commited_conn.execute(
        "SELECT started_at, locked_until FROM submissions WHERE id = %s", (job.id,)
    ).fetchone()
    assert row == (None, None)


def test_with_matching_versions_a_job_costs_no_extra_docker_call(
    commited_conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker, "run_submission", FakeSandbox(_default_results()))
    guard = GuardWithFakeCheck(answer=None)

    submission_id = run_one_round(commited_conn, settings, guard)

    assert _submission(commited_conn, submission_id)[0] == "done"
    assert guard.checks == 0


def test_release_changes_nothing_once_the_job_was_claimed_again(
    commited_conn: psycopg.Connection,
) -> None:
    job = claimed(commited_conn)
    commited_conn.execute(
        "UPDATE submissions SET attempts = attempts + 1 WHERE id = %s", (job.id,)
    )
    commited_conn.commit()

    assert release_job(commited_conn, job.id, job.attempts) is False
    commited_conn.commit()
    assert _submission(commited_conn, job.id) == ("running", None)


# --- The real image (`make sandbox-image`, then `pytest -m malicious`) -----------------


@pytest.fixture
def sandbox_settings(sandbox_owner_label: str) -> SandboxConfig:
    return load_settings(REPO_ROOT / "config.toml").sandbox.model_copy(
        update={"owner_label": sandbox_owner_label}
    )


@pytest.mark.malicious
def test_the_built_image_carries_this_checkouts_runner_hash(
    sandbox_settings: SandboxConfig,
) -> None:
    for image in sandbox_images(load_settings(REPO_ROOT / "config.toml")):
        assert check_runner_version(image, runner_sha256()) is None


@pytest.mark.malicious
def test_a_runner_that_rejects_the_request_is_a_sandbox_error(
    sandbox_settings: SandboxConfig,
) -> None:
    # What an image with another request format answers. A limit of 0 is the easiest
    # rejected request to send from here; the worker then reads the label.
    request = RunRequest(
        code="print(1)",
        time_limit_ms=0,
        memory_limit_mb=64,
        output_limit_kb=512,
        cases=[CaseInput(name="case0", input="")],
        program=PYTHON_PROGRAM,
    )

    with pytest.raises(SandboxError):
        run_submission(sandbox_settings, PYTHON_IMAGE, request)


def test_a_real_mismatch_of_a_later_image_wins_over_an_unreadable_first_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A busy daemon on the first image must not hide a stale second one: only a real
    # mismatch stops a running worker (confirm_mismatch).
    inspected: list[str] = []

    def docker(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        image = command[-1]
        inspected.append(image)
        if image == "img-busy":
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="")
        return subprocess.CompletedProcess(command, 0, stdout=IMAGE_HASH, stderr="")

    monkeypatch.setattr(subprocess, "run", docker)
    guard = RunnerGuard(["img-busy", "img-stale"], WORKER_HASH)

    assert guard.check() == RunnerMismatch("label_differs", IMAGE_HASH, "img-stale")
    assert inspected == ["img-busy", "img-stale"]
    assert guard.confirm_mismatch() is True


def test_only_unreadable_images_report_the_first_unreadable_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subprocess, "run", FakeDocker(returncode=1))
    guard = RunnerGuard(["img-a", "img-b"], WORKER_HASH)

    assert guard.check() == RunnerMismatch("image_unreadable", None, "img-a")
    assert guard.confirm_mismatch() is False


def test_the_image_build_reads_the_config_the_worker_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.toml"
    text = (REPO_ROOT / "config.toml").read_text()
    config.write_text(text.replace('"hintrun-sandbox-python"', '"img-from-env-config"'))
    monkeypatch.setenv("HINTRUN_CONFIG", str(config))
    built: list[list[str]] = []

    def docker(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        built.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(build_sandbox_images.subprocess, "run", docker)

    assert build_sandbox_images.main() == 0
    tags = [command[command.index("--tag") + 1] for command in built]
    assert tags == [
        "img-from-env-config",
        "hintrun-sandbox-nasm",
        "hintrun-sandbox-gcc",
        "hintrun-sandbox-flask",
    ]
