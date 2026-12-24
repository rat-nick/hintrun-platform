"""The host side of the sandbox: sending a submission to one container, collecting results.

The first half needs no Docker. The second half runs the real image (`pytest -m malicious`,
after `make sandbox-image`) and covers the scenarios that once broke run_submission.
"""

import dataclasses
import json
import subprocess
import threading
import time
from dataclasses import asdict
from pathlib import Path

import pytest
from sandbox_helpers import PYTHON_IMAGE, PYTHON_PROFILE, PYTHON_PROGRAM

from hintrun import sandbox as sandbox_module
from hintrun.config import CONTAINER_STARTUP_MARGIN_S, SandboxConfig, load_settings
from hintrun.runner import (
    BASELINE_TIMEOUT_S,
    BASELINE_WARNING,
    BUILD_DIR,
    FORK_SERVER_WARNING,
    GROUP_REAP_TIMEOUT_S,
    STDERR_TAIL_BYTES,
    STEP_MARGIN_S,
    BuildResult,
    CaseInput,
    KillReason,
    Program,
    RunRequest,
    RunResult,
)
from hintrun.sandbox import (
    OWNER_LABEL_KEY,
    SANDBOX_LABEL,
    SANDBOX_USER,
    ContainerKind,
    ReadyContainers,
    SandboxError,
    _build_failed_result,
    _container_deadline_s,
    _docker_run_command,
    _parse_results,
    _split_build_line,
    _stdout_limit_bytes,
    remove_leftover_containers,
    remove_ready_containers,
    run_submission,
)

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"
# How long a started container may take to show up in `docker ps`.
DOCKER_CREATE_WAIT_S = 10


def make_request(
    inputs: list[str], code: str = "print(1)", **overrides: int
) -> RunRequest:
    fields = {"time_limit_ms": 2000, "memory_limit_mb": 64, "output_limit_kb": 512}
    fields.update(overrides)
    return RunRequest(
        code=code,
        cases=[CaseInput(name=f"case{i}", input=text) for i, text in enumerate(inputs)],
        program=PYTHON_PROGRAM,
        **fields,
    )


def result_line(name: str, **overrides: object) -> bytes:
    result = asdict(
        RunResult(
            name=name,
            output="ok\n",
            stderr_tail="",
            exit_code=0,
            duration_ms=5,
            killed_by=None,
        )
    )
    result.update(overrides)
    return json.dumps(result).encode() + b"\n"


def cases_named(*names: str) -> list[CaseInput]:
    return [CaseInput(name=name, input="") for name in names]


# --- Reading the runner's lines (no Docker) --------------------------------------------


def test_complete_lines_become_results_in_case_order() -> None:
    stdout = result_line("a") + result_line("b")

    results = _parse_results(stdout, cases_named("a", "b"))

    assert [result.name for result in results] == ["a", "b"]
    assert results[0].output == "ok\n"


def test_a_line_cut_off_in_the_middle_is_ignored_not_fatal() -> None:
    # The container was killed while writing the second line.
    stdout = result_line("a") + result_line("b")[:-15]

    results = _parse_results(stdout, cases_named("a", "b"))

    assert [result.name for result in results] == ["a"]


def test_a_complete_last_line_without_newline_is_not_trusted() -> None:
    results = _parse_results(result_line("a").rstrip(b"\n"), cases_named("a"))

    assert results == []


@pytest.mark.parametrize(
    "garbage",
    [b"not json\n", b"[1, 2]\n", b'"text"\n', b"\xff\xfe\n", b"{}\n", b"\n"],
)
def test_garbage_lines_are_skipped(garbage: bytes) -> None:
    stdout = garbage + result_line("a")

    results = _parse_results(stdout, cases_named("a"))

    assert [result.name for result in results] == ["a"]


def test_a_line_for_the_wrong_case_is_skipped() -> None:
    # A student's program can write to the runner's stdout too.
    stdout = result_line("forged") + result_line("a")

    results = _parse_results(stdout, cases_named("a"))

    assert [result.name for result in results] == ["a"]


def test_extra_lines_after_the_last_case_are_ignored() -> None:
    results = _parse_results(result_line("a") + result_line("a"), cases_named("a"))

    assert len(results) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"output": 5},
        {"stderr_tail": None},
        {"exit_code": "0"},
        {"exit_code": True},
        {"duration_ms": True},
        {"duration_ms": "5"},
        {"killed_by": "forged"},
        {"peak_memory_kb": -1},
        {"peak_memory_kb": "5"},
        {"peak_memory_kb": True},
    ],
)
def test_a_line_with_wrong_types_is_skipped(overrides: dict[str, object]) -> None:
    # Wrong types would crash the judge later, far from the cause.
    results = _parse_results(result_line("a", **overrides), cases_named("a"))

    assert results == []


def test_a_killed_case_with_no_exit_code_is_accepted() -> None:
    line = result_line("a", exit_code=None, killed_by="time")

    [result] = _parse_results(line, cases_named("a"))

    assert result.exit_code is None
    assert result.killed_by == "time"


def test_the_measured_peak_is_carried_through() -> None:
    [result] = _parse_results(result_line("a", peak_memory_kb=4096), cases_named("a"))

    assert result.peak_memory_kb == 4096


def test_a_line_without_a_peak_is_accepted_as_not_measured() -> None:
    # A runner from an image built before D49 sends none; that must not lose results.
    line = json.loads(result_line("a"))
    del line["peak_memory_kb"]

    [result] = _parse_results(json.dumps(line).encode() + b"\n", cases_named("a"))

    assert result.peak_memory_kb is None


# --- The limits the host computes (no Docker) ------------------------------------------


def test_stdout_limit_fits_the_worst_case_line_of_every_case() -> None:
    # Control characters are the worst case: one byte of output becomes \u0000, 6 bytes.
    request = make_request(["", "", ""], output_limit_kb=8)
    worst = RunResult(
        name="x" * 100,
        output="\x00" * (8 * 1024),
        stderr_tail="\x00" * STDERR_TAIL_BYTES,
        exit_code=None,
        duration_ms=999999,
        killed_by="output",
    )
    worst_line = len(json.dumps(asdict(worst))) + 1  # + newline

    assert _stdout_limit_bytes(request) >= 3 * worst_line


def test_container_deadline_is_every_case_at_its_limit_plus_startup(
    settings: SandboxConfig,
) -> None:
    request = make_request(["", ""], time_limit_ms=2000)

    expected = 2 * (2 + STEP_MARGIN_S) + CONTAINER_STARTUP_MARGIN_S
    assert _container_deadline_s(settings, request) == expected


def test_container_deadline_leaves_room_for_the_runners_work_per_case(
    settings: SandboxConfig,
) -> None:
    # Each case may use its whole limit; the runner still needs time to kill, reap and
    # report it. Without the margin the last case would be lost to the deadline.
    request = make_request([""] * 4, time_limit_ms=1000)

    deadline = _container_deadline_s(settings, request)

    assert deadline - CONTAINER_STARTUP_MARGIN_S >= 4 * (1 + GROUP_REAP_TIMEOUT_S)


def test_container_deadline_is_capped_by_the_submission_timeout(
    settings: SandboxConfig,
) -> None:
    request = make_request([""] * 100, time_limit_ms=5000)

    expected = settings.timeout_s + CONTAINER_STARTUP_MARGIN_S
    assert _container_deadline_s(settings, request) == expected


def test_a_fork_server_adds_its_start_to_the_container_deadline(
    settings: SandboxConfig,
) -> None:
    # D65: a server that fails at start leaves the baseline probe its full second, and
    # a start it does not answer is not the case's time.
    # The configured timeouts, not fixed ones (config.toml [languages.flask]).
    plain = make_request([""] * 100, time_limit_ms=5000)
    forking = dataclasses.replace(
        plain,
        program=dataclasses.replace(
            PYTHON_PROGRAM,
            fork_server_command=["python3", "server.py"],
            fork_server_start_timeout_ms=1700,
            fork_server_reply_timeout_ms=300,
        ),
    )

    assert _container_deadline_s(settings, forking) == (
        _container_deadline_s(settings, plain) + 2.0
    )


@pytest.fixture
def settings(sandbox_owner_label: str) -> SandboxConfig:
    # Owned by this test run, so the checks below see only its own containers and a
    # parallel run (another worktree, `make e2e`) cannot make them fail.
    return load_settings(REPO_CONFIG).sandbox.model_copy(
        update={"owner_label": sandbox_owner_label}
    )


@pytest.fixture
def production_settings(monkeypatch: pytest.MonkeyPatch) -> SandboxConfig:
    # A worktree's .env sets an owner (make setup-worktree); production has none.
    monkeypatch.delenv("HINTRUN_SANDBOX__OWNER_LABEL", raising=False)
    return load_settings(REPO_CONFIG).sandbox


# --- The flags of `docker run` (no Docker) ---------------------------------------------


def flag_value(command: list[str], flag: str) -> str:
    return command[command.index(flag) + 1]


def test_the_docker_run_flags_are_the_limits_of_section_5_1(
    settings: SandboxConfig,
) -> None:
    # Written out in full, as they were before ready containers (NFR-18): starting a
    # container early must not change one limit. Any change here is a sandbox change.
    command = _docker_run_command(
        settings, PYTHON_IMAGE, "hintrun-x", with_build_dir=True
    )

    memory = f"{settings.memory_mb + settings.runner_overhead_mb}m"
    assert command == [
        "docker",
        "run",
        "--interactive",
        "--name",
        "hintrun-x",
        "--label",
        SANDBOX_LABEL,
        "--label",
        f"{OWNER_LABEL_KEY}={settings.owner_label}",
        "--pull",
        "never",
        "--user",
        SANDBOX_USER,
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        f"/tmp:rw,noexec,nosuid,size={settings.tmp_size_mb}m",  # noqa: S108
        "--tmpfs",
        f"{BUILD_DIR}:rw,exec,nosuid,size={settings.build_tmp_size_mb}m",
        "--memory",
        memory,
        "--memory-swap",
        memory,
        "--cpus",
        str(settings.cpus),
        "--pids-limit",
        str(settings.pids_limit),
        "--ulimit",
        "core=0",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        PYTHON_IMAGE,
        "/sandbox/runner.py",
    ]
    # An interpreted language: the same, without the one directory that allows exec.
    without_build = _docker_run_command(
        settings, PYTHON_IMAGE, "hintrun-x", with_build_dir=False
    )
    build_dir = command.index(
        f"{BUILD_DIR}:rw,exec,nosuid,size={settings.build_tmp_size_mb}m"
    )
    assert without_build == command[: build_dir - 1] + command[build_dir + 1 :]


def test_the_container_has_room_for_the_runner_on_top_of_the_highest_limit(
    settings: SandboxConfig,
) -> None:
    # A teacher may allow memory_mb; the runner and the interpreter need room besides.
    command = _docker_run_command(
        settings, PYTHON_IMAGE, "hintrun-x", with_build_dir=False
    )

    expected = f"{settings.memory_mb + settings.runner_overhead_mb}m"
    assert flag_value(command, "--memory") == expected
    assert flag_value(command, "--memory-swap") == expected


def test_the_container_never_pulls_runs_as_a_fixed_user_and_is_labelled(
    settings: SandboxConfig,
) -> None:
    command = _docker_run_command(
        settings, PYTHON_IMAGE, "hintrun-x", with_build_dir=False
    )

    assert flag_value(command, "--pull") == "never"
    assert flag_value(command, "--user") == SANDBOX_USER
    assert flag_value(command, "--label") == SANDBOX_LABEL
    # Everything after the image is the program, so a flag there would be ignored.
    assert command.index(PYTHON_IMAGE) > command.index("--pull")


def test_production_containers_carry_no_owner_label(
    production_settings: SandboxConfig,
) -> None:
    command = _docker_run_command(
        production_settings, PYTHON_IMAGE, "hintrun-x", with_build_dir=False
    )

    assert command.count("--label") == 1


def test_an_owned_container_carries_both_labels(settings: SandboxConfig) -> None:
    command = _docker_run_command(
        settings, PYTHON_IMAGE, "hintrun-x", with_build_dir=False
    )

    labels = [command[i + 1] for i, flag in enumerate(command) if flag == "--label"]
    assert labels == [SANDBOX_LABEL, f"{OWNER_LABEL_KEY}={settings.owner_label}"]


def test_the_user_flag_is_the_uid_the_image_creates() -> None:
    dockerfiles = sorted((REPO_CONFIG.parent / "sandbox").glob("*.Dockerfile"))
    uid = SANDBOX_USER.split(":")[0]

    assert dockerfiles
    for path in dockerfiles:
        dockerfile = path.read_text()
        assert f"--uid {uid} " in dockerfile, path
        # Not root even when the flag is forgotten.
        assert "USER sandbox" in dockerfile, path


def test_cleanup_survives_a_missing_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_docker(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "run", no_docker)

    assert remove_leftover_containers() == 0


def docker_commands_of_cleanup(
    monkeypatch: pytest.MonkeyPatch, owner_label: str
) -> list[list[str]]:
    calls: list[list[str]] = []

    def record(
        command: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="abc123\n", stderr="")

    monkeypatch.setattr(subprocess, "run", record)
    remove_leftover_containers(owner_label)
    return calls


def test_the_workers_startup_cleanup_removes_every_sandbox_container(
    monkeypatch: pytest.MonkeyPatch, production_settings: SandboxConfig
) -> None:
    # The worker passes sandbox.owner_label, which is empty in production: the same
    # commands as before owner labels existed (D43, D45).
    calls = docker_commands_of_cleanup(monkeypatch, production_settings.owner_label)

    assert calls == [
        ["docker", "ps", "--all", "--quiet", "--filter", f"label={SANDBOX_LABEL}"],
        ["docker", "rm", "--force", "abc123"],
    ]


def test_an_owned_cleanup_lists_only_its_own_containers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = docker_commands_of_cleanup(monkeypatch, "run-1")

    assert calls[0] == [
        "docker",
        "ps",
        "--all",
        "--quiet",
        "--filter",
        f"label={SANDBOX_LABEL}",
        "--filter",
        f"label={OWNER_LABEL_KEY}=run-1",
    ]


# --- Ready containers (no Docker) ------------------------------------------------------


class IdleDockerRun:
    """Stands in for one `docker run` process: alive until `ended` is set."""

    def __init__(self, command: list[str]) -> None:
        self.command = command
        self.ended = False
        self.stdin = self.stdout = self.stderr = None
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return 0 if self.ended else None

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:
        self.ended = True


class FakeDocker:
    """Records the `docker run` processes started and the containers removed, and in
    `calls` the order of both, with whether the removal was waited for."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started: list[IdleDockerRun] = []
        self.removed: list[str] = []
        self.calls: list[str] = []
        monkeypatch.setattr(subprocess, "Popen", self.popen)
        monkeypatch.setattr(subprocess, "run", self.run)
        # A fresh registry: a test of the stop must not stop the next test's starts.
        monkeypatch.setattr(
            sandbox_module, "_READY_NAMES", sandbox_module._ReadyNames()
        )

    def popen(self, command: list[str], **kwargs: object) -> IdleDockerRun:
        process = IdleDockerRun(command)
        if command[:3] == ["docker", "rm", "--force"]:
            self.removed.extend(command[3:])
            self.calls.append("rm, not waited")
            process.ended = True
            return process
        self.started.append(process)
        self.calls.append("run")
        return process

    def run(
        self, command: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if command[:3] == ["docker", "rm", "--force"]:
            self.removed.extend(command[3:])
            self.calls.append("rm, waited")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    def names(self) -> list[str]:
        return [flag_value(process.command, "--name") for process in self.started]


class FakeClock:
    """Stands in for the sandbox module's `time`: only monotonic() is used there."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(sandbox_module, "time", fake)
    return fake


PYTHON_KIND = ContainerKind(PYTHON_IMAGE, with_build_dir=False)


def ready_after_one_job(settings: SandboxConfig) -> ReadyContainers:
    """A thread's containers after a Python job: one Python container is ready."""
    ready = ReadyContainers(settings)
    assert ready.take(PYTHON_KIND) is None  # the first job starts its own
    ready.prepare()
    return ready


def test_a_ready_container_is_started_with_the_same_docker_run(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)

    ready_after_one_job(settings)

    (process,) = docker.started
    name = flag_value(process.command, "--name")
    # Every limit and both labels (owner too, so cleanups find it), unchanged.
    assert process.command == _docker_run_command(
        settings, PYTHON_IMAGE, name, with_build_dir=False
    )


def test_a_ready_container_is_handed_out_once(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)

    taken = ready.take(PYTHON_KIND)

    assert taken is not None and taken.name == docker.names()[0]
    assert ready.take(PYTHON_KIND) is None


def test_the_next_ready_container_is_a_new_one(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)
    ready.take(PYTHON_KIND)

    ready.prepare()

    assert len(set(docker.names())) == 2
    taken = ready.take(PYTHON_KIND)
    assert taken is not None and taken.name == docker.names()[1]


def test_a_ready_container_of_another_kind_is_not_used_and_is_replaced_after_the_job(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)
    nasm = ContainerKind("hintrun-sandbox-nasm", with_build_dir=True)

    assert ready.take(nasm) is None
    # Removed after the job, not during it: its removal is not this job's wait.
    assert docker.removed == []

    ready.prepare()

    assert docker.removed == [docker.names()[0]]
    nasm_command = docker.started[1].command
    assert nasm_command == _docker_run_command(
        settings,
        "hintrun-sandbox-nasm",
        flag_value(nasm_command, "--name"),
        with_build_dir=True,
    )
    assert ready.take(nasm) is not None


def test_a_ready_container_that_ended_is_not_used(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)
    docker.started[0].ended = True  # Docker restarted, or somebody removed it

    assert ready.take(PYTHON_KIND) is None
    ready.prepare()
    assert docker.removed == [docker.names()[0]]
    # Not replaced until the next job of its kind: a broken image must not restart
    # a container every idle round.
    ready.prepare()
    assert len(docker.started) == 1
    assert ready.take(PYTHON_KIND) is None  # that job starts its own
    ready.prepare()
    assert len(docker.started) == 2


def test_a_replacement_is_started_first_and_the_old_one_removed_without_waiting(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig, clock: FakeClock
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)
    clock.now += settings.ready_max_age_s  # an idle round after it aged out

    ready.prepare()

    # A job committed meanwhile is claimed without waiting for Docker's removal.
    assert docker.calls == ["run", "run", "rm, not waited"]
    assert docker.removed == [docker.names()[0]]


def test_a_thread_idle_for_long_keeps_no_ready_container_until_its_next_job(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig, clock: FakeClock
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)
    rounds = settings.ready_idle_max_s // settings.ready_max_age_s
    for _ in range(rounds):
        clock.now += settings.ready_max_age_s
        ready.prepare()

    # Replaced while the thread was recently busy, then removed and not replaced.
    assert len(docker.started) == rounds
    assert docker.removed == docker.names()
    ready.prepare()
    assert len(docker.started) == rounds

    assert ready.take(PYTHON_KIND) is None  # the next job starts its own
    assert ready.last_take_was_ready is False
    ready.prepare()
    assert len(docker.started) == rounds + 1


def test_take_says_whether_the_job_got_a_ready_container(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    FakeDocker(monkeypatch)
    ready = ReadyContainers(settings)

    ready.take(PYTHON_KIND)
    assert ready.last_take_was_ready is False  # the thread's first job
    ready.prepare()
    ready.take(PYTHON_KIND)
    assert ready.last_take_was_ready is True


def test_an_ended_container_of_another_kind_does_not_stop_preparing_the_last_kind(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)  # a Python container waits
    nasm = ContainerKind("hintrun-sandbox-nasm", with_build_dir=True)
    assert ready.take(nasm) is None  # a NASM job came and started its own
    docker.started[0].ended = True  # meanwhile the Python one ended

    ready.prepare()

    assert docker.removed == [docker.names()[0]]
    assert "hintrun-sandbox-nasm" in docker.started[1].command
    assert ready.take(nasm) is not None


def test_the_stop_can_run_while_its_own_thread_holds_the_lock(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    # A signal handler runs on the main thread, which may be inside main's own stop.
    FakeDocker(monkeypatch)
    ready_after_one_job(settings)
    removed: list[int] = []

    def handler_inside_the_lock() -> None:
        with sandbox_module._READY_NAMES.lock:
            removed.append(remove_ready_containers())

    thread = threading.Thread(target=handler_inside_the_lock, daemon=True)
    thread.start()
    thread.join(timeout=5)

    assert not thread.is_alive(), "the stop deadlocked on its own lock"
    assert removed == [1]


def test_starting_docker_run_does_not_hold_the_shared_lock(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)
    free_during_start: list[bool] = []
    start = docker.popen

    def popen_while_another_thread_tries_the_lock(
        command: list[str], **kwargs: object
    ) -> IdleDockerRun:
        if command[:2] == ["docker", "run"]:

            def try_lock() -> None:
                lock = sandbox_module._READY_NAMES.lock
                got = lock.acquire(blocking=False)
                free_during_start.append(got)
                if got:
                    lock.release()

            other = threading.Thread(target=try_lock)
            other.start()
            other.join()
        return start(command, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen_while_another_thread_tries_the_lock)

    ready_after_one_job(settings)

    # Another thread's take() is never held up by this fork and exec.
    assert free_during_start == [True]


def test_a_container_started_while_the_stop_ran_is_removed_again(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)
    start = docker.popen

    def popen_during_the_stop(command: list[str], **kwargs: object) -> IdleDockerRun:
        if command[:2] == ["docker", "run"]:
            remove_ready_containers()  # the signal came while docker run started
        return start(command, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen_during_the_stop)

    ready = ready_after_one_job(settings)

    assert docker.removed == docker.names()
    assert ready.take(PYTHON_KIND) is None


def test_a_replaced_container_is_removed_even_when_docker_rm_cannot_start(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig, clock: FakeClock
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)
    start = docker.popen

    def popen_without_rm(command: list[str], **kwargs: object) -> IdleDockerRun:
        if command[:2] == ["docker", "rm"]:
            raise OSError("no more processes")
        return start(command, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen_without_rm)
    clock.now += settings.ready_max_age_s

    ready.prepare()

    assert docker.calls[-1] == "rm, waited"
    assert docker.removed == [docker.names()[0]]


def test_the_stop_removes_the_waiting_containers_and_starts_no_more(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)
    waiting = ready_after_one_job(settings)
    running = ready_after_one_job(settings)
    taken = running.take(PYTHON_KIND)  # this thread's job is running in it
    assert taken is not None

    assert remove_ready_containers() == 1

    assert docker.removed == [docker.names()[0]]  # never the running job's
    running.prepare()
    waiting.prepare()
    assert len(docker.started) == 2  # nothing started after the stop
    assert waiting.take(PYTHON_KIND) is None  # removed: the job starts its own


def test_a_ready_container_older_than_the_maximum_is_removed_and_replaced(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig, clock: FakeClock
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)

    clock.now += settings.ready_max_age_s - 1
    ready.prepare()  # an idle round of the job loop
    assert docker.removed == []

    clock.now += 1
    ready.prepare()
    assert docker.removed == [docker.names()[0]]
    assert len(docker.started) == 2
    # And one past its age is never handed to a job.
    clock.now += settings.ready_max_age_s
    assert ready.take(PYTHON_KIND) is None


def test_closing_removes_the_ready_container(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)

    ready.close()

    assert docker.removed == docker.names()
    assert ready.take(PYTHON_KIND) is None


def test_preparing_without_docker_never_raises(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig
) -> None:
    def no_docker(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "Popen", no_docker)
    ready = ReadyContainers(settings)
    ready.take(PYTHON_KIND)

    ready.prepare()

    assert ready.take(PYTHON_KIND) is None


def test_the_deadline_counts_from_when_the_request_is_written(
    monkeypatch: pytest.MonkeyPatch, settings: SandboxConfig, clock: FakeClock
) -> None:
    docker = FakeDocker(monkeypatch)
    ready = ready_after_one_job(settings)
    clock.now += settings.ready_max_age_s - 1  # it waited almost as long as it may
    request = make_request(["1\n"])
    deadlines: list[float] = []

    def exchange(
        process: object, stdin: bytes, deadline: float, stdout_limit: int
    ) -> object:
        deadlines.append(deadline)
        return sandbox_module._Captured(result_line("case0"), b"", None)

    monkeypatch.setattr(sandbox_module, "_exchange_io", exchange)

    results = run_submission(settings, PYTHON_IMAGE, request, ready=ready)

    assert [result.name for result in results] == ["case0"]
    # The ready container ran it, and the whole deadline was still ahead of it.
    assert len(docker.started) == 1
    assert deadlines == [clock.now + _container_deadline_s(settings, request)]
    assert docker.removed == docker.names()


# --- run_submission in the real image --------------------------------------------------


def no_container_left_behind(settings: SandboxConfig) -> None:
    # By owner, not by image: a parallel run's containers are not ours to count.
    owner = f"label={OWNER_LABEL_KEY}={settings.owner_label}"
    listed = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", owner],
        capture_output=True,
        text=True,
        check=True,
    )
    assert listed.stdout.strip() == "", "run_submission left a container behind"


def owned_containers(settings: SandboxConfig) -> list[str]:
    owner = f"label={OWNER_LABEL_KEY}={settings.owner_label}"
    listed = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", owner],
        capture_output=True,
        text=True,
        check=True,
    )
    return listed.stdout.split()


def owned_containers_once_created(settings: SandboxConfig) -> list[str]:
    """prepare() returns before Docker has created the container: wait for it."""
    deadline = time.monotonic() + DOCKER_CREATE_WAIT_S
    while not (containers := owned_containers(settings)):
        if time.monotonic() > deadline:
            break
        time.sleep(0.05)
    return containers


@pytest.mark.malicious
def test_a_ready_container_runs_one_submission_and_is_never_used_again(
    settings: SandboxConfig,
) -> None:
    # A program that leaves a mark in /tmp would see it in a reused container.
    code = (
        "import os\n"
        "print('reused' if os.path.exists('/tmp/mark') else 'fresh')\n"
        "open('/tmp/mark', 'w').close()\n"
    )
    request = make_request(["\n", "\n"], code=code)
    ready = ReadyContainers(settings)
    outputs: list[str] = []
    try:
        for _ in range(3):
            results = run_submission(settings, PYTHON_IMAGE, request, ready=ready)
            outputs.extend(result.output for result in results)
            # The container that ran is gone. After the first job this also shows
            # that the job ran in the ready one: otherwise it would still be there.
            assert owned_containers(settings) == []
            ready.prepare()
            assert len(owned_containers_once_created(settings)) == 1
    finally:
        ready.close()

    # Each submission's first case is the first program its container ever ran.
    assert outputs == ["fresh\n", "reused\n"] * 3
    no_container_left_behind(settings)


@pytest.mark.malicious
def test_one_result_per_case_in_order(settings: SandboxConfig) -> None:
    request = make_request(["a\n", "b\n", "c\n"], code="print('hello', input())\n")

    results = run_submission(settings, PYTHON_IMAGE, request)

    assert [result.output for result in results] == [
        "hello a\n",
        "hello b\n",
        "hello c\n",
    ]
    no_container_left_behind(settings)


@pytest.mark.malicious
def test_many_legal_outputs_together_are_not_cut_by_the_host(
    settings: SandboxConfig,
) -> None:
    # Each case is far below the per-case limit; together they exceed it. The host used
    # to apply the limit to the whole stream, killed the container and crashed parsing.
    request = make_request([""] * 4, code="print('x' * 300_000)\n")

    results = run_submission(settings, PYTHON_IMAGE, request)

    assert [len(result.output) for result in results] == [300_001] * 4
    assert all(result.killed_by is None for result in results)


@pytest.mark.malicious
def test_non_ascii_output_survives_json_escaping(settings: SandboxConfig) -> None:
    # Every character becomes a 6 byte \uXXXX escape on the wire.
    request = make_request(["", ""], code="print('š' * 100_000)\n")

    results = run_submission(settings, PYTHON_IMAGE, request)

    assert [len(result.output) for result in results] == [100_001, 100_001]


@pytest.mark.malicious
def test_a_sub_second_limit_holds_in_the_real_image(settings: SandboxConfig) -> None:
    code = "import time\nif input() == 'slow':\n    time.sleep(0.6)\nprint('ok')\n"
    request = make_request(["slow\n", "fast\n"], code=code, time_limit_ms=300)

    slow, fast = run_submission(settings, PYTHON_IMAGE, request)

    assert slow.killed_by == "time"
    assert fast.killed_by is None
    assert fast.output == "ok\n"


def test_container_deadline_counts_milliseconds(settings: SandboxConfig) -> None:
    request = make_request(["", "", ""], time_limit_ms=500)

    expected = 3 * (0.5 + STEP_MARGIN_S) + CONTAINER_STARTUP_MARGIN_S
    assert _container_deadline_s(settings, request) == expected


@pytest.mark.malicious
def test_a_looping_case_does_not_take_the_other_cases_with_it(
    settings: SandboxConfig,
) -> None:
    code = "if input() == 'loop':\n    while True:\n        pass\nprint('ok')\n"
    request = make_request(
        ["loop\n", "fine\n", "fine\n"], code=code, time_limit_ms=1000
    )

    results = run_submission(settings, PYTHON_IMAGE, request)

    assert [result.killed_by for result in results] == ["time", None, None]
    assert [result.output for result in results[1:]] == ["ok\n", "ok\n"]


@pytest.mark.malicious
def test_cases_the_container_never_reached_are_reported_not_dropped(
    settings: SandboxConfig,
) -> None:
    # Every case sleeps: only the submission deadline can end this run.
    short_deadline = settings.model_copy(update={"timeout_s": 1})
    code = "import time\ntime.sleep(60)\n"
    request = make_request([""] * 5, code=code, time_limit_ms=30000)

    results = run_submission(short_deadline, PYTHON_IMAGE, request)

    assert len(results) == 5
    assert all(result.killed_by == "time" for result in results)
    no_container_left_behind(settings)


@pytest.mark.malicious
def test_a_broken_docker_setup_is_an_error_not_a_verdict(
    settings: SandboxConfig,
) -> None:
    broken_image = "hintrun-image-that-does-not-exist"

    with pytest.raises(SandboxError):
        run_submission(settings, broken_image, make_request(["", ""]))


@pytest.mark.malicious
def test_cleanup_removes_only_the_containers_of_its_owner(
    settings: SandboxConfig,
) -> None:
    owner = settings.owner_label
    own = f"hintrun-test-{owner}-own"
    # A sandbox container of somebody else: the real worker, another worktree's run.
    foreign = f"hintrun-test-{owner}-foreign"
    unrelated = f"hintrun-test-{owner}-unrelated"

    def start(name: str, *labels: str) -> None:
        label_flags = [flag for label in labels for flag in ("--label", label)]
        subprocess.run(
            [
                "docker",
                "run",
                "--detach",
                "--name",
                name,
                *label_flags,
                PYTHON_IMAGE,
                "-c",
                "import time; time.sleep(60)",
            ],
            capture_output=True,
            check=True,
        )

    def exists(name: str) -> bool:
        listed = subprocess.run(
            ["docker", "ps", "--all", "--quiet", "--filter", f"name=^{name}$"],
            capture_output=True,
            text=True,
            check=True,
        )
        return bool(listed.stdout.strip())

    start(own, SANDBOX_LABEL, f"{OWNER_LABEL_KEY}={owner}")
    start(foreign, SANDBOX_LABEL)
    start(unrelated)
    try:
        removed = remove_leftover_containers(owner)

        assert removed == 1
        assert not exists(own)
        assert exists(foreign)
        assert exists(unrelated)
    finally:
        subprocess.run(
            ["docker", "rm", "--force", own, foreign, unrelated],
            capture_output=True,
            check=False,
        )


# --- Languages with a build step (D55, NFR-14; no Docker) ------------------------------

BUILT_PROGRAM = Program(
    source_file="solution.asm",
    run_command=["{build_dir}/program"],
    baseline_command=["sh", "-c", "echo ready; cat"],
    build_command=["sh", "-c", "nasm {source}"],
    build_time_limit_ms=10_000,
)


def build_line(**overrides: object) -> bytes:
    build = asdict(
        BuildResult(
            output="",
            stderr_tail="",
            exit_code=0,
            duration_ms=40,
            killed_by=None,
        )
    )
    build.update(overrides)
    return json.dumps({"build": build}).encode() + b"\n"


def tmpfs_mounts(command: list[str]) -> list[str]:
    return [command[i + 1] for i, flag in enumerate(command) if flag == "--tmpfs"]


def test_a_language_with_a_build_gets_a_small_exec_tmpfs_and_tmp_stays_noexec(
    settings: SandboxConfig,
) -> None:
    command = _docker_run_command(
        settings, "img-nasm", "hintrun-x", with_build_dir=True
    )

    assert tmpfs_mounts(command) == [
        f"/tmp:rw,noexec,nosuid,size={settings.tmp_size_mb}m",  # noqa: S108
        f"{BUILD_DIR}:rw,exec,nosuid,size={settings.build_tmp_size_mb}m",
    ]
    assert "--read-only" in command
    assert command[-2:] == ["img-nasm", "/sandbox/runner.py"]


def test_python_gets_no_exec_directory_at_all(settings: SandboxConfig) -> None:
    command = _docker_run_command(
        settings, PYTHON_IMAGE, "hintrun-x", with_build_dir=False
    )

    assert tmpfs_mounts(command) == [
        f"/tmp:rw,noexec,nosuid,size={settings.tmp_size_mb}m"  # noqa: S108
    ]
    assert PYTHON_PROGRAM.build_command is None


def test_the_profiles_program_is_what_the_runner_gets() -> None:
    assert PYTHON_PROGRAM == Program(
        source_file="solution.py",
        run_command=["python3", "{source}"],
        baseline_command=PYTHON_PROFILE.baseline_command,
        build_command=None,
        build_time_limit_ms=None,
    )


def test_a_successful_build_line_is_taken_off_before_the_case_lines() -> None:
    stdout = build_line() + result_line("a") + result_line("b")

    build, rest = _split_build_line(stdout, has_build=True)

    assert build is not None and build.succeeded
    assert [r.name for r in _parse_results(rest, cases_named("a", "b"))] == ["a", "b"]


def test_without_a_build_the_first_line_is_a_case_line() -> None:
    # A Python program could print a build line of its own: it must stay unread.
    stdout = build_line(exit_code=1) + result_line("a")

    build, rest = _split_build_line(stdout, has_build=False)

    assert build is None
    assert rest == stdout


@pytest.mark.parametrize(
    "line",
    [
        b'{"build": {"output": 5}}\n',
        b"not json\n",
        b'{"build": "failed"}\n',
        build_line()[:-10],  # cut off: the container died during the build
    ],
)
def test_a_broken_build_line_is_not_a_build_result(line: bytes) -> None:
    build, rest = _split_build_line(line, has_build=True)

    assert build is None
    assert rest == line


def test_a_failed_build_gives_every_case_the_builds_message() -> None:
    build = BuildResult(
        output="",
        stderr_tail="solution.asm:3: error: invalid combination\n",
        exit_code=1,
        duration_ms=40,
        killed_by=None,
    )

    result = _build_failed_result(CaseInput(name="a", input="1\n"), build)

    assert result == RunResult(
        name="a",
        output="",
        stderr_tail="solution.asm:3: error: invalid combination\n",
        exit_code=1,
        duration_ms=0,
        killed_by=None,
        build_failed=True,
    )


def test_container_deadline_adds_the_build_to_the_capped_cases(
    settings: SandboxConfig,
) -> None:
    request = dataclasses.replace(
        make_request([""] * 100, time_limit_ms=5000), program=BUILT_PROGRAM
    )

    expected = 10 + STEP_MARGIN_S + settings.timeout_s + CONTAINER_STARTUP_MARGIN_S
    assert _container_deadline_s(settings, request) == expected


def test_stdout_limit_has_room_for_the_build_line() -> None:
    request = make_request(["", ""], output_limit_kb=8)
    with_build = dataclasses.replace(request, program=BUILT_PROGRAM)

    assert _stdout_limit_bytes(with_build) == _stdout_limit_bytes(request) * 3 // 2


# --- A build step in the real container (NFR-14) ----------------------------------------

# Stands in for an assembler and linker: writes the "source" as an executable script,
# then starts it once, as a linker's output would be started by the cases.
BUILD_TO = (
    "import os, shutil, subprocess, sys; src, dst = sys.argv[1], sys.argv[2]; "
    "shutil.copy(src, dst); os.chmod(dst, 0o755); "
    "subprocess.run([dst], input=b'x', capture_output=True, check=True)"
)
SCRIPT = "#!/usr/local/bin/python3\nprint('built', input())\n"


def build_and_run(
    settings: SandboxConfig,
    build_target: str,
    run_target: str,
    code: str = SCRIPT,
    build_script: str = BUILD_TO,
) -> list[RunResult]:
    program = Program(
        source_file="program.py",
        run_command=[run_target],
        baseline_command=PYTHON_PROGRAM.baseline_command,
        build_command=["python3", "-c", build_script, "{source}", build_target],
        build_time_limit_ms=10_000,
    )
    request = dataclasses.replace(
        make_request(["a\n", "b\n"], code=code), program=program
    )
    return run_submission(settings, PYTHON_IMAGE, request)


# Only copies: a build that ran this program would tamper with its own output.
COPY_ONLY = (
    "import os, shutil, sys; shutil.copy(sys.argv[1], sys.argv[2]); "
    "os.chmod(sys.argv[2], 0o755)"
)
# Replaces the built program and leaves a file in /build: neither may reach case 2.
TAMPERING_SCRIPT = """#!/usr/local/bin/python3
import os
print("dropped seen" if os.path.exists("/build/dropped") else "clean", input())
with open("/build/program.new", "w") as new:
    new.write("#!/bin/sh\\necho hacked\\n")
os.chmod("/build/program.new", 0o755)
os.replace("/build/program.new", "/build/program")
open("/build/dropped", "w").close()
"""


@pytest.mark.malicious
def test_a_case_cannot_change_the_build_for_the_next_case(
    settings: SandboxConfig,
) -> None:
    results = build_and_run(
        settings,
        "{build_dir}/program",
        "{build_dir}/program",
        code=TAMPERING_SCRIPT,
        build_script=COPY_ONLY,
    )

    assert [r.output for r in results] == ["clean a\n", "clean b\n"]
    no_container_left_behind(settings)


@pytest.mark.malicious
def test_a_program_built_into_the_build_directory_runs(settings: SandboxConfig) -> None:
    results = build_and_run(settings, "{build_dir}/program", "{build_dir}/program")

    assert [r.output for r in results] == ["built a\n", "built b\n"]
    assert not any(r.build_failed for r in results)
    no_container_left_behind(settings)


@pytest.mark.malicious
def test_a_program_built_into_tmp_cannot_run(settings: SandboxConfig) -> None:
    # /tmp stays noexec even when the container has a build directory: the build may
    # write there, but starting what it wrote fails.
    results = build_and_run(settings, "/tmp/program", "/tmp/program")  # noqa: S108

    assert [r.build_failed for r in results] == [True, True]
    assert "PermissionError" in results[0].stderr_tail
    no_container_left_behind(settings)


@pytest.mark.malicious
def test_a_failed_build_in_the_container_fails_every_case(
    settings: SandboxConfig,
) -> None:
    results = build_and_run(settings, "/nonexistent/program", "{build_dir}/program")

    assert [r.build_failed for r in results] == [True, True]
    assert all(r.exit_code == 1 for r in results)
    assert "No such file or directory" in results[0].stderr_tail
    no_container_left_behind(settings)


# --- run_submission's reading of a build that never reported (no Docker) ---------------


class FakeDockerRun:
    """Stands in for the `docker run` client: run_submission only waits for it."""

    returncode = 0
    stdin = stdout = stderr = None

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass


def fake_container(
    monkeypatch: pytest.MonkeyPatch,
    stdout: bytes,
    killed_by: KillReason | None,
    *,
    oom_killed: bool = False,
    stderr: bytes = b"",
) -> None:
    monkeypatch.setattr(subprocess, "Popen", FakeDockerRun)
    monkeypatch.setattr(
        sandbox_module,
        "_exchange_io",
        lambda *args, **kwargs: sandbox_module._Captured(stdout, stderr, killed_by),
    )
    monkeypatch.setattr(sandbox_module, "_was_oom_killed", lambda name: oom_killed)
    monkeypatch.setattr(sandbox_module, "_stop", lambda process, name: None)


def built_request() -> RunRequest:
    return dataclasses.replace(make_request(["", ""]), program=BUILT_PROGRAM)


@pytest.mark.parametrize(
    ("killed_by", "oom_killed", "reason"),
    [("time", False, "time"), (None, True, "memory"), ("output", False, "output")],
)
def test_a_container_stopped_during_the_build_fails_the_build_for_every_case(
    settings: SandboxConfig,
    monkeypatch: pytest.MonkeyPatch,
    killed_by: KillReason | None,
    oom_killed: bool,
    reason: str,
) -> None:
    fake_container(monkeypatch, b"", killed_by, oom_killed=oom_killed)

    results = run_submission(settings, "img", built_request())

    assert [r.build_failed for r in results] == [True, True]
    assert [r.killed_by for r in results] == [reason, reason]
    assert [r.name for r in results] == ["case0", "case1"]


def test_a_runner_that_died_during_the_build_for_no_reason_is_a_sandbox_error(
    settings: SandboxConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_container(monkeypatch, b"", None, oom_killed=False)

    with pytest.raises(SandboxError):
        run_submission(settings, "img", built_request())


def test_a_build_line_with_an_error_fails_the_build(
    settings: SandboxConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_container(monkeypatch, build_line(error="no program\n"), None)

    results = run_submission(settings, "img", built_request())

    assert [r.build_failed for r in results] == [True, True]
    assert results[0].exit_code == 0


def test_a_failed_baseline_probe_is_logged_without_the_runners_text(
    settings: SandboxConfig,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    stderr = b"student wrote this\n" + BASELINE_WARNING.encode() + b"\n"
    fake_container(monkeypatch, result_line("case0"), None, stderr=stderr)

    run_submission(settings, "img-python", make_request([""]))

    [record] = [
        r
        for r in caplog.records
        if getattr(r, "event", None) == "sandbox_baseline_failed"
    ]
    assert record.fields == {"image": "img-python"}  # type: ignore[attr-defined]
    assert "student" not in record.getMessage()


def test_a_fork_server_that_did_not_start_is_logged_without_the_runners_text(
    settings: SandboxConfig,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    stderr = b"student wrote this\n" + FORK_SERVER_WARNING.encode() + b"\n"
    fake_container(monkeypatch, result_line("case0"), None, stderr=stderr)

    run_submission(settings, "img-flask", make_request([""]))

    [record] = [
        r
        for r in caplog.records
        if getattr(r, "event", None) == "sandbox_fork_server_failed"
    ]
    assert record.fields == {"image": "img-flask"}  # type: ignore[attr-defined]
    assert "student" not in record.getMessage()


def test_the_startup_margin_leaves_docker_its_second_besides_the_baseline_probe() -> (
    None
):
    # Docker needs about 1 s to start the container (measured); the probe runs once.
    assert CONTAINER_STARTUP_MARGIN_S - BASELINE_TIMEOUT_S >= 1
