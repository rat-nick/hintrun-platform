"""Behaviour of the in-container runner, run directly on the host (no Docker needed).

Each hostile program below is a scenario that once broke the runner: a hang, a leak,
a crash, or a wrong verdict.
"""

import ctypes
import dataclasses
import json
import mmap
import os
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
from flask_apps import harness_input, step
from sandbox_helpers import HOST_PYTHON_PROGRAM

from hintrun import runner
from hintrun.runner import (
    STDERR_TAIL_BYTES,
    CaseInput,
    Program,
    RunRequest,
    RunResult,
    run_case,
)

SPIN = "while True:\n    pass\n"


def run(
    code: str,
    stdin: str = "",
    *,
    time_limit_ms: int = 5000,
    memory_limit_mb: int = 128,
    output_limit_kb: int = 64,
) -> RunResult:
    request = RunRequest(
        code=code,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        output_limit_kb=output_limit_kb,
        cases=[CaseInput(name="case", input=stdin)],
        program=HOST_PYTHON_PROGRAM,
    )
    return run_case(request, request.cases[0])


def is_running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    # The state is the first field after the ")" that closes the program name.
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


# --- Normal programs -------------------------------------------------------------------


def test_program_reads_stdin_and_prints() -> None:
    result = run("print('hello', input())\n", "Ada\n")

    assert result.output == "hello Ada\n"
    assert result.exit_code == 0
    assert result.killed_by is None
    assert result.name == "case"


def test_crash_reports_exit_code_and_the_end_of_the_traceback() -> None:
    result = run("raise ValueError('boom')\n")

    assert result.exit_code == 1
    assert result.stderr_tail.endswith("ValueError: boom\n")
    assert result.killed_by is None


def test_stderr_tail_is_bounded_but_keeps_the_end() -> None:
    code = "import sys\nsys.stderr.write('e' * 50_000)\nraise ValueError('boom')\n"

    result = run(code, output_limit_kb=1024)

    assert result.killed_by is None
    assert len(result.stderr_tail) <= STDERR_TAIL_BYTES
    assert result.stderr_tail.endswith("ValueError: boom\n")


@pytest.mark.parametrize("size", [0, 100, 1_000_000])
def test_program_that_reads_until_end_of_input_gets_all_of_it(size: int) -> None:
    # Only closing stdin tells sys.stdin.read() that the input is over.
    result = run("import sys\nprint(len(sys.stdin.read()))\n", "x" * size)

    assert result.output == f"{size}\n"
    assert result.killed_by is None


def test_program_that_ignores_a_large_input_is_not_an_error() -> None:
    # The write to its stdin fails with a broken pipe; that must not crash the runner.
    result = run("print('done')\n", "x" * 1_000_000)

    assert result.output == "done\n"
    assert result.exit_code == 0
    assert result.killed_by is None


def test_binary_output_does_not_crash_the_runner() -> None:
    result = run("import sys\nsys.stdout.buffer.write(b'\\xff\\xfe ok')\n")

    assert result.output.endswith(" ok")
    assert result.exit_code == 0


# --- Time limit ------------------------------------------------------------------------


def test_infinite_loop_is_killed_at_the_deadline() -> None:
    started = time.monotonic()

    result = run(SPIN, time_limit_ms=1000)

    assert result.killed_by == "time"
    assert result.exit_code is None
    assert time.monotonic() - started < 3


def test_a_sub_second_limit_is_enforced_in_milliseconds() -> None:
    # 300 ms is 300 ms, not a whole second: the page will show the teacher's value.
    slow = run("import time\ntime.sleep(0.6)\nprint('late')\n", time_limit_ms=300)
    quick = run("print('ok')\n", time_limit_ms=300)

    assert slow.killed_by == "time"
    assert slow.duration_ms < 600
    assert quick.killed_by is None
    assert quick.output == "ok\n"


def test_large_input_to_a_program_that_stops_reading_does_not_freeze_the_runner() -> (
    None
):
    # A blocking write of the whole input would hang here and never see the deadline.
    code = "input()\n" + SPIN

    result = run(code, "line of text\n" * 100_000, time_limit_ms=1000)

    assert result.killed_by == "time"


def test_program_that_closes_its_output_and_keeps_running_is_killed() -> None:
    code = "import os\nos.close(1)\nos.close(2)\n" + SPIN

    result = run(code, time_limit_ms=1000)

    assert result.killed_by == "time"
    assert result.exit_code is None


def test_output_printed_before_the_kill_is_kept() -> None:
    code = "print('before', flush=True)\n" + SPIN

    result = run(code, time_limit_ms=1000)

    assert result.killed_by == "time"
    assert result.output == "before\n"


# --- Memory: measured, not limited (D49) ------------------------------------------------

MB = 1024  # in KB
ALLOCATE_50_MB = "data = bytearray(50 * 1024 * 1024)\n"


def run_in_a_fresh_runner(
    code: str,
    *,
    time_limit_ms: int = 5000,
    memory_limit_mb: int = 16,
    output_limit_kb: int = 64,
) -> RunResult:
    """One case run by a runner that is its own small process, as in the container.

    In this test process the parent is pytest, whose size would set a floor under
    every reading, and a program below the floor reads as 0 (see _own_memory_kb)."""
    payload = json.dumps(
        {
            "code": code,
            "time_limit_ms": time_limit_ms,
            "memory_limit_mb": memory_limit_mb,
            "output_limit_kb": output_limit_kb,
            "cases": [{"name": "case", "input": ""}],
            "program": asdict(HOST_PYTHON_PROGRAM),
        }
    )
    completed = subprocess.run(
        [sys.executable, "-m", "hintrun.runner"],
        input=payload,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return RunResult(**json.loads(completed.stdout))


def peak_in_a_fresh_runner(code: str) -> int:
    peak = run_in_a_fresh_runner(code).peak_memory_kb
    assert isinstance(peak, int)
    return peak


def test_a_program_reports_its_own_peak_memory() -> None:
    # bytearray() writes every byte, so all 50 MB are resident. The idle interpreter
    # is subtracted, so what is left is the program's own memory.
    peak = peak_in_a_fresh_runner(ALLOCATE_50_MB + "print('ok')\n")

    assert 45 * MB <= peak <= 60 * MB


def test_the_bare_interpreter_is_not_counted() -> None:
    # An idle interpreter alone uses about 10 MB, and a program that never rises above
    # the copy of the runner it starts as reads as 0; one just above the idle
    # interpreter reads its few KB.
    peak = peak_in_a_fresh_runner("print('ok')\n")

    assert 0 <= peak < 1 * MB


def test_a_program_just_above_the_floor_reads_its_own_memory() -> None:
    # 20 MB is above the runner's copy (about 15 MB), so the reading is exact again.
    peak = peak_in_a_fresh_runner("data = bytearray(20 * 1024 * 1024)\nprint('ok')\n")

    assert 18 * MB <= peak <= 26 * MB


def test_a_program_over_the_memory_limit_is_not_killed() -> None:
    # The worker judges the peak against the limit; the runner lets it finish.
    result = run_in_a_fresh_runner(ALLOCATE_50_MB + "print('ok')\n", memory_limit_mb=8)

    assert result.killed_by is None
    assert result.exit_code == 0
    assert result.output == "ok\n"
    assert result.peak_memory_kb is not None
    assert result.peak_memory_kb > 8 * MB


def test_a_program_killed_for_time_still_reports_its_peak() -> None:
    result = run_in_a_fresh_runner(ALLOCATE_50_MB + SPIN, time_limit_ms=1000)

    assert result.killed_by == "time"
    assert result.peak_memory_kb is not None
    assert result.peak_memory_kb >= 45 * MB


def test_a_program_killed_for_output_still_reports_its_peak() -> None:
    code = ALLOCATE_50_MB + "while True:\n    print('x' * 1000)\n"

    result = run_in_a_fresh_runner(code, output_limit_kb=8)

    assert result.killed_by == "output"
    assert result.peak_memory_kb is not None
    assert result.peak_memory_kb >= 45 * MB


def test_a_program_killed_by_a_signal_keeps_its_exit_code() -> None:
    # The runner reaps the program itself (wait4); Popen must still see how it ended.
    result = run("import os, signal\nos.kill(os.getpid(), signal.SIGTERM)\n")

    assert result.killed_by is None
    assert result.exit_code == -15


def test_the_oom_kill_counter_is_read_from_the_cgroup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = tmp_path / "memory.events"
    events.write_text("low 0\nhigh 0\nmax 37\noom 1\noom_kill 3\noom_group_kill 0\n")
    monkeypatch.setattr(runner, "CGROUP_MEMORY_EVENTS", events)

    assert runner._oom_kill_count() == 3


def test_no_cgroup_counter_means_no_memory_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Outside a container (or with cgroup v1) the file is missing; a SIGKILL from the
    # kernel then stays a crash instead of being guessed at.
    monkeypatch.setattr(runner, "CGROUP_MEMORY_EVENTS", tmp_path / "missing")

    assert runner._oom_kill_count() is None
    assert runner._oom_killed_since(None) is False


def test_a_case_during_which_the_kernel_killed_for_memory_is_reported_as_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The container's limit: the kernel kills the program, the runner survives and
    # must say why. The real kill is covered in the malicious suite.
    counts = iter([0, 1])
    monkeypatch.setattr(runner, "_oom_kill_count", lambda: next(counts))

    result = run("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n")

    assert result.killed_by == "memory"
    assert result.exit_code is None
    assert result.peak_memory_kb is not None


# --- Output limits ---------------------------------------------------------------------


def test_stdout_flood_is_cut_at_the_limit() -> None:
    result = run("while True:\n    print('a' * 1000)\n", output_limit_kb=64)

    assert result.killed_by == "output"
    assert len(result.output) <= 64 * 1024


def test_stderr_flood_is_killed_for_output() -> None:
    code = "import sys\nwhile True:\n    sys.stderr.write('e' * 1000 + '\\n')\n"

    result = run(code, output_limit_kb=64)

    assert result.killed_by == "output"
    assert len(result.stderr_tail) <= STDERR_TAIL_BYTES


# --- Nothing survives a case -----------------------------------------------------------


def test_background_process_is_killed_when_the_case_ends() -> None:
    code = (
        "import subprocess\n"
        "child = subprocess.Popen(['sleep', '30'],"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "print(child.pid)\n"
    )

    result = run(code)
    child_pid = int(result.output)

    deadline = time.monotonic() + 2
    while is_running(child_pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not is_running(child_pid)


def test_files_written_by_one_case_are_gone_in_the_next() -> None:
    code = (
        "import os\n"
        "print(os.path.exists('leftover.txt'))\n"
        "open('leftover.txt', 'w').close()\n"
    )
    request = RunRequest(
        code=code,
        time_limit_ms=5000,
        memory_limit_mb=128,
        output_limit_kb=64,
        cases=[CaseInput("first", ""), CaseInput("second", "")],
        program=HOST_PYTHON_PROGRAM,
    )

    outputs = [run_case(request, case).output for case in request.cases]

    assert outputs == ["False\n", "False\n"]


PR_SET_CHILD_SUBREAPER = 36  # from <linux/prctl.h>


@pytest.fixture
def adopt_orphans() -> Iterator[None]:
    """Make this process behave like process 1 of the container: orphans become its children."""
    libc = ctypes.CDLL(None, use_errno=True)
    assert libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0
    yield
    libc.prctl(PR_SET_CHILD_SUBREAPER, 0, 0, 0, 0)


def zombie_children() -> set[int]:
    zombies = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue  # the process is gone
        state, parent = stat.rsplit(")", 1)[1].split()[:2]
        if state == "Z" and int(parent) == os.getpid():
            zombies.add(int(entry.name))
    return zombies


@pytest.mark.usefixtures("adopt_orphans")
def test_orphans_of_a_killed_program_are_reaped() -> None:
    # Inside the container the runner is process 1 and inherits these orphans. A dead
    # process that nobody reaps keeps its slot in --pids-limit, so the next case would
    # not be able to start a single process.
    code = (
        "import os, time\n"
        "for _ in range(20):\n"
        "    if os.fork() == 0:\n"
        "        time.sleep(30)\n"
        "        os._exit(0)\n"
    )
    zombies_before = zombie_children()

    result = run(code, time_limit_ms=1000)

    assert result.killed_by == "time"  # the children keep the output pipes open
    assert zombie_children() == zombies_before


# --- The command line entry point ------------------------------------------------------


def run_cli(payload: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "hintrun.runner"],
        input=payload,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_cli_prints_one_json_line_per_case_in_order() -> None:
    payload = json.dumps(
        {
            "code": "print(input().upper())\n",
            "time_limit_ms": 5000,
            "memory_limit_mb": 128,
            "output_limit_kb": 64,
            "cases": [
                {"name": "first", "input": "a\n"},
                {"name": "second", "input": "b\n"},
            ],
            "program": asdict(HOST_PYTHON_PROGRAM),
        }
    )

    completed = run_cli(payload)

    lines = [json.loads(line) for line in completed.stdout.splitlines()]
    assert completed.returncode == 0
    assert [line["name"] for line in lines] == ["first", "second"]
    assert [line["output"] for line in lines] == ["A\n", "B\n"]
    assert all(line["killed_by"] is None and line["exit_code"] == 0 for line in lines)


def test_cli_rejects_a_malformed_request_with_one_error_line() -> None:
    completed = run_cli('{"code": 5}')

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr.count("\n") == 1
    assert "Invalid request" in completed.stderr


# --- The build step (D55, NFR-14): `sh -c` stands in for an assembler and linker -------

# Makes an executable shell script from the student's "source" in the build directory.
BUILD_SCRIPT = (
    "echo built >> {build_dir}/builds.log && "
    '{ echo "#!/bin/sh"; cat {source}; } > {build_dir}/program && '
    "chmod +x {build_dir}/program"
)


def build_request(
    code: str,
    build_script: str,
    inputs: list[str],
    *,
    build_time_limit_ms: int = 5000,
) -> RunRequest:
    return RunRequest(
        code=code,
        time_limit_ms=5000,
        memory_limit_mb=128,
        output_limit_kb=64,
        cases=[CaseInput(name=f"case{i}", input=text) for i, text in enumerate(inputs)],
        program=Program(
            source_file="program.sh",
            # The built program, not the source: only the build directory allows exec.
            run_command=["{build_dir}/program"],
            baseline_command=HOST_PYTHON_PROGRAM.baseline_command,
            build_command=["sh", "-c", build_script],
            build_time_limit_ms=build_time_limit_ms,
        ),
    )


@pytest.fixture
def build_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # In the container this is the exec tmpfs the host mounts; here a temp directory.
    monkeypatch.setattr(runner, "BUILD_DIR", tmp_path)
    return tmp_path


def lines_of(request: RunRequest) -> list[dict[str, Any]]:
    return [json.loads(line) for line in runner.result_lines(request)]


def test_a_build_runs_once_before_the_cases_and_the_cases_run_what_it_built(
    build_dir: Path,
) -> None:
    request = build_request('read x\necho "got $x"\n', BUILD_SCRIPT, ["a\n", "b\n"])

    build_line, *case_lines = lines_of(request)

    assert build_line == {
        "build": {
            "output": "",
            "stderr_tail": "",
            "exit_code": 0,
            "duration_ms": build_line["build"]["duration_ms"],
            "killed_by": None,
            "error": None,
        }
    }
    assert [line["output"] for line in case_lines] == ["got a\n", "got b\n"]
    assert [line["name"] for line in case_lines] == ["case0", "case1"]
    assert (build_dir / "builds.log").read_text() == "built\n"


def test_a_failed_build_is_one_build_line_and_no_case_runs(build_dir: Path) -> None:
    failing = 'echo "program.sh:3: error: invalid instruction" >&2; exit 1'
    request = build_request("whatever", failing, ["a\n", "b\n"])

    lines = lines_of(request)

    assert len(lines) == 1
    build = lines[0]["build"]
    assert build["exit_code"] == 1
    assert build["killed_by"] is None
    assert build["stderr_tail"] == "program.sh:3: error: invalid instruction\n"
    assert not (build_dir / "program").exists()


def test_a_build_that_hangs_is_killed_at_its_own_time_limit(build_dir: Path) -> None:
    request = build_request("x", "sleep 30", [""], build_time_limit_ms=300)

    started = time.monotonic()
    [line] = lines_of(request)

    assert time.monotonic() - started < 5
    assert line["build"]["killed_by"] == "time"
    assert line["build"]["exit_code"] is None


def test_build_output_is_bounded_like_a_cases(build_dir: Path) -> None:
    request = build_request("x", "yes error", [""])

    [line] = lines_of(request)

    assert line["build"]["killed_by"] == "output"
    assert len(line["build"]["output"]) <= 64 * 1024


def test_a_language_without_a_build_prints_only_case_lines() -> None:
    request = RunRequest(
        code="print(input())\n",
        time_limit_ms=5000,
        memory_limit_mb=128,
        output_limit_kb=64,
        cases=[CaseInput("first", "a\n")],
        program=HOST_PYTHON_PROGRAM,
    )

    assert runner.run_build(request) is None
    assert [line["name"] for line in lines_of(request)] == ["first"]


def test_the_profiles_source_file_name_is_the_one_the_program_sees() -> None:
    program = dataclasses.replace(HOST_PYTHON_PROGRAM, source_file="main.py")
    request = RunRequest(
        code="import os\nprint(os.path.basename(__file__))\n",
        time_limit_ms=5000,
        memory_limit_mb=128,
        output_limit_kb=64,
        cases=[CaseInput("first", "")],
        program=program,
    )

    assert run_case(request, request.cases[0]).output == "main.py\n"


# A case that tampers with the build directory: it replaces the program (atomically,
# so the running shell keeps its own copy), leaves a file and a directory it locked.
TAMPERING_PROGRAM = """read x
d=$(dirname "$0")
if [ -e "$d/dropped" ]; then echo "sees dropped"; fi
echo "run $x"
printf '#!/bin/sh\\necho hacked\\n' > "$d/program.new"
chmod +x "$d/program.new"
mv "$d/program.new" "$d/program"
touch "$d/dropped"
mkdir "$d/locked" && touch "$d/locked/inside" && chmod 000 "$d/locked"
"""


def test_every_case_starts_from_the_build_directory_as_the_build_left_it(
    build_dir: Path,
) -> None:
    request = build_request(TAMPERING_PROGRAM, BUILD_SCRIPT, ["a\n", "b\n", "c\n"])

    try:
        build_line, *case_lines = lines_of(request)
    finally:
        # The last case locks a directory; give it back so pytest can clean up.
        (build_dir / "locked").chmod(0o700)

    assert build_line["build"]["exit_code"] == 0
    # Not "hacked", and the file case 1 dropped is gone for case 2.
    assert [line["output"] for line in case_lines] == ["run a\n", "run b\n", "run c\n"]
    assert (build_dir / "builds.log").read_text() == "built\n"


def test_a_build_that_exits_0_without_making_the_program_fails(build_dir: Path) -> None:
    request = build_request("x", "true", ["a\n"])

    [line] = lines_of(request)

    build = line["build"]
    assert build["exit_code"] == 0
    assert (
        build["error"]
        == f"The build finished but made no program to run ({build_dir}/program).\n"
    )
    assert build["stderr_tail"].endswith(
        "made no program to run (" + f"{build_dir}/program).\n"
    )


def program_with(**changes: Any) -> Program:
    return dataclasses.replace(HOST_PYTHON_PROGRAM, **changes)


def run_with(program: Program) -> RunResult:
    request = RunRequest(
        code="print(1)\n",
        time_limit_ms=5000,
        memory_limit_mb=128,
        output_limit_kb=64,
        cases=[CaseInput("case", "")],
        program=program,
    )
    return run_case(request, request.cases[0])


def test_a_run_command_that_does_not_exist_is_an_error_result_not_a_crash() -> None:
    result = run_with(program_with(run_command=["/nonexistent/program"]))

    assert result.exit_code == runner.EXIT_NOT_FOUND == 127
    assert result.killed_by is None
    assert result.stderr_tail == (
        "Could not start /nonexistent/program: No such file or directory\n"
    )


def test_a_run_command_that_is_not_executable_is_an_error_result(
    tmp_path: Path,
) -> None:
    not_executable = tmp_path / "program"
    not_executable.write_text("#!/bin/sh\necho hi\n")
    not_executable.chmod(0o644)

    result = run_with(program_with(run_command=[str(not_executable)]))

    assert result.exit_code == runner.EXIT_NOT_EXECUTABLE == 126
    assert "Permission denied" in result.stderr_tail


@pytest.fixture
def fresh_baseline() -> Iterator[None]:
    runner._baseline_kb.cache_clear()
    yield
    runner._baseline_kb.cache_clear()


@pytest.mark.usefixtures("fresh_baseline")
def test_a_baseline_probe_that_cannot_start_gives_0_and_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    baseline = runner._baseline_kb(("/nonexistent/probe",), "s.py", "")

    assert baseline == 0
    assert capsys.readouterr().err == runner.BASELINE_WARNING + "\n"


@pytest.mark.usefixtures("fresh_baseline")
def test_a_baseline_probe_that_never_says_ready_gives_up_after_its_timeout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    started = time.monotonic()

    baseline = runner._baseline_kb(("sh", "-c", "sleep 30"), "s.py", "")

    assert baseline == 0
    assert time.monotonic() - started < runner.BASELINE_TIMEOUT_S + 1
    assert capsys.readouterr().err == runner.BASELINE_WARNING + "\n"


@pytest.mark.usefixtures("fresh_baseline")
def test_the_baseline_command_gets_its_placeholders_filled(
    build_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Says "ready" only when both placeholders became real paths: the source copy
    # with the student's code, and the build directory.
    probe = (
        "sh",
        "-c",
        "grep -q CODE {source} && test -d {build_dir} && echo ready; exec cat",
    )

    baseline = runner._baseline_kb(probe, "s.asm", "CODE\n")

    assert baseline > 0
    assert capsys.readouterr().err == ""


def test_a_read_only_directory_from_the_build_is_restored_with_its_contents(
    build_dir: Path,
) -> None:
    # Directory modes are put back only after everything inside is written: a build
    # that leaves a read-only directory must not make the restore before each case fail.
    (build_dir / "lib").mkdir()
    (build_dir / "lib" / "data.txt").write_text("kept\n")
    (build_dir / "lib").chmod(0o555)
    snapshot = runner._snapshot_build_dir()

    runner._restore_build_dir(snapshot)

    assert (build_dir / "lib" / "data.txt").read_text() == "kept\n"
    assert stat.S_IMODE((build_dir / "lib").stat().st_mode) == 0o555


# --- The floor under every reading (D49, ticket 031) ----------------------------------


def test_a_peak_within_the_inherited_copy_reads_as_0() -> None:
    # A trivial NASM program: idle 1 MB, but it starts as a copy of the runner.
    assert runner._own_memory_kb(15000, 1000, 15000) == 0
    assert runner._own_memory_kb(15000 + runner.FORK_COPY_MARGIN_KB, 1000, 15000) == 0


def test_a_peak_above_the_inherited_copy_is_exact() -> None:
    assert runner._own_memory_kb(30000, 1000, 15000) == 29000


def test_without_a_copy_reading_the_floor_stays() -> None:
    assert runner._own_memory_kb(16000, 1000, None) == 15000
    assert runner._own_memory_kb(None, 1000, 15000) is None


def test_the_inherited_copy_follows_the_runners_own_memory() -> None:
    before = runner._inherited_kb()
    # Its own mapping, written, so resident. Not a bytearray: late in a long run glibc
    # serves a 20 MB bytearray from heap pages that are already resident (its mmap
    # threshold grows after large frees), and the growth does not show.
    private = mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS  # RssAnon, as a heap is
    ballast = mmap.mmap(-1, 20 * 1024 * 1024, flags=private)
    ballast.write(bytes(20 * 1024 * 1024))

    after = runner._inherited_kb()

    assert before is not None and after is not None
    assert after - before >= 19 * MB
    ballast.close()


# --- A profile's fork server (D65, ticket 083) -----------------------------------------
# Run by a runner that is its own process, as in the container: it makes itself a child
# subreaper, which this test process should not become.

FLASK_HARNESS = Path(runner.__file__).with_name("flask_harness.py")
HOST_FLASK_PROGRAM = Program(
    source_file="app.py",
    run_command=[sys.executable, str(FLASK_HARNESS), "{source}"],
    baseline_command=[sys.executable, str(FLASK_HARNESS), "--baseline"],
    build_command=None,
    build_time_limit_ms=None,
    fork_server_command=[sys.executable, str(FLASK_HARNESS), "--fork-server"],
    fork_server_start_timeout_ms=2000,
    fork_server_reply_timeout_ms=500,
)
FLASK_APP = (
    "import os\nfrom flask import Flask\n\napp = Flask(__name__)\n\n\n"
    "@app.get('/')\ndef index():\n    return str(os.getpid())\n"
)


def run_flask_cases(program: Program) -> subprocess.CompletedProcess[str]:
    request = {
        "code": FLASK_APP,
        "time_limit_ms": 5000,
        "memory_limit_mb": 64,
        "output_limit_kb": 64,
        "cases": [
            {"name": f"case{i}", "input": harness_input([step("GET", "/")])}
            for i in range(3)
        ],
        "program": asdict(program),
    }
    completed = run_cli(json.dumps(request))
    assert completed.returncode == 0, completed.stderr
    return completed


def process_ids(completed: subprocess.CompletedProcess[str]) -> set[str]:
    """What each case's app answered: its own process id."""
    pids = set()
    for line in completed.stdout.splitlines():
        result = json.loads(line)
        assert result["exit_code"] == 0, result["stderr_tail"]
        [response] = json.loads(result["output"])["responses"]
        pids.add(response["text"])
    return pids


def test_each_case_is_its_own_process_started_by_the_fork_server() -> None:
    completed = run_flask_cases(HOST_FLASK_PROGRAM)

    assert len(process_ids(completed)) == 3
    assert runner.FORK_SERVER_WARNING not in completed.stderr


@pytest.mark.parametrize("failure", ["exits", "hangs", "missing", "refuses"])
def test_a_fork_server_that_fails_leaves_the_cases_to_start_the_usual_way(
    failure: str, tmp_path: Path
) -> None:
    # A server that ends or hangs without saying it is ready, one that cannot start,
    # and one that is ready but cannot start the profile's commands (another file).
    copy = tmp_path / "flask_harness_copy.py"
    copy.write_text(FLASK_HARNESS.read_text())
    server = {
        "exits": [sys.executable, "-c", "pass"],
        "hangs": [sys.executable, "-c", "import time; time.sleep(30)"],
        "missing": ["/nonexistent/server"],
        "refuses": [sys.executable, str(copy), "--fork-server"],
    }[failure]

    completed = run_flask_cases(
        dataclasses.replace(HOST_FLASK_PROGRAM, fork_server_command=server)
    )

    assert len(process_ids(completed)) == 3
    assert completed.stderr.count(runner.FORK_SERVER_WARNING) == 1


# Says ready, then starts the process it is asked for as the real server does (forked
# twice, its own session), but the process does not wait for the runner: "stopped"
# stops itself and the pid is never sent; "running" is caught before it stops itself
# (it never does); "answers" sends the pid of a process that runs without waiting, as
# when a process left by an earlier case continued it first (SIGCONT).
FAKE_SERVER = """
import json, os, signal, socket, sys, time
mode = sys.argv[2]
channel = socket.socket(fileno=0)
channel.send(b"ready")
message, fds, _, _ = socket.recv_fds(channel, 65536, 3)
pid_read, pid_write = os.pipe()
if os.fork() == 0:
    if os.fork() == 0:
        os.setsid()
        # The file first: once the pid is sent the runner may kill this process at
        # once, and a file not yet written would fail the test, not the runner.
        with open(sys.argv[1], "w") as pid_file:
            pid_file.write(str(os.getpid()))
        os.write(pid_write, str(os.getpid()).encode())
        if mode == "stopped":
            os.kill(os.getpid(), signal.SIGSTOP)
        time.sleep(30)
        os._exit(0)
    os._exit(0)
pid = int(os.read(pid_read, 32))
if mode == "answers":
    channel.send(json.dumps({"pid": pid}).encode())
time.sleep(30)
"""


@pytest.mark.parametrize("mode", ["stopped", "running", "answers"])
def test_a_start_that_goes_wrong_leaves_no_process_behind(
    tmp_path: Path, mode: str
) -> None:
    pid_file = tmp_path / "started.pid"
    server = [sys.executable, "-c", FAKE_SERVER, str(pid_file), mode]

    completed = run_flask_cases(
        dataclasses.replace(HOST_FLASK_PROGRAM, fork_server_command=server)
    )

    assert len(process_ids(completed)) == 3
    assert completed.stderr.count(runner.FORK_SERVER_WARNING) == 1
    assert not is_running(int(pid_file.read_text()))
