"""Runs one student program against every test case, inside the sandbox container.

Reads one JSON request on stdin (see docs/runner-design.md) and prints one JSON line
per case on stdout, as soon as that case is finished. A killed container therefore
loses only the unfinished cases.

Standard library only (D23): every sandbox image has a plain Python for this runner,
and anything installed there could be imported by student code.

Language-neutral (D55): the host sends the language profile's commands with each request
(the source file name, an optional build command, the run command, the memory baseline
command, an optional fork server). They come from the host's configuration, never from
the student, and are run as argument lists, never through a shell.

The runner reports facts and never judges them. Expected outputs never enter the
container; the host compares (D23).
"""

import functools
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from select import PIPE_BUF
from selectors import EVENT_READ, EVENT_WRITE, DefaultSelector, SelectorKey
from typing import IO, Any, Literal

# "memory" is never the assignment's limit (D49): that one is only measured, and the
# worker compares. It means the container's own memory limit killed the program.
KillReason = Literal["time", "memory", "output"]

EXIT_INVALID_INPUT = 2
# What a shell reports for a command it cannot start: not found, or not executable.
EXIT_NOT_FOUND = 127
EXIT_NOT_EXECUTABLE = 126
# How long the memory baseline probe may take to say it is ready. Part of the host's
# CONTAINER_STARTUP_MARGIN_S, so it never eats into the student's cases.
BASELINE_TIMEOUT_S = 1.0
# One fixed line on the runner's stderr; the host logs that it was seen, never the text.
BASELINE_WARNING = "hintrun-runner: memory baseline probe failed, baseline is 0"
BYTES_PER_KB = 1024
MS_PER_S = 1000

# How long one wait for pipe activity may take. It also bounds how late the deadline
# can fire.
SELECT_TIMEOUT_S = 0.01
EXIT_POLL_INTERVAL_S = 0.001
READ_CHUNK_BYTES = 16 * BYTES_PER_KB
GROUP_REAP_TIMEOUT_S = 1.0
GROUP_REAP_POLL_INTERVAL_S = 0.001
# The runner's work per step (the build, or one case) outside the step's own clock: the
# scratch directory, the group kill, waiting up to GROUP_REAP_TIMEOUT_S for the group to
# be reaped, the result line. The host adds it per step to the container deadline.
STEP_MARGIN_S = GROUP_REAP_TIMEOUT_S + 0.5
# A forked program starts with a copy of the runner's anonymous memory (RssAnon, read
# just before each case) plus the pages of its private file mappings that the fork
# copies too (its libraries' data): about 0.5 MB, measured in both images. A program
# whose peak stays within this of the copy never rose above what it inherited.
FORK_COPY_MARGIN_KB = 1024
# Not a sandbox limit: only how much of the end of stderr is reported. A traceback
# ends with the error, which is what the student needs.
STDERR_TAIL_BYTES = 2048
# The container's own cgroup (cgroup v2, private cgroup namespace). Its oom_kill counter
# says whether the kernel killed something for the container's memory limit.
CGROUP_MEMORY_EVENTS = Path("/sys/fs/cgroup/memory.events")
# Where a build writes the program it makes: the only place in the container that is
# both writable and allows exec (a tmpfs the host mounts only for profiles with a build,
# NFR-14). /tmp stays noexec.
BUILD_DIR = Path("/build")
# Replaced in the profile's commands. Paths only, made by the runner itself.
SOURCE_PLACEHOLDER = "{source}"
BUILD_DIR_PLACEHOLDER = "{build_dir}"
# A profile's fork server (D65): its two timeouts come with the program (config.toml).
FORK_SERVER_READY = b"ready"
FORK_SERVER_MESSAGE_MAX_BYTES = 64 * BYTES_PER_KB
# One fixed line on the runner's stderr, as BASELINE_WARNING: the profile's fork server
# did not start, so every case starts the usual way (slower, same results).
FORK_SERVER_WARNING = "hintrun-runner: fork server failed, cases start one by one"
# prctl(2): orphans of our descendants are adopted by us, not by process 1.
PR_SET_CHILD_SUBREAPER = 36


@dataclass(frozen=True)
class CaseInput:
    name: str
    input: str


@dataclass(frozen=True)
class Program:
    """How to build and run the student's code: the commands of a language profile (D55).

    `{source}` in a command becomes the path of the source file, `{build_dir}` the
    build directory. The baseline command prints one line once it is started and then
    waits for its stdin to close; its peak memory is what a program of this language
    uses before doing anything (D49).

    The fork server, when the profile has one (D65), is started once per request and
    starts the run and baseline commands as copies of itself, so a case does not pay
    the language's start-up (Flask's import); see _ForkServer.
    """

    source_file: str
    run_command: list[str]
    baseline_command: list[str]
    # None for a language without a build step (Python).
    build_command: list[str] | None
    build_time_limit_ms: int | None
    # None for a profile whose cases each start a new process the usual way.
    fork_server_command: list[str] | None = None
    # With a fork server only: how long it may take to say it is ready and to measure
    # the baseline through it, together; and to answer one start request (two forks,
    # a few ms; only a server the student's code stopped takes longer).
    fork_server_start_timeout_ms: int | None = None
    fork_server_reply_timeout_ms: int | None = None


@dataclass(frozen=True)
class RunRequest:
    code: str
    # Per case, in milliseconds: enforced exactly as the teacher set it.
    time_limit_ms: int
    # Not enforced in here any more (D49): the worker compares each case's peak with it.
    memory_limit_mb: int
    output_limit_kb: int
    cases: list[CaseInput]
    program: Program


@dataclass(frozen=True)
class RunResult:
    """Raw facts about one case. A killed case has no exit code but keeps what it printed."""

    name: str
    output: str
    stderr_tail: str
    exit_code: int | None
    duration_ms: int
    killed_by: KillReason | None
    # The program's own peak memory in KB: the kernel's peak for the process minus an
    # idle interpreter. It covers child processes the program waited for (the largest
    # peak, not the sum), not ones it left running. None when it could not be measured.
    peak_memory_kb: int | None = None
    # Set by the host, never by the runner: the build failed, so the case never ran and
    # output, stderr_tail, exit_code and killed_by are the build's.
    build_failed: bool = False


@dataclass(frozen=True)
class BuildResult:
    """Raw facts about the build step. Printed as {"build": ...} before any case line."""

    output: str
    stderr_tail: str
    exit_code: int | None
    duration_ms: int
    killed_by: KillReason | None
    # Set by the runner when the command exited 0 but made no program to run. The
    # message is also at the end of stderr_tail, where the student sees it.
    error: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.killed_by is None and self.exit_code == 0 and self.error is None


def build_allowance_s(program: Program) -> float:
    """What a build adds to the container's lifetime: its own limit and the runner's
    work around it. 0 without a build. Used by the host's deadline and lease check."""
    if program.build_time_limit_ms is None:
        return 0
    return program.build_time_limit_ms / MS_PER_S + STEP_MARGIN_S


def fork_server_allowance_s(program: Program) -> float:
    """What a fork server can add to the container's lifetime at worst: its start
    (before the usual baseline probe, which still runs if it fails) and one start
    request it does not answer (outside the case's clock). 0 without one."""
    if (
        program.fork_server_start_timeout_ms is None
        or program.fork_server_reply_timeout_ms is None
    ):
        return 0
    return (
        program.fork_server_start_timeout_ms + program.fork_server_reply_timeout_ms
    ) / MS_PER_S


class InvalidSandboxInputError(Exception):
    """Raised when the request on stdin is malformed."""


# --- Parsing the request ---------------------------------------------------------------


def parse_input(raw: str) -> RunRequest:
    """Validate the request by hand. Error messages name fields, never values, because
    values contain student code."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise InvalidSandboxInputError(f"Invalid JSON input: {error.msg}") from error

    if not isinstance(payload, dict):
        raise InvalidSandboxInputError("Input must be a JSON object.")

    required_keys = [
        "code",
        "time_limit_ms",
        "memory_limit_mb",
        "output_limit_kb",
        "cases",
        "program",
    ]
    for key in required_keys:
        if key not in payload:
            raise InvalidSandboxInputError(f"Missing required key: {key}")

    if not isinstance(payload["code"], str):
        raise InvalidSandboxInputError("The 'code' field must be a string.")

    return RunRequest(
        code=payload["code"],
        time_limit_ms=_positive_integer(payload["time_limit_ms"], "time_limit_ms"),
        memory_limit_mb=_positive_integer(
            payload["memory_limit_mb"], "memory_limit_mb"
        ),
        output_limit_kb=_positive_integer(
            payload["output_limit_kb"], "output_limit_kb"
        ),
        cases=_parse_cases(payload["cases"]),
        program=_parse_program(payload["program"]),
    )


def _parse_program(raw: Any) -> Program:
    if not isinstance(raw, dict):
        raise InvalidSandboxInputError("The 'program' field must be a JSON object.")
    for key in ("source_file", "run_command", "baseline_command"):
        if key not in raw:
            raise InvalidSandboxInputError(f"Missing required key: program.{key}")
    source_file = raw["source_file"]
    # A plain file name: it is joined to the scratch and build directories.
    if (
        not isinstance(source_file, str)
        or source_file in ("", ".", "..")
        or "/" in source_file
        or "\0" in source_file
    ):
        raise InvalidSandboxInputError(
            "The 'program.source_file' field must be a plain file name."
        )
    build_command = raw.get("build_command")
    build_time_limit_ms = raw.get("build_time_limit_ms")
    if build_command is None:
        if build_time_limit_ms is not None:
            raise InvalidSandboxInputError(
                "The 'program.build_time_limit_ms' field needs a build command."
            )
    else:
        build_command = _command(build_command, "build_command")
        build_time_limit_ms = _positive_integer(
            build_time_limit_ms, "program.build_time_limit_ms"
        )
    fork_server_command = raw.get("fork_server_command")
    timeouts = {
        name: raw.get(name)
        for name in ("fork_server_start_timeout_ms", "fork_server_reply_timeout_ms")
    }
    if fork_server_command is None:
        for name, value in timeouts.items():
            if value is not None:
                raise InvalidSandboxInputError(
                    f"The 'program.{name}' field needs a fork server command."
                )
    else:
        fork_server_command = _command(fork_server_command, "fork_server_command")
        timeouts = {
            name: _positive_integer(value, f"program.{name}")
            for name, value in timeouts.items()
        }
    return Program(
        source_file=source_file,
        run_command=_command(raw["run_command"], "run_command"),
        baseline_command=_command(raw["baseline_command"], "baseline_command"),
        build_command=build_command,
        build_time_limit_ms=build_time_limit_ms,
        fork_server_command=fork_server_command,
        fork_server_start_timeout_ms=timeouts["fork_server_start_timeout_ms"],
        fork_server_reply_timeout_ms=timeouts["fork_server_reply_timeout_ms"],
    )


def _command(value: Any, field_name: str) -> list[str]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(part, str) and part for part in value)
    ):
        raise InvalidSandboxInputError(
            f"The 'program.{field_name}' field must be a non-empty list of "
            "non-empty strings."
        )
    return list(value)


def _positive_integer(value: Any, field_name: str) -> int:
    # bool is a subclass of int, so `true` would otherwise pass as a limit of 1.
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidSandboxInputError(
            f"The '{field_name}' field must be a positive integer."
        )
    return value


def _parse_cases(raw_cases: Any) -> list[CaseInput]:
    if not isinstance(raw_cases, list):
        raise InvalidSandboxInputError("The 'cases' field must be a list.")
    if not raw_cases:
        raise InvalidSandboxInputError(
            "The 'cases' list must contain at least one case."
        )
    return [_parse_case(raw_case, index) for index, raw_case in enumerate(raw_cases)]


def _parse_case(raw_case: Any, index: int) -> CaseInput:
    # Unknown keys such as expected_output are ignored on purpose: they must never be
    # kept inside the container (D23).
    if not isinstance(raw_case, dict):
        raise InvalidSandboxInputError(f"Case at index {index} must be a JSON object.")
    if "name" not in raw_case or "input" not in raw_case:
        raise InvalidSandboxInputError(
            f"Case at index {index} must contain 'name' and 'input' fields."
        )
    for field_name in ("name", "input"):
        if not isinstance(raw_case[field_name], str):
            raise InvalidSandboxInputError(
                f"The '{field_name}' field in case at index {index} must be a string."
            )
    return CaseInput(name=raw_case["name"], input=raw_case["input"])


# --- Running one case ------------------------------------------------------------------


class _Capture:
    """What the program printed, bounded so that a flood cannot fill the runner's memory."""

    def __init__(self, output_limit_bytes: int) -> None:
        self._limit = output_limit_bytes
        self._stderr_total = 0
        self.stdout = bytearray()
        self.stderr_tail = bytearray()

    def append_stdout(self, chunk: bytes) -> bool:
        """Store a chunk. Returns True when the stdout limit is exceeded."""
        self.stdout.extend(chunk)
        if len(self.stdout) <= self._limit:
            return False
        del self.stdout[self._limit :]
        return True

    def append_stderr(self, chunk: bytes) -> bool:
        """Keep the end of stderr. Returns True when the total stderr limit is exceeded."""
        self._stderr_total += len(chunk)
        self.stderr_tail.extend(chunk)
        del self.stderr_tail[:-STDERR_TAIL_BYTES]
        return self._stderr_total > self._limit


@dataclass
class _ForkedProgram:
    """A program the fork server started: the runner's own child (it adopted it), with
    the runner's ends of its three pipes. What the case code uses of a Popen."""

    pid: int
    stdin: IO[bytes] | None
    stdout: IO[bytes] | None
    stderr: IO[bytes] | None
    returncode: int | None = None


_Process = subprocess.Popen[bytes] | _ForkedProgram


def run_case(
    request: RunRequest, case: CaseInput, fork_server: "_ForkServer | None" = None
) -> RunResult:
    """Run the student code once, feeding it the case input, and report what happened.

    Guarantees: the call never outlives the time limit by more than a moment, never
    holds more than the output limit in memory, and leaves no process and no file
    behind, whatever happens.

    Memory is measured, not limited (D49): the program may use more than
    memory_limit_mb, and the worker compares the reported peak with the limit. Only the
    container's memory limit kills, and then the case is reported as killed for memory.

    With a fork server the program starts as a copy of it, and its baseline is the
    server's (measured the same way); if the server cannot start it, the program
    starts the usual way and is measured against the usual baseline.
    """
    program = request.program
    # Measured before the clock starts, so the probe never counts as the student's time.
    baseline_kb: int | None = None
    if fork_server is None or not fork_server.usable:
        baseline_kb = _baseline_kb(
            tuple(program.baseline_command), program.source_file, request.code
        )
    with tempfile.TemporaryDirectory(
        prefix="hintrun-case-", ignore_cleanup_errors=True
    ) as scratch:
        # A fresh directory per case: nothing a case writes can reach the next one, and
        # the program cannot have modified the code file it is about to run.
        scratch_dir = Path(scratch)
        source = scratch_dir / program.source_file
        source.write_text(request.code, encoding="utf-8")

        capture = _Capture(request.output_limit_kb * BYTES_PER_KB)
        # Per case, right before the program starts: the runner's own memory moves
        # from case to case (a case with a lot of output leaves it bigger).
        inherited_kb = _inherited_kb()
        execution = _execute(
            _expand(program.run_command, source),
            scratch_dir,
            case.input.encode(),
            request.time_limit_ms,
            capture,
            fork_server,
        )

    if execution.forked and fork_server is not None:
        # A copy of the server, not of the runner: it starts at the server's size,
        # which the server's baseline already holds.
        baseline_kb = fork_server.baseline_kb
        inherited_kb = None
    elif baseline_kb is None:
        # The server failed during this case; measured after it, still off the clock.
        baseline_kb = _baseline_kb(
            tuple(program.baseline_command), program.source_file, request.code
        )
    return RunResult(
        name=case.name,
        output=capture.stdout.decode(errors="replace"),
        stderr_tail=capture.stderr_tail.decode(errors="replace"),
        exit_code=execution.exit_code,
        duration_ms=execution.duration_ms,
        killed_by=execution.killed_by,
        peak_memory_kb=_own_memory_kb(execution.max_rss_kb, baseline_kb, inherited_kb),
    )


def run_build(request: RunRequest) -> BuildResult | None:
    """Run the profile's build command once, before any case. None without one.

    The source file and everything the build makes live in BUILD_DIR, the only
    directory where a program may be executed from (NFR-14). Its input is empty; its
    time is the profile's build limit, its output the same limit as a case's.
    """
    program = request.program
    if program.build_command is None or program.build_time_limit_ms is None:
        return None
    source = BUILD_DIR / program.source_file
    source.write_text(request.code, encoding="utf-8")
    capture = _Capture(request.output_limit_kb * BYTES_PER_KB)
    execution = _execute(
        _expand(program.build_command, source),
        BUILD_DIR,
        b"",
        program.build_time_limit_ms,
        capture,
    )
    error = None
    if execution.exit_code == 0 and execution.killed_by is None:
        error = _missing_program(program, source)
        if error is not None:
            capture.append_stderr(error.encode())
    return BuildResult(
        output=capture.stdout.decode(errors="replace"),
        stderr_tail=capture.stderr_tail.decode(errors="replace"),
        exit_code=execution.exit_code,
        duration_ms=execution.duration_ms,
        killed_by=execution.killed_by,
        error=error,
    )


def _missing_program(program: Program, source: Path) -> str | None:
    """Why a build that exited 0 made nothing the cases can start, None if it did.

    Only a run command that starts a file in BUILD_DIR is checked: an interpreter on
    PATH is the image's business, not the build's.
    """
    executable = _expand(program.run_command, source)[0]
    if not executable.startswith(f"{BUILD_DIR}/"):
        return None
    if os.path.isfile(executable) and os.access(executable, os.X_OK):
        return None
    return f"The build finished but made no program to run ({executable}).\n"


def result_lines(request: RunRequest) -> Iterator[str]:
    """The JSON lines of one request, each made when its step is finished.

    With a build step, its line comes first; a failed build is the only line, because
    a program that did not build cannot run. After a build, every case starts from
    the build directory exactly as the build left it.
    """
    build = run_build(request)
    built: list[_BuiltFile] | None = None
    if build is not None:
        yield json.dumps({"build": asdict(build)})
        if not build.succeeded:
            return
        built = _snapshot_build_dir()
    fork_server = _start_fork_server(request.program, request.code)
    try:
        for case in request.cases:
            if built is not None:
                # A case can overwrite the program or leave files in the build
                # directory, which allows exec; the next case must not see any of it.
                _restore_build_dir(built)
            yield json.dumps(asdict(run_case(request, case, fork_server)))
    finally:
        if fork_server is not None:
            fork_server.close()


@dataclass(frozen=True)
class _BuiltFile:
    """One entry of the build directory, kept in the runner's memory between cases.

    Memory, not a file: everything writable in the container is writable by the
    student's program too (same uid).
    """

    relative_path: str
    mode: int
    # File content, or None for a directory.
    content: bytes | None = None
    # Target of a symbolic link.
    link_target: str | None = None


def _snapshot_build_dir() -> list[_BuiltFile]:
    """Everything the build left in BUILD_DIR, parents before children."""
    snapshot: list[_BuiltFile] = []
    for directory, dir_names, file_names in os.walk(BUILD_DIR):
        dir_names.sort()
        for name in sorted(dir_names + file_names):
            path = Path(directory) / name
            relative = str(path.relative_to(BUILD_DIR))
            info = path.lstat()
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISLNK(info.st_mode):
                snapshot.append(
                    _BuiltFile(relative, mode, link_target=os.readlink(path))
                )
            elif stat.S_ISDIR(info.st_mode):
                snapshot.append(_BuiltFile(relative, mode))
            elif stat.S_ISREG(info.st_mode):
                snapshot.append(_BuiltFile(relative, mode, content=path.read_bytes()))
    # Top-down walk: a directory is listed before anything inside it.
    return snapshot


def _restore_build_dir(snapshot: list[_BuiltFile]) -> None:
    """Empty BUILD_DIR completely, then put back what the build left there."""
    _remove_contents(BUILD_DIR)
    directories: list[_BuiltFile] = []
    for entry in snapshot:
        path = BUILD_DIR / entry.relative_path
        if entry.link_target is not None:
            os.symlink(entry.link_target, path)
        elif entry.content is None:
            path.mkdir()
            directories.append(entry)
        else:
            path.write_bytes(entry.content)
            os.chmod(path, entry.mode)
    # Directory modes last, deepest first: a read-only directory must not stop its own
    # contents (or a subdirectory's mode) from being put back.
    for entry in reversed(directories):
        os.chmod(BUILD_DIR / entry.relative_path, entry.mode)


def _remove_contents(directory: Path) -> None:
    """Delete everything inside `directory`, even entries a program made unreadable.

    The directory itself stays: BUILD_DIR is a mount point owned by root.
    """
    for entry in os.scandir(directory):
        if entry.is_dir(follow_symlinks=False):
            # The program may have taken away its own permissions; same uid, so we
            # can give them back.
            os.chmod(entry.path, stat.S_IRWXU)
            _remove_contents(Path(entry.path))
            os.rmdir(entry.path)
        else:
            os.unlink(entry.path)


def _expand(command: list[str], source: Path) -> list[str]:
    return [
        part.replace(SOURCE_PLACEHOLDER, str(source)).replace(
            BUILD_DIR_PLACEHOLDER, str(BUILD_DIR)
        )
        for part in command
    ]


@dataclass(frozen=True)
class _Execution:
    exit_code: int | None
    duration_ms: int
    killed_by: KillReason | None
    # The kernel's peak for the process, before the baseline is taken off.
    max_rss_kb: int | None
    # Started as a copy of the profile's fork server, not as a new program.
    forked: bool = False


def _execute(
    argv: list[str],
    work_dir: Path,
    input_bytes: bytes,
    time_limit_ms: int,
    capture: _Capture,
    fork_server: "_ForkServer | None" = None,
) -> _Execution:
    """Run one command under the time and output limits, and stop everything it started.

    A command that cannot be started at all (missing, not executable) is reported
    like a shell would: exit code 127 or 126 and the reason on stderr.
    """
    oom_kills_before = _oom_kill_count()
    started = time.monotonic()
    deadline = started + time_limit_ms / MS_PER_S
    proc: _Process | None = None
    if fork_server is not None and fork_server.usable:
        proc = fork_server.start(argv, work_dir, deadline)
        if proc is None:
            # The server failed (at most once per request): the wait for it is not
            # the student's time. The host's deadline allows for it.
            started = time.monotonic()
            deadline = started + time_limit_ms / MS_PER_S
    forked = proc is not None
    if proc is None:
        try:
            proc = _start_program(argv, work_dir)
        except OSError as error:
            capture.append_stderr(
                f"Could not start {argv[0]}: {error.strerror}\n".encode()
            )
            not_found = isinstance(error, FileNotFoundError)
            return _Execution(
                exit_code=EXIT_NOT_FOUND if not_found else EXIT_NOT_EXECUTABLE,
                duration_ms=0,
                killed_by=None,
                max_rss_kb=None,
            )
    max_rss_kb: int | None = None
    try:
        killed_by = _supervise(proc, input_bytes, capture, deadline)
        if killed_by is None:
            max_rss_kb = _wait_for_exit(proc, deadline)
            if max_rss_kb is None:
                # The program closed its output but keeps running.
                killed_by = "time"
        duration_ms = int((time.monotonic() - started) * 1000)
    finally:
        stopped_max_rss_kb = _stop(proc)
    if max_rss_kb is None:
        max_rss_kb = stopped_max_rss_kb
    if _oom_killed_since(oom_kills_before):
        # The container's limit, not the assignment's: the kernel killed the
        # program (or one of its children). The program saw SIGKILL; the
        # student should see why.
        killed_by = "memory"
    return _Execution(
        exit_code=None if killed_by else proc.returncode,
        duration_ms=duration_ms,
        killed_by=killed_by,
        max_rss_kb=max_rss_kb,
        forked=forked,
    )


def _own_memory_kb(
    max_rss_kb: int | None, baseline_kb: int, inherited_kb: int | None
) -> int | None:
    """What the program used on top of an idle program of its language, never below 0.

    ru_maxrss has a floor: a new process starts as a copy of the runner, and the kernel
    keeps that copy's peak when the program is loaded (main() forks instead of vforking
    to keep the copy small). `inherited_kb` is that copy, measured just before this
    case's program started. A program whose peak never rose above it used at most
    copy - idle of its own, and the kernel says nothing more: it reads as 0, near the
    truth for the small programs that end there. The gap is about 5 MB for Python and
    about 15 MB for NASM, whose idle program is only its libc; each profile's
    min_memory_limit_mb is above it. Above the copy the reading is exact.
    """
    if max_rss_kb is None:
        return None
    if inherited_kb is not None and max_rss_kb <= inherited_kb + FORK_COPY_MARGIN_KB:
        return 0
    return max(0, max_rss_kb - baseline_kb)


def _inherited_kb() -> int | None:
    """The runner's anonymous memory now (RssAnon): what a program forked now copies.

    VmRSS would be too much: shared file pages (the interpreter, libc) are not copied
    at a fork. None where /proc says nothing (then readings keep the floor).
    """
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("RssAnon:"):
                    return int(line.split()[1])  # reported in kB
    except OSError:
        pass
    return None


def _start_program(argv: list[str], work_dir: Path) -> subprocess.Popen[bytes]:
    # S603: running untrusted code is the whole purpose; the container is the sandbox.
    # The command is the profile's, from the host; only the source file is the student's.
    return subprocess.Popen(  # noqa: S603
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=work_dir,
        env={**os.environ, "TMPDIR": str(work_dir)},
        # The program leads its own process group, so one signal reaches its children too.
        start_new_session=True,
    )


def _supervise(
    proc: _Process,
    input_bytes: bytes,
    capture: _Capture,
    deadline: float,
) -> KillReason | None:
    """Feed stdin and collect stdout and stderr until every pipe is closed.

    Returns why the program had to be stopped, or None when its pipes simply closed.
    One loop watches the deadline and the pipes, so nothing can block it.
    """
    if proc.stdin is None or proc.stdout is None or proc.stderr is None:
        raise RuntimeError("Popen was started without all three pipes")
    stdin_fd = proc.stdin.fileno()

    pending_input = input_bytes

    with DefaultSelector() as selector:
        selector.register(stdin_fd, EVENT_WRITE)
        selector.register(proc.stdout.fileno(), EVENT_READ, capture.append_stdout)
        selector.register(proc.stderr.fileno(), EVENT_READ, capture.append_stderr)

        while selector.get_map():
            if time.monotonic() >= deadline:
                return "time"

            for key, _ in selector.select(timeout=SELECT_TIMEOUT_S):
                if key.fd == stdin_fd:
                    pending_input = _send_input(proc.stdin, selector, pending_input)
                elif _read_chunk(selector, key):
                    return "output"
    return None


def _send_input(stdin: Any, selector: DefaultSelector, pending: bytes) -> bytes:
    """Write the next small piece of the input and return what is left.

    Never writes more than PIPE_BUF: a pipe that reports "writable" only promises room
    for that much, and a bigger blocking write would freeze the whole loop.
    """
    chunk, rest = pending[:PIPE_BUF], pending[PIPE_BUF:]
    try:
        os.write(stdin.fileno(), chunk)
    except BrokenPipeError:
        # The program stopped reading (or exited). That is its own business, not an error.
        rest = b""
    if not rest:
        # Closing is what tells the program "end of input" (sys.stdin.read() waits for it).
        selector.unregister(stdin.fileno())
        stdin.close()
    return rest


def _read_chunk(selector: DefaultSelector, key: SelectorKey) -> bool:
    """Read what is available from one output pipe. Returns True when it exceeds its limit."""
    chunk = os.read(key.fd, READ_CHUNK_BYTES)
    if not chunk:
        selector.unregister(key.fd)  # the program closed this stream
        return False
    return bool(key.data(chunk))


def _wait_for_exit(proc: _Process, deadline: float) -> int | None:
    """Wait until the program exits or the deadline passes.

    Returns its ru_maxrss in KB once it has exited, None if it is still running.
    """
    while True:
        max_rss_kb = _reap(proc, block=False)
        if max_rss_kb is not None or time.monotonic() >= deadline:
            return max_rss_kb
        time.sleep(EXIT_POLL_INTERVAL_S)


def _reap(proc: _Process, *, block: bool) -> int | None:
    """Reap the program with wait4, the only call that also returns its peak memory.

    Returns ru_maxrss in KB, or None if it has not exited (or was already reaped).
    Popen.wait() and Popen.poll() would reap it too and throw the peak away, so they are
    never called before this; setting returncode tells Popen the process is gone.
    """
    if proc.returncode is not None:
        return None
    pid, status, usage = os.wait4(proc.pid, 0 if block else os.WNOHANG)
    if pid == 0:
        return None
    proc.returncode = os.waitstatus_to_exitcode(status)
    return int(usage.ru_maxrss)  # KB on Linux


def _vm_hwm_kb(pid: int) -> int:
    """Peak resident memory (VmHWM) of a live process, 0 if it is already gone."""
    try:
        with open(f"/proc/{pid}/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1])  # reported in kB
    except OSError:
        pass  # the process has exited
    return 0


def _oom_kill_count() -> int | None:
    """How often the kernel has killed a process for the container's memory limit.

    None where there is no such counter (outside a container, or cgroup v1). Then a
    program killed for the container's memory shows up as a crash, not as `memory`.
    """
    try:
        events = CGROUP_MEMORY_EVENTS.read_text(encoding="ascii")
    except OSError:
        return None
    for line in events.splitlines():
        key, _, value = line.partition(" ")
        if key == "oom_kill":
            return int(value)
    return None


def _oom_killed_since(count_before: int | None) -> bool:
    count_after = _oom_kill_count()
    if count_before is None or count_after is None:
        return False
    return count_after > count_before


@functools.cache
def _baseline_kb(baseline_command: tuple[str, ...], source_file: str, code: str) -> int:
    """Peak memory of an idle program of the language that runs the student code.

    Measured once per request (the cache), before the first case. The probe (the
    profile's baseline command, with `{source}` a copy of the code in its own
    directory) prints a line only after its start-up is over, otherwise the peak would
    still be growing while we read it. Read from /proc (VmHWM) and not with wait4: the
    probe's ru_maxrss would carry the runner's own peak (see _own_memory_kb), and the
    baseline must be the idle program alone.

    A probe that cannot start or prints nothing within BASELINE_TIMEOUT_S is a profile
    problem, not the student's: the baseline is 0 (readings are then too high by the
    idle program's size), and one fixed warning on the runner's stderr tells the host.
    """
    with tempfile.TemporaryDirectory(
        prefix="hintrun-baseline-", ignore_cleanup_errors=True
    ) as scratch:
        source = Path(scratch) / source_file
        source.write_text(code, encoding="utf-8")
        try:
            # S603: the profile's command from the host's configuration.
            probe = subprocess.Popen(  # noqa: S603
                _expand(list(baseline_command), source),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=scratch,
            )
        except OSError:
            print(BASELINE_WARNING, file=sys.stderr, flush=True)
            return 0
        try:
            if probe.stdout is None or not _ready_line(
                probe.stdout, BASELINE_TIMEOUT_S
            ):
                print(BASELINE_WARNING, file=sys.stderr, flush=True)
                return 0
            return _vm_hwm_kb(probe.pid)
        finally:
            probe.kill()
            probe.wait()
            for pipe in (probe.stdin, probe.stdout):
                if pipe is not None:
                    pipe.close()


def _ready_line(stream: Any, timeout_s: float) -> bool:
    """Wait until `stream` delivers a whole line. False on timeout or end of stream."""
    give_up_at = time.monotonic() + timeout_s
    received = b""
    with DefaultSelector() as selector:
        selector.register(stream.fileno(), EVENT_READ)
        while b"\n" not in received:
            remaining = give_up_at - time.monotonic()
            if remaining <= 0 or not selector.select(timeout=remaining):
                return False
            chunk = os.read(stream.fileno(), READ_CHUNK_BYTES)
            if not chunk:
                return False  # the probe ended without saying it is ready
            received += chunk
    return True


def _stop(proc: _Process) -> int | None:
    """Make sure nothing of this case survives: kill the whole group, reap, close pipes.

    Runs on every path, so a program that exited normally but left a background process
    behind cannot disturb the next case. Returns the program's ru_maxrss in KB if it is
    reaped here, so a program killed for time or output still reports its peak.
    """
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # the group is already empty
    # Reaped before the group: _reap_children_of_group would otherwise take the
    # program with waitpid and lose its peak.
    max_rss_kb = _reap(proc, block=True)
    _wait_until_group_is_gone(proc.pid)
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            pipe.close()
    return max_rss_kb


def _wait_until_group_is_gone(process_group: int) -> None:
    """Wait until every killed process of the group is reaped, so its slot is free again.

    A dead process keeps counting against the container's process limit until somebody
    reaps it. Inside the container the runner is process 1, so the orphans of a killed
    program become its children and nobody else will ever reap them. Without this, a
    fork bomb in one case leaves the following cases unable to start a single process.
    Bounded, so a process stuck in the kernel cannot hold the runner forever.
    """
    give_up_at = time.monotonic() + GROUP_REAP_TIMEOUT_S
    while time.monotonic() < give_up_at:
        _reap_children_of_group(process_group)
        try:
            os.killpg(
                process_group, 0
            )  # signal 0 only asks "does the group still exist?"
        except ProcessLookupError:
            return
        time.sleep(GROUP_REAP_POLL_INTERVAL_S)


def _reap_children_of_group(process_group: int) -> None:
    while True:
        try:
            # A negative pid means "any child in this process group", so nothing
            # unrelated to the case can be reaped by accident.
            reaped_pid, _ = os.waitpid(-process_group, os.WNOHANG)
        except ChildProcessError:
            return  # no children left in the group (or they were never ours)
        if reaped_pid == 0:
            return  # the remaining ones are still dying


# --- Fork server (D65) -----------------------------------------------------------------


class _ForkServer:
    """The profile's fork server: a process of the language with its start-up done
    (for Flask, the import), started once per request, which starts the run and
    baseline commands as copies of itself instead of as new programs.

    Protocol (the server's half is flask_harness.serve): a SOCK_SEQPACKET socket as the
    server's stdin; it sends "ready", then answers each command (JSON argv, cwd, env,
    with the three pipe ends as file descriptors) with {"pid": N} or {"refused": why}.
    The started process is the runner's own child (the server forks twice and the
    runner adopts the orphan), in its own session, with pipes the runner made: from
    then on it is supervised, killed and reaped (wait4, its peak memory) exactly like a
    program started with Popen. The server never runs the student's code, and no
    started process outlives its case, so every case starts from the same state.

    Any failure (the server died, was stopped by a case's code, refused a command)
    closes it for good, and every later case starts the usual way: slower, same
    results. Only the student's own code can cause that mid-request.
    """

    def __init__(
        self,
        process: subprocess.Popen[bytes],
        channel: socket.socket,
        reply_timeout_s: float,
    ) -> None:
        self._process = process
        self._channel = channel
        self._reply_timeout_s = reply_timeout_s
        self.usable = True
        # The baseline of a program started through this server; set once measured.
        self.baseline_kb = 0

    def wait_ready(self, give_up_at: float) -> bool:
        return self._receive(give_up_at) == FORK_SERVER_READY

    def start(
        self, argv: list[str], work_dir: Path, give_up_at: float
    ) -> _ForkedProgram | None:
        """Start `argv` in `work_dir` as a copy of the server. None if it cannot, and
        then the server is closed."""
        if not self.usable:
            return None
        pipes: list[tuple[int, int]] = []
        try:
            for _ in range(3):
                pipes.append(os.pipe())
        except OSError:  # no file descriptors left: start it the usual way
            for read_end, write_end in pipes:
                os.close(read_end)
                os.close(write_end)
            self.close()
            return None
        (stdin_read, stdin_write), (stdout_read, stdout_write) = pipes[:2]
        stderr_read, stderr_write = pipes[2]
        theirs = (stdin_read, stdout_write, stderr_write)
        command = {
            "argv": argv,
            "cwd": str(work_dir),
            # As _start_program sets it.
            "env": {"TMPDIR": str(work_dir)},
        }
        reply_by = min(give_up_at, time.monotonic() + self._reply_timeout_s)
        try:
            socket.send_fds(self._channel, [json.dumps(command).encode()], theirs)
            pid = self._started_pid(reply_by)
        except OSError:
            pid = None
        finally:
            # Only the started process may hold these: its end of a pipe closing is
            # what tells the runner it finished.
            for fd in theirs:
                os.close(fd)
        if pid is not None and not _let_go(pid, reply_by):
            _kill_and_reap(pid)
            pid = None
        if pid is None:
            for fd in (stdin_write, stdout_read, stderr_read):
                os.close(fd)
            self.close()
            return None
        return _ForkedProgram(
            pid=pid,
            stdin=os.fdopen(stdin_write, "wb", buffering=0),
            stdout=os.fdopen(stdout_read, "rb", buffering=0),
            stderr=os.fdopen(stderr_read, "rb", buffering=0),
        )

    def _started_pid(self, give_up_at: float) -> int | None:
        reply = self._receive(give_up_at)
        if reply is None:
            return None
        try:
            pid = json.loads(reply)["pid"]
        except (ValueError, KeyError, TypeError):
            return None  # refused, or not an answer
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
            return None
        return pid

    def _receive(self, give_up_at: float) -> bytes | None:
        """The server's next message; None on timeout or once it is gone."""
        with DefaultSelector() as selector:
            selector.register(self._channel, EVENT_READ)
            remaining = give_up_at - time.monotonic()
            if remaining <= 0 or not selector.select(timeout=remaining):
                return None
        return self._channel.recv(FORK_SERVER_MESSAGE_MAX_BYTES) or None

    def close(self) -> None:
        """Stop the server (and a start it was in the middle of) and reap it."""
        if not self.usable:
            return
        self.usable = False
        self._channel.close()
        try:
            os.killpg(self._process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # already gone (a case's code may have killed it)
        self._process.wait()
        _kill_leftover_children()


def _let_go(pid: int, give_up_at: float) -> bool:
    """Continue a started process that waits stopped for us (it stops itself once its
    pid is sent). False if it is not stopped by `give_up_at`: someone else (a process
    a student's earlier case left running) continued it, or killed it, before we did.
    Such a process may have run unsupervised, so it is never used."""
    while True:
        try:
            # WNOWAIT: nothing is reaped here.
            found = os.waitid(
                os.P_PID, pid, os.WSTOPPED | os.WEXITED | os.WNOHANG | os.WNOWAIT
            )
        except ChildProcessError:
            return False  # not our child, which should never happen
        if found is not None:
            if found.si_code != os.CLD_STOPPED:
                return False
            os.kill(pid, signal.SIGCONT)
            return True
        if time.monotonic() >= give_up_at:
            return False
        time.sleep(EXIT_POLL_INTERVAL_S)


def _kill_and_reap(pid: int) -> None:
    """A started process we will not use, with whatever it started."""
    for kill in (os.killpg, os.kill):
        try:
            kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        os.waitpid(pid, 0)
    except ChildProcessError:
        pass


def _kill_leftover_children() -> None:
    """Kill and reap every child the runner still has once the server is gone.

    Called only between cases, when no case process of ours is alive, so any child is
    a leftover: a started process whose pid never reached us (stopped, or still on its
    way to stopping itself), a middle process orphaned by the server's kill, a process
    an earlier case left running that we adopted. Killing one can orphan more (they
    become ours), hence the loop, bounded like a case's group reaping.
    """
    give_up_at = time.monotonic() + GROUP_REAP_TIMEOUT_S
    while time.monotonic() < give_up_at:
        children = _child_pids()
        if not children:
            return
        for pid in children:
            _kill_and_reap(pid)


def _child_pids() -> list[int]:
    """The runner's children, from /proc (waitid cannot list running ones)."""
    me = os.getpid()
    children = []
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            with open(f"/proc/{entry.name}/stat", "rb") as stat_file:
                stat_line = stat_file.read()
        except OSError:
            continue  # gone meanwhile
        # The fields after the ")" that closes the command name: state, then ppid.
        parent = int(stat_line.rsplit(b")", 1)[1].split()[1])
        if parent == me:
            children.append(int(entry.name))
    return children


def _start_fork_server(program: Program, code: str) -> _ForkServer | None:
    """The profile's fork server, ready and with its baseline measured. None when the
    profile has none, or when it failed: then one fixed warning on stderr, since no
    student code has run yet and the profile or image is at fault."""
    if (
        program.fork_server_command is None
        or program.fork_server_start_timeout_ms is None
        or program.fork_server_reply_timeout_ms is None
    ):
        return None
    give_up_at = time.monotonic() + program.fork_server_start_timeout_ms / MS_PER_S
    server = _launch_fork_server(
        program.fork_server_command, program.fork_server_reply_timeout_ms / MS_PER_S
    )
    if server is not None:
        baseline_kb = None
        if server.wait_ready(give_up_at):
            baseline_kb = _forked_baseline_kb(server, program, code, give_up_at)
        if baseline_kb is not None:
            server.baseline_kb = baseline_kb
            return server
        server.close()
    print(FORK_SERVER_WARNING, file=sys.stderr, flush=True)
    return None


def _launch_fork_server(
    command: list[str], reply_timeout_s: float
) -> _ForkServer | None:
    if not _adopts_orphans():
        return None
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        # S603: the profile's command from the host's configuration. Its own session,
        # so close() reaches a start it was in the middle of, and a case's group kill
        # never reaches it.
        process = subprocess.Popen(  # noqa: S603
            command,
            stdin=theirs.fileno(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        ours.close()
        return None
    finally:
        theirs.close()
    return _ForkServer(process, ours, reply_timeout_s)


def _adopts_orphans() -> bool:
    """Whether a process the fork server starts becomes our child. It is orphaned at
    once, and an orphan goes to process 1 (the runner, in the container) or to the
    nearest child subreaper, which the runner makes itself elsewhere (tests)."""
    if os.getpid() == 1:
        return True
    # Imported only here: in the container the runner is process 1, and a bigger
    # runner raises the memory floor of every program it starts (D56).
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    return int(libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)) == 0


def _forked_baseline_kb(
    server: _ForkServer, program: Program, code: str, give_up_at: float
) -> int | None:
    """The baseline command's peak, started through the server (see _baseline_kb).

    So a case started the same way is measured against a program that also began as
    a copy of the server: a trivial app reads near 0. None if the probe failed.
    """
    with tempfile.TemporaryDirectory(
        prefix="hintrun-baseline-", ignore_cleanup_errors=True
    ) as scratch:
        source = Path(scratch) / program.source_file
        source.write_text(code, encoding="utf-8")
        probe = server.start(
            _expand(program.baseline_command, source), Path(scratch), give_up_at
        )
        if probe is None:
            return None
        try:
            if probe.stdout is None or not _ready_line(
                probe.stdout, give_up_at - time.monotonic()
            ):
                return None
            return _vm_hwm_kb(probe.pid)
        finally:
            _stop(probe)


# --- Entry point -----------------------------------------------------------------------


def main() -> int:
    # Plain fork instead of vfork for the student's program. A vfork child shares the
    # runner's memory, so its ru_maxrss starts at the runner's whole peak (about 21 MB
    # in the image, 12 MB over an idle interpreter). A forked child starts at the
    # runner's private memory only (about 5 MB over). See _own_memory_kb. Documented
    # in the subprocess docs; only here, so importing this module changes nothing.
    subprocess._USE_VFORK = False  # type: ignore[misc]
    try:
        request = parse_input(sys.stdin.read())
    except InvalidSandboxInputError as error:
        print(f"Invalid request: {error}", file=sys.stderr)
        return EXIT_INVALID_INPUT

    for line in result_lines(request):
        # Flushed per step: if the container dies later, these lines are not lost.
        print(line, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
