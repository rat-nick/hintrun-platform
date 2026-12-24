"""Run the cases of one submission in a throwaway Docker container.

The container runs the in-container runner (runner.py), which prints one JSON line per
case. This module sends it the request, collects the lines and makes sure the caller
gets exactly one result per case, whatever happened inside.

It reports raw facts and never judges the output: comparing against the expected output
is the worker's job (D23). It guarantees that a run never reads more than a bounded
amount, never outlives its deadline, and always leaves no container behind.

A job thread may start its next container before the job arrives (ReadyContainers,
NFR-18): the same `docker run`, used once, whose deadline starts when the request is
written.
"""

import hashlib
import json
import logging
import os
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from select import PIPE_BUF
from selectors import EVENT_READ, EVENT_WRITE, DefaultSelector

from hintrun import runner
from hintrun.config import CONTAINER_STARTUP_MARGIN_S, SandboxConfig
from hintrun.runner import (
    BASELINE_WARNING,
    BUILD_DIR,
    FORK_SERVER_WARNING,
    STDERR_TAIL_BYTES,
    STEP_MARGIN_S,
    BuildResult,
    CaseInput,
    KillReason,
    Program,
    RunRequest,
    RunResult,
    build_allowance_s,
    fork_server_allowance_s,
)
from hintrun.structured_logging import log_event

logger = logging.getLogger(__name__)

CONTAINER_SCRIPT = "/sandbox/runner.py"
# Must be the uid every image creates (sandbox/<language>.Dockerfile, `useradd --uid`).
# Passed to `docker run` explicitly, so a change of the base image or an image rebuilt
# with a different USER line can never make the student's program run as root.
SANDBOX_USER = "10001:10001"
# Put on every sandbox container, so leftovers can be found without guessing by name.
SANDBOX_LABEL = "hintrun.sandbox=1"
# Key of the extra label for sandbox.owner_label: who started the container, so a test
# run cleans up its own containers and leaves a parallel run's alone.
OWNER_LABEL_KEY = "hintrun.owner"
# Put on the image by `make sandbox-image`: the sha256 of the sandbox scripts baked
# into it (NFR-13, runner_sha256). The worker compares it with its own copies.
RUNNER_HASH_LABEL = "hintrun.runner_sha256"
# The scripts every image's label covers, in src/hintrun and in /sandbox: the runner and
# the Flask profile's harness (FR-73).
RUNNER_FILE = "runner.py"
FLASK_HARNESS_FILE = "flask_harness.py"
READ_CHUNK_BYTES = 4096
# How long we give the Docker CLI for housekeeping calls. Not a student limit.
DOCKER_CALL_TIMEOUT_S = 10
# One result line carries stdout and the stderr tail as JSON strings. The runner writes
# non-ASCII and control characters as \uXXXX, which is up to 6 bytes per byte of output.
JSON_ESCAPE_FACTOR = 6
# Keys, numbers and the case name of one result line.
JSON_LINE_OVERHEAD_BYTES = 4096
# The runner prints nothing on its own stderr unless something is badly wrong with it.
RUNNER_STDERR_LIMIT_BYTES = 64 * 1024
# How much of the runner's stderr goes into the log when the sandbox fails.
LOGGED_STDERR_CHARS = 500


class SandboxError(RuntimeError):
    """The sandbox itself failed (Docker or the runner), not the student's program.

    Raised instead of inventing verdicts, so the job is retried and the student is not
    told "time limit exceeded" because Docker was down.
    """


@dataclass(frozen=True)
class RunnerMismatch:
    """Why the image's runner is not the one this process loaded."""

    # "label_differs", "label_missing" or "image_unreadable" (no image, or no Docker).
    reason: str
    image_runner_sha256: str | None
    # Which image, when the worker checks several (one per language). Set by the worker.
    image: str | None = None


@dataclass(frozen=True)
class _Captured:
    stdout: bytes
    stderr_tail: bytes
    killed_by: KillReason | None


@dataclass(frozen=True)
class ContainerKind:
    """What makes two sandbox containers interchangeable: the same `docker run`."""

    image: str
    # Only a profile with a build step gets the build directory (NFR-14).
    with_build_dir: bool

    @classmethod
    def for_program(cls, image: str, program: Program) -> "ContainerKind":
        return cls(image, with_build_dir=program.build_command is not None)


@dataclass(frozen=True)
class StartedContainer:
    """A `docker run` whose runner waits for its request on stdin (runner.main)."""

    name: str
    kind: ContainerKind
    process: subprocess.Popen[bytes]
    # time.monotonic() when it was started: how long it has waited (ReadyContainers).
    started_at: float


def start_container(settings: SandboxConfig, kind: ContainerKind) -> StartedContainer:
    """Start a container of `kind`. Returns at once: Docker creates it meanwhile, and
    the runner inside reads nothing until a request is written to its stdin."""
    name = f"hintrun-{uuid.uuid4().hex}"
    process = subprocess.Popen(  # noqa: S603
        _docker_run_command(
            settings, kind.image, name, with_build_dir=kind.with_build_dir
        ),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return StartedContainer(name, kind, process, started_at=time.monotonic())


class _ReadyNames:
    """The names of every job thread's waiting container, for remove_ready_containers.

    The only state the threads share: its lock orders registering, taking and the stop,
    so a container that is running a job is never removed by the stop, and no ready
    container is started after it. (A job already claimed may still start its own, as
    before NFR-18; the next start's cleanup removes it.)
    """

    def __init__(self) -> None:
        # Reentrant: the stop runs in a signal handler on the main thread, which may
        # already hold the lock (main's own stop_job_threads before it exits).
        self.lock = threading.RLock()
        self.names: set[str] = set()
        self.stopped = False


_READY_NAMES = _ReadyNames()


def remove_ready_containers() -> int:
    """Stop starting ready containers and remove every waiting one. Returns how many.

    For the worker's stop (SIGTERM, Ctrl-C). Containers running a job are left alone:
    they end with the process, and the next start's cleanup removes them, as before
    NFR-18. Never raises.
    """
    with _READY_NAMES.lock:
        _READY_NAMES.stopped = True
        names = sorted(_READY_NAMES.names)
        _READY_NAMES.names.clear()
    if names:
        try:
            subprocess.run(  # noqa: S603
                ["docker", "rm", "--force", *names],  # noqa: S607
                capture_output=True,
                timeout=DOCKER_CALL_TIMEOUT_S,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            logger.warning("Could not remove the ready sandbox containers")
    return len(names)


class ReadyContainers:
    """One job thread's next container, started before its job arrives (NFR-18, 086).

    At most one, of the kind the thread's last job used: a class works in one language
    at a time, and an idle container costs about 60 MB of the server's memory. Owned by
    one thread; only the names are shared (_READY_NAMES). A container is taken once and
    removed after its run (run_submission), so none is ever used twice.
    """

    def __init__(self, settings: SandboxConfig) -> None:
        self._settings = settings
        self._ready: StartedContainer | None = None
        self._last_kind: ContainerKind | None = None
        # When the thread's last job took a container: a thread idle for longer than
        # sandbox.ready_idle_max_s keeps none (nights, holidays).
        self._last_job_at: float | None = None
        # Replaced containers on their way out (`docker run` clients and `docker rm`
        # calls), reaped later, so a replacement never blocks the thread's next claim.
        self._leaving: list[subprocess.Popen[bytes]] = []
        # Whether the last take() handed out a ready container: logged with run_ms, so
        # run times stay comparable (a cold run includes the container's start).
        self.last_take_was_ready = False

    def take(self, kind: ContainerKind) -> StartedContainer | None:
        """The ready container when it fits `kind`, else None (start one as before).

        One of another kind, or one that ended, stays where it is: prepare() replaces
        it after the job, so its removal is not part of this job's wait.
        """
        self._last_kind = kind
        self._last_job_at = time.monotonic()
        self.last_take_was_ready = False
        ready = self._ready
        if ready is None or not self._usable(ready, kind):
            return None
        with _READY_NAMES.lock:
            if _READY_NAMES.stopped:
                return None  # being removed by the stop
            _READY_NAMES.names.discard(ready.name)
        self._ready = None
        self.last_take_was_ready = True
        return ready

    def prepare(self) -> None:
        """Have a container of the last job's kind started. Replaces one of another
        kind and one older than sandbox.ready_max_age_s, so no ready container lives
        without bound; the new one is started first and the old one removed without
        waiting. Never raises: the next job then starts its own.

        Keeps none once the thread's last job is older than sandbox.ready_idle_max_s:
        the next job starts its own, and prepare() starts one again after it. One that
        ended by itself is removed and, if it is of the last job's kind, not replaced
        until the next job: an image that cannot start must not cost Docker calls
        every idle round.
        """
        self._reap()
        kind = self._last_kind
        if kind is None:
            return
        ready = self._ready
        if ready is not None and self._usable(ready, kind):
            if not self._idle_too_long():
                return
            self._last_kind = None
            self._leave(ready)
            return
        if ready is not None and ready.process.poll() is not None:
            log_event(
                logger,
                "sandbox_ready_container_ended",
                level=logging.WARNING,
                image=ready.kind.image,
                exit_code=ready.process.returncode,
            )
            if ready.kind == kind:
                self._last_kind = None
                self._leave(ready)
                return
        if self._idle_too_long():
            self._last_kind = None
        else:
            self._start(kind)
        if ready is not None:
            self._leave(ready)

    def close(self) -> None:
        """Remove the ready container, if any, and wait for those on their way out.
        For the end of the thread's loop: no container may outlive it."""
        ready, self._ready = self._ready, None
        if ready is not None:
            with _READY_NAMES.lock:
                _READY_NAMES.names.discard(ready.name)
            _stop(ready.process, ready.name)
        leaving, self._leaving = self._leaving, []
        for process in leaving:
            try:
                process.wait(timeout=DOCKER_CALL_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def _start(self, kind: ContainerKind) -> None:
        # The fork and exec of `docker run` happen outside the lock, so another
        # thread's take() never waits for them; the name is registered under it, so
        # the stop either sees this container or this start removes it again.
        with _READY_NAMES.lock:
            if _READY_NAMES.stopped:
                return
        try:
            started = start_container(self._settings, kind)
        except OSError:
            logger.warning("Could not start a ready sandbox container")
            return
        with _READY_NAMES.lock:
            stopped = _READY_NAMES.stopped
            if not stopped:
                _READY_NAMES.names.add(started.name)
        if stopped:
            self._leave(started)
            return
        self._ready = started

    def _leave(self, container: StartedContainer) -> None:
        """Remove `container` without waiting for Docker."""
        if self._ready is container:
            self._ready = None
        with _READY_NAMES.lock:
            _READY_NAMES.names.discard(container.name)
        # As in _stop: our ends of the pipes first, so the client cannot block on them.
        for stream in (
            container.process.stdin,
            container.process.stdout,
            container.process.stderr,
        ):
            if stream is not None:
                stream.close()
        self._leaving.append(container.process)
        try:
            self._leaving.append(
                subprocess.Popen(  # noqa: S603
                    ["docker", "rm", "--force", container.name],  # noqa: S607
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        except OSError:
            # Its name is no longer registered, so nothing else would remove it.
            _stop(container.process, container.name)

    def _reap(self) -> None:
        self._leaving = [p for p in self._leaving if p.poll() is None]

    def _idle_too_long(self) -> bool:
        if self._last_job_at is None:
            return False
        idle_s = time.monotonic() - self._last_job_at
        return idle_s >= self._settings.ready_idle_max_s

    def _usable(self, container: StartedContainer, kind: ContainerKind) -> bool:
        waited_s = time.monotonic() - container.started_at
        return (
            container.kind == kind
            and container.process.poll() is None
            and waited_s < self._settings.ready_max_age_s
        )


def run_submission(
    settings: SandboxConfig,
    image: str,
    request: RunRequest,
    ready: ReadyContainers | None = None,
) -> list[RunResult]:
    """Run every case of one submission in a single container of `image`.

    Uses the container `ready` holds for this kind when there is one; otherwise (no
    `ready`, the first job, another language) it starts one, as before NFR-18.

    Returns exactly one result per case, in order. A case the runner never got to
    report (deadline, output flood, out of memory) gets a result that says why. When
    the build failed, or the container was stopped during it, every case gets the
    build's facts with `build_failed` set. Raises SandboxError when the sandbox itself
    is broken.
    """
    kind = ContainerKind.for_program(image, request.program)
    has_build = kind.with_build_dir
    # Before the try block: if starting fails there is nothing to stop.
    container = ready.take(kind) if ready is not None else None
    if container is None:
        container = start_container(settings, kind)
    process, container_name = container.process, container.name
    # try/finally: whatever goes wrong below, the container must not be left running.
    try:
        captured = _exchange_io(
            process,
            json.dumps(asdict(request)).encode("utf-8"),
            # From now, not from the start: a ready container may have waited minutes.
            deadline=time.monotonic() + _container_deadline_s(settings, request),
            stdout_limit=_stdout_limit_bytes(request),
        )
        build, case_lines = _split_build_line(captured.stdout, has_build)
        died_in_build = has_build and build is None
        results = [] if died_in_build else _parse_results(case_lines, request.cases)
        reason = captured.killed_by
        # Only ask Docker when results are missing, and before _stop removes the
        # container, because the OOM flag is stored on it.
        if (
            reason is None
            and len(results) < len(request.cases)
            and _was_oom_killed(container_name)
        ):
            reason = "memory"
    finally:
        _stop(process, container_name)

    if BASELINE_WARNING.encode() in captured.stderr_tail:
        # The profile's probe is broken: memory readings are too high for everyone.
        # Only the fact is logged; the runner's stderr is not ours to copy into logs.
        log_event(logger, "sandbox_baseline_failed", level=logging.WARNING, image=image)
    if FORK_SERVER_WARNING.encode() in captured.stderr_tail:
        # The profile's fork server did not start (D65): results are right, but every
        # case paid the language's start-up again.
        log_event(
            logger, "sandbox_fork_server_failed", level=logging.WARNING, image=image
        )
    if build is not None and not build.succeeded:
        return [_build_failed_result(case, build) for case in request.cases]
    if died_in_build and reason is not None:
        # Stopped while building (the build's memory or the container's deadline):
        # the program never ran, so no case may be judged as the student's limit.
        stopped = BuildResult(
            output="", stderr_tail="", exit_code=None, duration_ms=0, killed_by=reason
        )
        return [_build_failed_result(case, stopped) for case in request.cases]

    missing_cases = request.cases[len(results) :]
    if missing_cases and reason is None:
        # Nobody killed the container for a reason that is the student's, yet results
        # are missing: Docker failed or the runner crashed.
        logger.warning(
            "sandbox returned %d of %d results, docker exit code %s, stderr: %r",
            len(results),
            len(request.cases),
            process.returncode,
            captured.stderr_tail.decode("utf-8", errors="replace")[
                :LOGGED_STDERR_CHARS
            ],
        )
        raise SandboxError(
            f"sandbox ended without results for {len(missing_cases)} of "
            f"{len(request.cases)} cases (docker exit code {process.returncode})"
        )
    if reason is not None:
        results.extend(_unfinished_result(case, reason) for case in missing_cases)
    return results


def _container_deadline_s(settings: SandboxConfig, request: RunRequest) -> float:
    """The longest the container may live: every case at its limit, capped, plus startup.

    sandbox.timeout_s is the cap for the cases of a submission. A build comes on top,
    with its own limit; the lease check in config.py counts both.
    """
    # STEP_MARGIN_S: the runner's work per case outside the case's own clock. Without
    # it, cases that each use their whole limit would lose the last one to the deadline.
    per_case_s = request.time_limit_ms / 1000 + STEP_MARGIN_S
    all_cases_at_their_limit = len(request.cases) * per_case_s
    return (
        build_allowance_s(request.program)
        + min(all_cases_at_their_limit, settings.timeout_s)
        + CONTAINER_STARTUP_MARGIN_S
        # D65: a failing fork server's start and one unanswered start request.
        + fork_server_allowance_s(request.program)
    )


def _stdout_limit_bytes(request: RunRequest) -> int:
    """Upper bound for everything the runner may print on stdout.

    This is a safety net against a broken runner, not a student limit: the runner
    already cuts each case at output_limit_kb. Counting the limit once for the whole
    container would kill submissions whose outputs are all legal.
    """
    per_line = (
        JSON_ESCAPE_FACTOR * (request.output_limit_kb * 1024 + STDERR_TAIL_BYTES)
        + JSON_LINE_OVERHEAD_BYTES
    )
    # The build line has the same bounds as a case line.
    build_lines = 1 if request.program.build_command is not None else 0
    return (len(request.cases) + build_lines) * per_line


def _split_build_line(
    stdout: bytes, has_build: bool
) -> tuple[BuildResult | None, bytes]:
    """Take the build's line off the front of the stream. Returns it and the rest.

    The build line is the runner's first line, written before any student program ran,
    so it cannot be forged. Missing or malformed (the container died during the build),
    it is None and the rest is read as case lines, which will be missing too.
    """
    if not has_build:
        return None, stdout
    first, newline, rest = stdout.partition(b"\n")
    if not newline:
        return None, stdout
    build = _parse_build_line(first)
    if build is None:
        return None, stdout
    return build, rest


def _parse_build_line(line: bytes) -> BuildResult | None:
    try:
        data = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("build"), dict):
        return None
    build = data["build"]
    well_formed = (
        isinstance(build.get("output"), str)
        and isinstance(build.get("stderr_tail"), str)
        and _is_int(build.get("duration_ms"))
        and (build.get("exit_code") is None or _is_int(build.get("exit_code")))
        and build.get("killed_by") in (None, "time", "memory", "output")
        and (build.get("error") is None or isinstance(build.get("error"), str))
    )
    if not well_formed:
        return None
    return BuildResult(
        output=build["output"],
        stderr_tail=build["stderr_tail"],
        exit_code=build["exit_code"],
        duration_ms=build["duration_ms"],
        killed_by=build["killed_by"],
        error=build.get("error"),
    )


def _build_failed_result(case: CaseInput, build: BuildResult) -> RunResult:
    """What a case reports when the program did not build: the build's own facts."""
    return RunResult(
        name=case.name,
        output=build.output,
        stderr_tail=build.stderr_tail,
        exit_code=build.exit_code,
        duration_ms=0,
        killed_by=build.killed_by,
        build_failed=True,
    )


def _parse_results(stdout: bytes, cases: list[CaseInput]) -> list[RunResult]:
    """Turn the runner's JSON lines into results, in case order.

    Only complete lines count. The last piece of the stream is either empty or a line
    the container was cut off in the middle of. Lines that are invalid or do not belong
    to the next expected case are skipped: a student's program can also write to the
    runner's stdout, and D23 accepts that because all it can forge is its own result.
    """
    results: list[RunResult] = []
    for line in stdout.split(b"\n")[:-1]:
        if len(results) == len(cases):
            break
        result = _parse_result_line(line, expected_name=cases[len(results)].name)
        if result is not None:
            results.append(result)
    return results


def _parse_result_line(line: bytes, expected_name: str) -> RunResult | None:
    try:
        data = json.loads(line)
    except ValueError:  # not JSON, or not UTF-8
        return None
    if not isinstance(data, dict) or data.get("name") != expected_name:
        return None
    well_formed = (
        isinstance(data.get("output"), str)
        and isinstance(data.get("stderr_tail"), str)
        and _is_int(data.get("duration_ms"))
        and (data.get("exit_code") is None or _is_int(data.get("exit_code")))
        and data.get("killed_by") in (None, "time", "memory", "output")
        and _is_peak_memory(data.get("peak_memory_kb"))
    )
    if not well_formed:
        return None
    return RunResult(
        name=expected_name,
        output=data["output"],
        stderr_tail=data["stderr_tail"],
        exit_code=data["exit_code"],
        duration_ms=data["duration_ms"],
        killed_by=data["killed_by"],
        peak_memory_kb=data.get("peak_memory_kb"),
    )


def _is_int(value: object) -> bool:
    # bool is a subclass of int, and `true` is not a duration.
    return isinstance(value, int) and not isinstance(value, bool)


def _is_peak_memory(value: object) -> bool:
    # Missing or null means "not measured". A negative value would break the
    # database's check and lose the whole submission's results.
    if value is None:
        return True
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _unfinished_result(case: CaseInput, reason: KillReason) -> RunResult:
    return RunResult(
        name=case.name,
        output="",
        stderr_tail="",
        exit_code=None,
        duration_ms=0,
        killed_by=reason,
    )


def _docker_run_command(
    settings: SandboxConfig, image: str, container_name: str, *, with_build_dir: bool
) -> list[str]:
    # The only memory kill (D49). The runner and the interpreter live in the container
    # too, so a program allowed memory_mb must get room for them on top.
    container_memory_mb = settings.memory_mb + settings.runner_overhead_mb
    # Only tests and `make e2e` set an owner; production commands carry no second label.
    owner_flags: list[str] = []
    if settings.owner_label:
        owner_flags = ["--label", f"{OWNER_LABEL_KEY}={settings.owner_label}"]
    # The only directory that allows exec, for what a build makes (NFR-14, D55). Only
    # for a profile with a build: an interpreted language never gets one.
    build_dir_flags: list[str] = []
    if with_build_dir:
        build_dir_flags = [
            "--tmpfs",
            f"{BUILD_DIR}:rw,exec,nosuid,size={settings.build_tmp_size_mb}m",
        ]
    # No --rm: we remove the container ourselves, after reading its OOM flag.
    return [
        "docker",
        "run",
        # Forward our stdin pipe. No --tty: it would merge stdout and stderr.
        "--interactive",
        "--name",
        container_name,
        "--label",
        SANDBOX_LABEL,
        *owner_flags,
        # Never pull: the image is built on the host. A pull would reach the network and
        # could replace the sandbox image with whatever a registry serves under the tag.
        "--pull",
        "never",
        "--user",
        SANDBOX_USER,
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        # S108: this is the path inside the container, not a temp file on the host.
        f"/tmp:rw,noexec,nosuid,size={settings.tmp_size_mb}m",  # noqa: S108
        *build_dir_flags,
        "--memory",
        f"{container_memory_mb}m",
        # Equal to --memory, so there is no swap to escape into.
        "--memory-swap",
        f"{container_memory_mb}m",
        "--cpus",
        str(settings.cpus),
        "--pids-limit",
        str(settings.pids_limit),
        # No core dumps. A crashing program (a segmentation fault in native code) would
        # otherwise be dumped through the host's core_pattern, which can be a pipe to a
        # host program (WSL's crash capture, Ubuntu's apport): it took over a second per
        # crash here, and it hands the program's memory to a program outside the box.
        "--ulimit",
        "core=0",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        image,
        CONTAINER_SCRIPT,
    ]


def remove_leftover_containers(owner_label: str = "") -> int:
    """Remove sandbox containers that a crashed worker left behind, its ready ones too.
    Returns how many.

    Call once when the worker starts, before its job threads start. Safe only with ONE
    worker process: it would also remove the running containers of a second one
    (horizontal scaling is out of scope; D45). Never raises: if Docker is unreachable the jobs
    fail and are retried anyway, and the worker must still start.

    With an owner label (tests, `make e2e`) only containers that also carry it go.
    """
    owner_filter: list[str] = []
    if owner_label:
        owner_filter = ["--filter", f"label={OWNER_LABEL_KEY}={owner_label}"]
    try:
        listed = subprocess.run(  # noqa: S603
            [  # noqa: S607
                "docker",
                "ps",
                "--all",
                "--quiet",
                "--filter",
                f"label={SANDBOX_LABEL}",
                *owner_filter,
            ],
            capture_output=True,
            text=True,
            timeout=DOCKER_CALL_TIMEOUT_S,
            check=False,
        )
        container_ids = listed.stdout.split() if listed.returncode == 0 else []
        if container_ids:
            subprocess.run(  # noqa: S603
                ["docker", "rm", "--force", *container_ids],  # noqa: S607
                capture_output=True,
                timeout=DOCKER_CALL_TIMEOUT_S,
                check=False,
            )
    except (subprocess.TimeoutExpired, OSError):
        logger.warning("Could not clean up leftover sandbox containers")
        return 0
    return len(container_ids)


def sandbox_code_files(package_dir: Path | None = None) -> list[Path]:
    """The scripts of ours that sandbox images carry, in the order they are hashed:
    the runner (every image) and the Flask harness (the flask image, FR-73).

    From `package_dir` (the image build passes the tree it builds from), else next to
    the runner this process imported (the worker).
    """
    if package_dir is None:
        runner_path = runner.__file__
        if runner_path is None:
            raise RuntimeError("hintrun.runner has no source file to hash")
        package_dir = Path(runner_path).parent
    return [package_dir / RUNNER_FILE, package_dir / FLASK_HARNESS_FILE]


def runner_sha256(package_dir: Path | None = None) -> str:
    """The sha256 of the sandbox scripts, as `cat runner.py flask_harness.py |
    sha256sum` prints it (D53): one value for every image, so a stale harness stops
    the worker as a stale runner does.

    Call it once at startup and keep the value: the files on disk can change under a
    running worker (a `git pull`), and the runner in memory is what builds the
    requests. The worker never imports the harness; it is read from disk here, next to
    the runner.
    """
    digest = hashlib.sha256()
    for path in sandbox_code_files(package_dir):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def check_runner_version(image: str, expected_sha256: str) -> RunnerMismatch | None:
    """Compare the image's runner label with `expected_sha256`. None means they match.

    Reads the label with `docker image inspect`: never pulls, never starts a
    container. Never raises; an image Docker cannot show counts as a mismatch,
    because no job could run on it either.
    """
    label_template = "{{index .Config.Labels " + json.dumps(RUNNER_HASH_LABEL) + "}}"
    try:
        # S603/S607: fixed arguments plus the image name from our own config.
        inspected = subprocess.run(  # noqa: S603
            ["docker", "image", "inspect", "--format", label_template, image],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=DOCKER_CALL_TIMEOUT_S,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return RunnerMismatch(reason="image_unreadable", image_runner_sha256=None)
    if inspected.returncode != 0:
        return RunnerMismatch(reason="image_unreadable", image_runner_sha256=None)
    # A missing label prints "<no value>" (no labels at all) or nothing.
    found = inspected.stdout.strip()
    if found in ("", "<no value>"):
        return RunnerMismatch(reason="label_missing", image_runner_sha256=None)
    if found != expected_sha256:
        return RunnerMismatch(reason="label_differs", image_runner_sha256=found)
    return None


def _was_oom_killed(container_name: str) -> bool:
    try:
        # S603/S607: fixed arguments plus a container name we generated.
        result = subprocess.run(  # noqa: S603
            ["docker", "inspect", "--format", "{{.State.OOMKilled}}", container_name],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=DOCKER_CALL_TIMEOUT_S,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        # Unknown is reported as "not OOM": the exit code is still in the result.
        return False
    return result.returncode == 0 and result.stdout.strip() == "true"


def _stop(process: subprocess.Popen[bytes], container_name: str) -> None:
    """Remove the container and reap the docker client, on every path.

    Order matters (docs/sandbox-spike.md, finding 4): while the client is blocked
    writing into a pipe nobody reads, `docker rm -f` waits for it. Closing our ends
    of the pipes first lets the client fail fast instead.
    """
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is not None:
            stream.close()

    try:
        subprocess.run(  # noqa: S603
            ["docker", "rm", "--force", container_name],  # noqa: S607
            capture_output=True,
            timeout=DOCKER_CALL_TIMEOUT_S,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        # A cleanup failure must not replace the result we already have.
        logger.warning("Could not remove sandbox container %s", container_name)

    try:
        process.wait(timeout=DOCKER_CALL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _exchange_io(
    process: subprocess.Popen[bytes],
    stdin: bytes,
    deadline: float,
    stdout_limit: int,
) -> _Captured:
    """Feed stdin and read stdout/stderr until the container ends or must be stopped.

    Does the job of Popen.communicate(), which cannot stop at a byte limit.
    """
    if process.stdin is None or process.stdout is None or process.stderr is None:
        raise RuntimeError("docker run was started without stdin/stdout/stderr pipes")

    stdout = bytearray()
    stderr_tail = bytearray()
    stderr_total = 0
    pending_input = memoryview(stdin)

    with DefaultSelector() as selector:
        selector.register(process.stdout, EVENT_READ)
        selector.register(process.stderr, EVENT_READ)
        if pending_input:
            selector.register(process.stdin, EVENT_WRITE)
        else:
            process.stdin.close()

        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _Captured(bytes(stdout), bytes(stderr_tail), "time")

            for key, _ in selector.select(timeout=remaining):
                if key.fileobj is process.stdin:
                    pending_input = _write_some(key.fd, pending_input)
                    if not pending_input:
                        selector.unregister(process.stdin)
                        process.stdin.close()
                    continue

                chunk = os.read(key.fd, READ_CHUNK_BYTES)
                if not chunk:
                    selector.unregister(key.fileobj)
                elif key.fileobj is process.stdout:
                    stdout += chunk
                    if len(stdout) > stdout_limit:
                        return _Captured(
                            bytes(stdout[:stdout_limit]), bytes(stderr_tail), "output"
                        )
                else:
                    stderr_total += len(chunk)
                    stderr_tail += chunk
                    # The end of stderr is what matters: a traceback ends with the error.
                    del stderr_tail[:-RUNNER_STDERR_LIMIT_BYTES]
                    if stderr_total > RUNNER_STDERR_LIMIT_BYTES:
                        return _Captured(bytes(stdout), bytes(stderr_tail), "output")

    # Both streams are closed, but the program can still be running (it may have
    # closed them itself), so the deadline still applies.
    try:
        process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        return _Captured(bytes(stdout), bytes(stderr_tail), "time")
    return _Captured(bytes(stdout), bytes(stderr_tail), None)


def _write_some(fd: int, pending: memoryview) -> memoryview:
    """Write what the pipe can take now; return what is left."""
    try:
        # select said writable, so up to PIPE_BUF bytes go in without blocking.
        written = os.write(fd, pending[:PIPE_BUF])
    except BrokenPipeError:
        # The program exited or closed stdin without reading everything. That is
        # its choice, not our error: drop the rest.
        return pending[len(pending) :]
    return pending[written:]
