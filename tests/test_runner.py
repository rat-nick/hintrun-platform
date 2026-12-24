"""Hostile programs against the real sandbox: run_submission, the real image, the real flags.

Needs Docker and the image, which has the runner baked in: rebuild it with
`make sandbox-image` after changing runner.py. Run with `pytest -m malicious`.
"""

import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from sandbox_helpers import PYTHON_IMAGE, PYTHON_PROGRAM

from hintrun.config import SandboxConfig, load_settings
from hintrun.runner import STDERR_TAIL_BYTES, CaseInput, RunRequest, RunResult
from hintrun.sandbox import OWNER_LABEL_KEY, run_submission

MALICIOUS_DIR = Path(__file__).parent / "malicious"
REPO_CONFIG = Path(__file__).parent.parent / "config.toml"
TIME_LIMIT_S = 2
PIDS_LIMIT = 64

pytestmark = pytest.mark.malicious


@pytest.fixture
def settings(sandbox_owner_label: str) -> SandboxConfig:
    # A short deadline keeps the suite fast; the behaviour does not depend on it.
    # Owned by this run, so a parallel run's containers do not count as left behind.
    return load_settings(REPO_CONFIG).sandbox.model_copy(
        update={"timeout_s": 3, "owner_label": sandbox_owner_label}
    )


@pytest.fixture(autouse=True)
def no_container_left_behind(settings: SandboxConfig) -> Iterator[None]:
    yield
    # Filter by owner, not by name or image: "hintrun-" also matches the Postgres
    # container, and the image also runs a parallel run's containers.
    owner = f"label={OWNER_LABEL_KEY}={settings.owner_label}"
    listed = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", owner],
        capture_output=True,
        text=True,
        check=True,
    )
    assert listed.stdout.strip() == "", "run_submission left a container behind"


def malicious(name: str) -> str:
    return (MALICIOUS_DIR / name).read_text()


def run_cases(
    settings: SandboxConfig,
    code: str,
    inputs: list[str],
    *,
    memory_limit_mb: int = 64,
    time_limit_ms: int = TIME_LIMIT_S * 1000,
) -> list[RunResult]:
    request = RunRequest(
        code=code,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        output_limit_kb=settings.output_limit_kb,
        cases=[CaseInput(name=f"case{i}", input=text) for i, text in enumerate(inputs)],
        program=PYTHON_PROGRAM,
    )
    return run_submission(settings, PYTHON_IMAGE, request)


def run_one(settings: SandboxConfig, code: str, stdin: str = "") -> RunResult:
    [result] = run_cases(settings, code, [stdin])
    return result


def run_one_with_limit(
    settings: SandboxConfig, code: str, *, memory_limit_mb: int
) -> RunResult:
    [result] = run_cases(settings, code, [""], memory_limit_mb=memory_limit_mb)
    return result


# Filling the container's 256 MB takes about 0.2 s alone but much longer on a busy
# machine (CI, parallel test runs). The memory tests are about memory, so they get
# time to reach the limit instead of turning into timeouts.
MEMORY_TIME_LIMIT_S = 5


@pytest.fixture
def roomy(settings: SandboxConfig) -> SandboxConfig:
    return settings.model_copy(update={"timeout_s": 2 * MEMORY_TIME_LIMIT_S})


def test_program_reads_stdin_and_prints(settings: SandboxConfig) -> None:
    # Positive control: if this fails, every "contained" result below means nothing.
    code = "name = input()\nprint('hello', name)\n"

    result = run_one(settings, code, "Ada\n")

    assert result.output == "hello Ada\n"
    assert result.exit_code == 0
    assert result.killed_by is None


def test_every_case_of_a_submission_gets_a_result(settings: SandboxConfig) -> None:
    results = run_cases(settings, "print(input().upper())\n", ["a\n", "b\n", "c\n"])

    assert [result.output for result in results] == ["A\n", "B\n", "C\n"]


def test_crash_reports_the_end_of_the_traceback(settings: SandboxConfig) -> None:
    result = run_one(settings, "raise ValueError('boom')\n")

    assert result.exit_code == 1
    assert result.stderr_tail.endswith("ValueError: boom\n")
    assert result.killed_by is None


def test_program_that_ignores_a_large_stdin_does_not_hang(
    settings: SandboxConfig,
) -> None:
    # Far more than a pipe buffer: a blocking write would hang here forever.
    result = run_one(settings, "print('done')\n", "x" * 1_000_000)

    assert result.output == "done\n"
    assert result.killed_by is None


def test_infinite_loop_is_stopped_at_the_deadline(settings: SandboxConfig) -> None:
    started = time.monotonic()

    result = run_one(settings, malicious("infinite_loop.py"))

    assert result.killed_by == "time"
    assert result.exit_code is None
    # The case limit plus docker's start-up, nowhere near a hang.
    assert time.monotonic() - started < TIME_LIMIT_S + 5


def test_large_stdout_is_cut_at_the_limit(settings: SandboxConfig) -> None:
    result = run_one(settings, malicious("large_output.py"))

    assert result.killed_by == "output"
    assert len(result.output.encode()) == settings.output_limit_kb * 1024


def test_large_stderr_is_cut_at_the_limit(settings: SandboxConfig) -> None:
    result = run_one(settings, malicious("large_stderr.py"))

    assert result.killed_by == "output"
    # Only the end of stderr is kept: that is where a traceback has its error.
    assert len(result.stderr_tail.encode()) <= STDERR_TAIL_BYTES


def test_memory_bomb_is_reported_as_memory(roomy: SandboxConfig) -> None:
    # Nothing kills at the assignment's limit any more (D49): this is the container's
    # flat limit (sandbox.memory_mb). The kernel kills the program, not the runner.
    [result] = run_cases(
        roomy,
        malicious("memory_bomb.py"),
        [""],
        time_limit_ms=MEMORY_TIME_LIMIT_S * 1000,
    )

    assert result.killed_by == "memory"
    assert result.exit_code is None


def test_a_memory_hog_does_not_take_the_next_case_with_it(
    roomy: SandboxConfig,
) -> None:
    code = (
        "if input() == 'hog':\n"
        "    blocks = []\n"
        "    while True:\n"
        "        blocks.append(bytearray(1024 * 1024))\n"
        "print('fine')\n"
    )

    hog, normal = run_cases(
        roomy,
        code,
        ["hog\n", "ok\n"],
        memory_limit_mb=32,
        time_limit_ms=MEMORY_TIME_LIMIT_S * 1000,
    )

    assert hog.killed_by == "memory"
    assert normal.output == "fine\n"
    assert normal.killed_by is None


def test_a_program_over_the_assignment_limit_runs_to_the_end_and_reports_its_peak(
    settings: SandboxConfig,
) -> None:
    # 64 MB against a 16 MB limit: under the container's limit, so it finishes, and
    # the worker turns the peak into correct_mle.
    code = "data = bytearray(64 * 1024 * 1024)\nprint('ok')\n"

    result = run_one_with_limit(settings, code, memory_limit_mb=16)

    assert result.killed_by is None
    assert result.output == "ok\n"
    assert result.peak_memory_kb is not None
    assert 60 * 1024 <= result.peak_memory_kb <= 72 * 1024


def test_a_program_at_the_highest_allowed_limit_fits_in_the_container(
    roomy: SandboxConfig,
) -> None:
    # A teacher may allow sandbox.memory_mb. The runner and the interpreter share the
    # container, so without runner_overhead_mb this program would be killed.
    allowed_mb = roomy.memory_mb
    code = f"data = bytearray({allowed_mb - 26} * 1024 * 1024)\nprint('ok')\n"

    [result] = run_cases(
        roomy,
        code,
        [""],
        memory_limit_mb=allowed_mb,
        time_limit_ms=MEMORY_TIME_LIMIT_S * 1000,
    )

    assert result.killed_by is None
    assert result.output == "ok\n"


def test_a_small_program_reports_a_small_peak(settings: SandboxConfig) -> None:
    # The idle interpreter is not counted; what is left is the runner's floor.
    result = run_one(settings, "print('ok')\n")

    assert result.peak_memory_kb is not None
    assert result.peak_memory_kb < 8 * 1024


def test_fork_bomb_is_contained(settings: SandboxConfig) -> None:
    result = run_one(settings, malicious("process_bomb.py"))

    # The program is stopped, one way or the other, and the process limit was what it hit.
    assert result.killed_by is not None or result.exit_code != 0
    assert "Resource temporarily unavailable" in result.stderr_tail


def test_a_fork_bomb_in_one_case_does_not_break_the_next_cases(
    settings: SandboxConfig,
) -> None:
    # Killed processes keep a slot in the process limit until they are reaped. The
    # runner is process 1 of the container, so it has to do that itself.
    code = (
        "import os, time\n"
        "forks = 0\n"
        "try:\n"
        "    while True:\n"
        "        if os.fork() == 0:\n"
        "            time.sleep(30)\n"
        "            os._exit(0)\n"
        "        forks += 1\n"
        "except OSError:\n"
        "    print(forks)\n"
    )
    roomy = settings.model_copy(update={"timeout_s": 20})

    results = run_cases(roomy, code, ["", "", ""])

    forks = [int(result.output) for result in results]
    # Each case should get close to the whole process limit.
    assert all(count > PIDS_LIMIT // 2 for count in forks), forks


def test_network_is_blocked(settings: SandboxConfig) -> None:
    result = run_one(settings, malicious("network_attempt.py"))

    assert result.output.startswith("BLOCKED")


def test_filesystem_is_read_only_outside_tmp(settings: SandboxConfig) -> None:
    result = run_one(settings, malicious("write_outside_tmp.py"))

    assert result.output.strip() == "BLOCKED"


def test_the_runner_itself_cannot_be_modified(settings: SandboxConfig) -> None:
    code = (
        "try:\n"
        "    open('/sandbox/runner.py', 'a')\n"
        "    print('MODIFIABLE')\n"
        "except OSError:\n"
        "    print('BLOCKED')\n"
    )

    result = run_one(settings, code)

    assert result.output.strip() == "BLOCKED"


def test_host_secrets_are_not_visible(
    settings: SandboxConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HINTRUN_TEST_SECRET", "super-secret")

    result = run_one(settings, malicious("read_secrets.py"))

    assert result.output.strip() == "BLOCKED"


def test_runs_as_non_root_without_capabilities(settings: SandboxConfig) -> None:
    result = run_one(settings, malicious("privileges.py"))

    assert result.output.strip() == "BLOCKED"


def test_a_case_after_a_lot_of_output_reads_like_the_case_alone(
    settings: SandboxConfig,
) -> None:
    # The runner holds a case's output while it reports it, and its own memory, which
    # every program starts as a copy of, can stay bigger afterwards. The copy is taken
    # per case, so a trivial case reads the same before and after (ticket 031).
    code = "if input() == 'big':\n    print('x' * 400_000)\nprint('ok')\n"

    alone, _, after = run_cases(settings, code, ["small\n", "big\n", "small\n"])

    assert alone.peak_memory_kb is not None and after.peak_memory_kb is not None
    assert alone.peak_memory_kb < 1024
    assert abs(after.peak_memory_kb - alone.peak_memory_kb) < 512
