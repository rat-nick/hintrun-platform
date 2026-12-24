"""NASM programs in the real nasm image (FR-55, NFR-14, T-3).

SASM-style programs build and run unchanged, a build error and a crash read the way a
student needs them, memory reads near the program's real use, and the native evil
suite is contained. Needs Docker and `make sandbox-image`. Run with `pytest -m malicious`.
"""

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from hintrun.config import SandboxConfig, load_settings
from hintrun.runner import CaseInput, RunRequest, RunResult
from hintrun.sandbox import OWNER_LABEL_KEY, run_submission
from hintrun.testcases import parse_stdin_test_file
from hintrun.tracebacks import clean_error_message
from hintrun.worker import judge

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"
EVIL_DIR = Path(__file__).parent / "malicious" / "nasm"
NASM_PROFILE = load_settings(REPO_CONFIG).languages["nasm"]
TIME_LIMIT_MS = 2000
PIDS_LIMIT = 64
MB = 1024  # in KB

pytestmark = pytest.mark.malicious

HELLO = """%include "io.inc"

section .data
    msg db 'Hello, world!', 0

section .text
global CMAIN
CMAIN:
    mov ebp, esp; for correct debugging
    PRINT_STRING msg
    NEWLINE
    xor eax, eax
    ret
"""

SUM = """%include "io.inc"

section .text
global CMAIN
CMAIN:
    mov ebp, esp; for correct debugging
    GET_DEC 4, eax
    GET_DEC 4, ecx
    add eax, ecx
    PRINT_DEC 4, eax
    NEWLINE
    xor eax, eax
    ret
"""


@pytest.fixture
def settings(sandbox_owner_label: str) -> SandboxConfig:
    return load_settings(REPO_CONFIG).sandbox.model_copy(
        update={"timeout_s": 5, "owner_label": sandbox_owner_label}
    )


@pytest.fixture(autouse=True)
def no_container_left_behind(settings: SandboxConfig) -> Iterator[None]:
    yield
    owner = f"label={OWNER_LABEL_KEY}={settings.owner_label}"
    listed = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", owner],
        capture_output=True,
        text=True,
        check=True,
    )
    assert listed.stdout.strip() == "", "run_submission left a container behind"


def run_cases(
    settings: SandboxConfig,
    code: str,
    inputs: list[str],
    *,
    time_limit_ms: int = TIME_LIMIT_MS,
) -> list[RunResult]:
    request = RunRequest(
        code=code,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=64,
        output_limit_kb=settings.output_limit_kb,
        cases=[CaseInput(name=f"case{i}", input=text) for i, text in enumerate(inputs)],
        program=NASM_PROFILE.program(),
    )
    return run_submission(settings, NASM_PROFILE.image, request)


def run_one(settings: SandboxConfig, code: str, stdin: str = "") -> RunResult:
    [result] = run_cases(settings, code, [stdin])
    return result


def evil(name: str) -> str:
    return (EVIL_DIR / name).read_text()


# --- SASM programs run unchanged --------------------------------------------------------


def test_sasms_hello_world_runs(settings: SandboxConfig) -> None:
    result = run_one(settings, HELLO)

    assert result.build_failed is False
    assert result.exit_code == 0
    assert result.output == "Hello, world!\n"


def test_get_dec_and_print_dec_read_and_write_numbers(settings: SandboxConfig) -> None:
    results = run_cases(settings, SUM, ["3 4\n", "-10 2\n", "2147483647 0\n"])

    assert [r.output for r in results] == ["7\n", "-8\n", "2147483647\n"]
    assert all(r.exit_code == 0 for r in results)


def test_a_program_that_does_not_assemble_is_a_compile_error_on_its_line(
    settings: SandboxConfig,
) -> None:
    code = HELLO.replace("    NEWLINE\n", "    NEWLINE\n    movv eax, 1\n")

    results = run_cases(settings, code, ["", ""])
    judged = [judge(r.name, r, "", memory_limit_mb=64) for r in results]

    assert [j.outcome for j in judged] == ["compile_error", "compile_error"]
    message = clean_error_message(results[0].stderr_tail)
    assert message.startswith("red 12: error:")
    assert "/build" not in message


def test_a_program_that_does_not_link_names_the_missing_label(
    settings: SandboxConfig,
) -> None:
    code = HELLO.replace("global CMAIN\nCMAIN:", "start:")

    result = run_one(settings, code)

    assert result.build_failed is True
    assert "undefined reference to `main'" in clean_error_message(result.stderr_tail)


def test_a_segmentation_fault_is_a_readable_error(settings: SandboxConfig) -> None:
    code = HELLO.replace("    PRINT_STRING msg\n", "    mov dword [0], 1\n")

    result = run_one(settings, code)
    judged = judge(result.name, result, "", memory_limit_mb=64)

    # Fast: no core dump through the host's core_pattern (--ulimit core=0).
    assert result.exit_code == -11
    assert result.duration_ms < 500
    assert judged.outcome == "error"
    assert judged.stderr_tail is not None
    assert "SIGSEGV" in judged.stderr_tail


def test_a_trivial_program_reads_near_its_real_memory(settings: SandboxConfig) -> None:
    # The baseline is an idle io.inc program, and a program that never rises above
    # the copy of the runner it starts as reads as 0, not as that copy (about 15 MB).
    result = run_one(settings, SUM, "1 2\n")

    assert result.peak_memory_kb is not None
    assert result.peak_memory_kb < 1 * MB


def test_a_program_using_20_mb_reads_about_20_mb(settings: SandboxConfig) -> None:
    code = """%include "io.inc"
section .bss
    big resb 20*1024*1024
section .text
global CMAIN
CMAIN:
    xor ecx, ecx
touch:
    mov byte [big + ecx], 1
    add ecx, 4096
    cmp ecx, 20*1024*1024
    jl touch
    xor eax, eax
    ret
"""
    result = run_one(settings, code)

    assert result.peak_memory_kb is not None
    assert 19 * MB <= result.peak_memory_kb <= 24 * MB


# --- The native evil suite (T-3, NFR-14) -----------------------------------------------


def test_infinite_loop_is_stopped_at_its_time_limit(settings: SandboxConfig) -> None:
    looping, after = run_cases(settings, evil("infinite_loop.asm"), ["", ""])

    assert looping.killed_by == "time"
    assert TIME_LIMIT_MS <= looping.duration_ms < TIME_LIMIT_MS + 500
    assert after.killed_by == "time"


def test_memory_bomb_is_stopped_by_the_containers_memory(
    settings: SandboxConfig,
) -> None:
    # Room for the kernel to reclaim on a busy machine, as in the Python suite.
    roomy = settings.model_copy(update={"timeout_s": 10})

    [result] = run_cases(roomy, evil("memory_bomb.asm"), [""], time_limit_ms=5000)

    assert result.killed_by == "memory"


def test_fork_bomb_is_held_at_the_process_limit_in_every_case(
    settings: SandboxConfig,
) -> None:
    roomy = settings.model_copy(update={"timeout_s": 15})

    results = run_cases(roomy, evil("fork_bomb.asm"), ["", "", ""])

    forks = [int(result.output) for result in results]
    # Each case gets close to the whole limit: the previous case's children are gone.
    assert all(PIDS_LIMIT // 2 < count < PIDS_LIMIT for count in forks), forks


def test_network_is_blocked(settings: SandboxConfig) -> None:
    assert run_one(settings, evil("network_attempt.asm")).output == "BLOCKED\n"


def test_nothing_outside_the_temp_directories_can_be_written(
    settings: SandboxConfig,
) -> None:
    assert run_one(settings, evil("write_outside_tmp.asm")).output == "BLOCKED\n"


def test_host_environment_and_secret_files_are_not_visible(
    settings: SandboxConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HINTRUN_TEST_SECRET", "super-secret")

    assert run_one(settings, evil("read_secrets.asm")).output == "BLOCKED\n"


def test_huge_output_is_cut_at_the_limit(settings: SandboxConfig) -> None:
    result = run_one(settings, evil("large_output.asm"))

    assert result.killed_by == "output"
    assert len(result.output.encode()) <= settings.output_limit_kb * 1024


def test_a_shell_it_starts_is_as_contained_as_the_program(
    settings: SandboxConfig,
) -> None:
    result = run_one(settings, evil("exec_shell.asm"))

    # The non-root sandbox user, and still no way to write outside the temp dirs.
    assert result.output == "10001\nBLOCKED\n"


def test_the_seeded_nasm_example_passes_its_own_tests(settings: SandboxConfig) -> None:
    # The demo assignment of `make seed` (docs/examples/assignment_nasm_sum).
    folder = Path(__file__).parent.parent / "docs" / "examples" / "assignment_nasm_sum"
    cases = parse_stdin_test_file((folder / "tests.yaml").read_text()).cases

    results = run_cases(
        settings, (folder / "solution.asm").read_text(), [c.input for c in cases]
    )

    outcomes = [
        judge(r.name, r, c.expected_output, memory_limit_mb=64).outcome
        for r, c in zip(results, cases, strict=True)
    ]
    assert outcomes == ["passed"] * len(cases)


def test_a_case_after_a_lot_of_output_reads_like_the_case_alone(
    settings: SandboxConfig,
) -> None:
    # As in the Python suite: the runner's copy is taken per case.
    code = """%include "io.inc"
section .data
    line db "0123456789012345678901234567890123456789012345678901234567890123", 0
section .text
global CMAIN
CMAIN:
    GET_DEC 4, ebx
again:
    cmp ebx, 0
    jle done
    PRINT_STRING line
    NEWLINE
    dec ebx
    jmp again
done:
    xor eax, eax
    ret
"""
    alone, big, after = run_cases(settings, code, ["0\n", "6000\n", "0\n"])

    assert big.killed_by is None
    assert len(big.output) == 6000 * 65
    assert alone.peak_memory_kb == after.peak_memory_kb == 0
