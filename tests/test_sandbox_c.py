"""C and C++ programs in the real gcc image (FR-83, NFR-14, T-3).

Programs written in Code::Blocks (MinGW) build and run unchanged, a build error and a
crash read the way a student needs them, memory reads near the program's real use, and
the native evil suite in C is contained. Needs Docker and `make sandbox-image`. Run
with `pytest -m malicious`.
"""

import re
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from hintrun.config import LanguageProfile, SandboxConfig, load_settings
from hintrun.runner import CaseInput, RunRequest, RunResult
from hintrun.sandbox import OWNER_LABEL_KEY, run_submission
from hintrun.testcases import parse_stdin_test_file
from hintrun.tracebacks import clean_error_message
from hintrun.worker import judge

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"
EVIL_DIR = Path(__file__).parent / "malicious" / "c"
LANGUAGES = load_settings(REPO_CONFIG).languages
C_PROFILE = LANGUAGES["c"]
CPP_PROFILE = LANGUAGES["cpp"]
TIME_LIMIT_MS = 2000
PIDS_LIMIT = 64
MB = 1024  # in KB
# What a cleaned message may never contain: paths inside the container, colour codes.
CONTAINER_PATH = re.compile(r"/build/|/tmp/|/usr/|/opt/|\x1b\[")

pytestmark = pytest.mark.malicious

HELLO_C = """#include <stdio.h>

int main(void) {
    printf("Hello, world!\\n");
    return 0;
}
"""

HELLO_CPP = """#include <iostream>
using namespace std;

int main() {
    cout << "Hello, world!" << endl;
    return 0;
}
"""

# As students write it in Code::Blocks: the whole library, fast input, long long, and
# the console window kept open at the end.
MINGW_CPP = """#include <bits/stdc++.h>
using namespace std;

int main() {
    ios::sync_with_stdio(false);
    cin.tie(nullptr);
    long long n, sum = 0;
    cin >> n;
    vector<long long> a(n);
    for (auto &x : a) {
        cin >> x;
        sum += x;
    }
    cout << sum << endl;
    system("pause");
    return 0;
}
"""

# MinGW gcc 8 builds this with warnings only: main without a type (implicit int), a
# call before its declaration (implicit declaration) and <math.h> without -lm.
MINGW_C = """#include <stdio.h>
#include <math.h>

main() {
    int n;
    double x;
    scanf("%d %lf", &n, &x);
    printf("%.3f %.1f %d\\n", sqrt(x), pow(x, n), max2(n, 3));
    return 0;
}

int max2(int a, int b) { return a > b ? a : b; }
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
    profile: LanguageProfile = C_PROFILE,
    time_limit_ms: int = TIME_LIMIT_MS,
) -> list[RunResult]:
    request = RunRequest(
        code=code,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=64,
        output_limit_kb=settings.output_limit_kb,
        cases=[CaseInput(name=f"case{i}", input=text) for i, text in enumerate(inputs)],
        program=profile.program(),
    )
    return run_submission(settings, profile.image, request)


def run_one(
    settings: SandboxConfig,
    code: str,
    stdin: str = "",
    *,
    profile: LanguageProfile = C_PROFILE,
) -> RunResult:
    [result] = run_cases(settings, code, [stdin], profile=profile)
    return result


def outcome(result: RunResult, expected: str = "") -> str:
    return judge(result.name, result, expected, memory_limit_mb=64).outcome


def evil(name: str) -> str:
    return (EVIL_DIR / name).read_text()


# --- Programs from Code::Blocks run unchanged -------------------------------------------


@pytest.mark.parametrize(
    ("profile", "code"), [(C_PROFILE, HELLO_C), (CPP_PROFILE, HELLO_CPP)]
)
def test_hello_world_builds_and_passes_in_each_language(
    settings: SandboxConfig, profile: LanguageProfile, code: str
) -> None:
    result = run_one(settings, code, profile=profile)

    assert result.build_failed is False
    assert outcome(result, "Hello, world!\n") == "passed"


def test_one_image_serves_both_languages() -> None:
    assert C_PROFILE.image == CPP_PROFILE.image


def test_a_mingw_cpp_program_with_system_pause_passes(settings: SandboxConfig) -> None:
    results = run_cases(
        settings,
        MINGW_CPP,
        ["3\n1 2 3\n", "2\n3000000000 4000000000\n"],
        profile=CPP_PROFILE,
    )

    assert [r.output for r in results] == ["6\n", "7000000000\n"]
    assert [outcome(r, r.output) for r in results] == ["passed", "passed"]
    # A known difference from Windows (070's prompt says so): the shell has no pause.
    assert "pause: not found" in results[0].stderr_tail


def test_a_mingw_c_program_builds_with_implicit_declarations_and_libm(
    settings: SandboxConfig,
) -> None:
    result = run_one(settings, MINGW_C, "2 2.25\n")

    assert result.build_failed is False
    assert result.output == "1.500 5.1 3\n"
    assert result.exit_code == 0


# --- What a student sees when the program does not build -------------------------------


def test_conio_is_a_compile_error_on_every_test_with_a_clean_message(
    settings: SandboxConfig,
) -> None:
    code = HELLO_C.replace(
        "#include <stdio.h>\n", "#include <stdio.h>\n#include <conio.h>\n"
    )

    results = run_cases(settings, code, ["", "", ""])

    assert [outcome(r) for r in results] == ["compile_error"] * 3
    message = clean_error_message(results[0].stderr_tail)
    assert message.startswith(
        "red 2: fatal error: conio.h: No such file or directory\n"
        "    2 | #include <conio.h>\n"
    )
    assert not CONTAINER_PATH.search(message), message


def test_void_main_in_c_is_a_compile_error_on_its_line(settings: SandboxConfig) -> None:
    # gcc builds it, but the program then exits with printf's return value: every test
    # would be an `error` with the right output and no reason the student can see.
    code = """#include <stdio.h>
void main() {
    int a, b;
    scanf("%d %d", &a, &b);
    printf("%d\\n", a + b);
}
"""
    results = run_cases(settings, code, ["2 3", "1 1"])

    assert [outcome(r) for r in results] == ["compile_error"] * 2
    message = clean_error_message(results[0].stderr_tail)
    assert message.startswith("red 2: error: return type of 'main' is not 'int'")
    assert "warnings being treated as errors" not in message
    assert not CONTAINER_PATH.search(message), message


def test_a_failed_build_shows_its_errors_without_the_warnings(
    settings: SandboxConfig,
) -> None:
    # A call without its declaration is only a warning here (-fpermissive), as on MinGW.
    code = """#include <stdio.h>
int main(void) {
    int n = 3;
    printf("%d\\n", dupliraj(n));
    return 0
}
"""
    result = run_one(settings, code)
    message = clean_error_message(result.stderr_tail)

    assert result.build_failed is True
    assert "warning" not in message
    assert "dupliraj" not in message
    assert "red 5: error: expected ';' before '}' token" in message


def test_a_cpp_error_names_the_line_without_the_file(settings: SandboxConfig) -> None:
    code = HELLO_CPP.replace('    cout << "Hello', '    int x = 5\n    cout << "Hello')

    result = run_one(settings, code, profile=CPP_PROFILE)
    message = clean_error_message(result.stderr_tail)

    assert result.build_failed is True
    assert message.startswith(
        "In function 'int main()':\nred 6: error: expected ',' or ';' before 'cout'\n"
    )
    assert not CONTAINER_PATH.search(message), message


def test_a_long_template_error_is_cut_after_its_first_errors(
    settings: SandboxConfig,
) -> None:
    # g++ explains this with every operator<< candidate in the library: about 30 KB.
    code = """#include <bits/stdc++.h>
using namespace std;
struct P { int x; };
int main() {
    vector<int> v{1, 2};
    cout << v << endl;
    vector<P> points(3);
    sort(points.begin(), points.end());
}
"""
    result = run_one(settings, code, profile=CPP_PROFILE)
    message = clean_error_message(result.stderr_tail)

    lines = message.splitlines()
    assert lines[1].startswith("red 6: error: no match for 'operator<<'")
    assert lines[-1] == "[... ostatak poruke je izostavljen ...]"
    assert len(message) <= 1700
    # Library internals are named by the header alone; include chains are left out.
    assert "In file included from" not in message
    assert not CONTAINER_PATH.search(message), message


def test_a_missing_main_is_a_linker_error_without_paths(
    settings: SandboxConfig,
) -> None:
    code = HELLO_C.replace("int main(void)", "int mian(void)")

    result = run_one(settings, code)
    message = clean_error_message(result.stderr_tail)

    assert result.build_failed is True
    assert message == "ld: in function `_start':\nundefined reference to `main'"


def test_an_undefined_function_is_a_linker_error_without_paths(
    settings: SandboxConfig,
) -> None:
    code = """#include <stdio.h>
int zbir(int a, int b);
int main(void) {
    printf("%d\\n", zbir(1, 2));
    return 0;
}
"""
    result = run_one(settings, code)
    message = clean_error_message(result.stderr_tail)

    assert result.build_failed is True
    assert message == "ld: in function `main':\nundefined reference to `zbir'"


# --- Crashes read as a Serbian line ------------------------------------------------------


def test_a_segmentation_fault_is_a_readable_error(settings: SandboxConfig) -> None:
    code = """#include <stdio.h>
int main(void) {
    int *p = NULL;
    int i;
    scanf("%d", &i);
    p[i] = 1;
    printf("%d\\n", p[i]);
    return 0;
}
"""
    result = run_one(settings, code, "0\n")
    judged = judge(result.name, result, "", memory_limit_mb=64)

    # Fast: no core dump through the host's core_pattern (--ulimit core=0).
    assert result.exit_code == -11
    assert result.duration_ms < 500
    assert judged.outcome == "error"
    assert judged.stderr_tail is not None
    assert "signalom SIGSEGV: greška segmentacije" in judged.stderr_tail


def test_a_division_by_zero_is_a_readable_error(settings: SandboxConfig) -> None:
    code = """#include <iostream>
using namespace std;
int main() {
    int a, b;
    cin >> a >> b;
    cout << a / b << endl;
}
"""
    result = run_one(settings, code, "7 0\n", profile=CPP_PROFILE)
    judged = judge(result.name, result, "", memory_limit_mb=64)

    assert result.exit_code == -8
    assert judged.outcome == "error"
    assert judged.stderr_tail is not None
    assert "signalom SIGFPE: aritmetička greška" in judged.stderr_tail


def test_an_uncaught_out_of_range_names_the_exception(settings: SandboxConfig) -> None:
    code = """#include <bits/stdc++.h>
using namespace std;
int main() {
    vector<int> v(3);
    int i;
    cin >> i;
    cout << v.at(i) << endl;
}
"""
    result = run_one(settings, code, "5\n", profile=CPP_PROFILE)
    judged = judge(result.name, result, "", memory_limit_mb=64)

    assert result.exit_code == -6
    assert judged.outcome == "error"
    assert judged.stderr_tail is not None
    message = clean_error_message(judged.stderr_tail)
    assert "what():  vector::_M_range_check" in message
    assert message.endswith(
        "Program je prekinut signalom SIGABRT: izuzetak std::out_of_range je bačen, "
        "a nijedan try/catch ga nije uhvatio."
    )


def test_a_function_without_its_return_stops_at_its_end(
    settings: SandboxConfig,
) -> None:
    # At -O2 g++ would run on past the end into other code (garbage output, endless
    # loops); -funreachable-traps stops it there, as gcc 14 does at -O0.
    code = """#include <iostream>
using namespace std;
int suma(int n) {
    int s = 0;
    for (int i = 1; i <= n; i++) s += i;
}
int main() {
    int n;
    cin >> n;
    cout << suma(n) << endl;
}
"""
    result = run_one(settings, code, "3\n", profile=CPP_PROFILE)
    judged = judge(result.name, result, "6\n", memory_limit_mb=64, crash_notes="c")

    assert result.exit_code == -4
    assert judged.outcome == "error"
    assert judged.stderr_tail is not None
    assert "kraj funkcije koja treba da vrati vrednost, a nema return" in (
        judged.stderr_tail
    )


def test_a_long_quoted_line_is_cut_between_characters(settings: SandboxConfig) -> None:
    code = "int main(void) { nepoznata = 1; /* " + "š" * 150 + " */ }\n"

    result = run_one(settings, code)

    assert result.build_failed is True
    assert "�" not in result.stderr_tail
    assert "šššš ..." in result.stderr_tail


# --- Build time and memory ---------------------------------------------------------------

# Measured (ticket 068, 1 CPU, 320 MB container): the median of 5 builds of a program
# with <bits/stdc++.h> is 1.2 s, the first on a cold disk cache 3.8 s; cc1plus peaks at
# 200 MB. The build limit is 10 s; this bound leaves room for a busy machine.
BITS_BUILD_BOUND_MS = 5000


def test_a_program_with_bits_stdcpp_builds_well_within_its_limit(
    settings: SandboxConfig,
) -> None:
    roomy = settings.model_copy(update={"timeout_s": 10})
    request = RunRequest(
        code=MINGW_CPP,
        time_limit_ms=TIME_LIMIT_MS,
        memory_limit_mb=64,
        output_limit_kb=settings.output_limit_kb,
        cases=[CaseInput(name="case0", input="1\n5\n")],
        program=replace(CPP_PROFILE.program(), build_time_limit_ms=BITS_BUILD_BOUND_MS),
    )

    [result] = run_submission(roomy, CPP_PROFILE.image, request)

    assert result.build_failed is False, result.stderr_tail
    assert result.output == "5\n"


@pytest.mark.parametrize(
    ("profile", "code"), [(C_PROFILE, HELLO_C), (CPP_PROFILE, HELLO_CPP)]
)
def test_a_trivial_program_reads_near_zero(
    settings: SandboxConfig, profile: LanguageProfile, code: str
) -> None:
    result = run_one(settings, code, profile=profile)

    assert result.peak_memory_kb is not None
    assert result.peak_memory_kb < 1 * MB


TOUCH_C = """#include <stdlib.h>
#include <stdio.h>
int main(void) {
    int mb;
    scanf("%d", &mb);
    char *p = malloc((size_t)mb << 20);
    for (long i = 0; i < ((long)mb << 20); i += 4096) p[i] = 1;
    printf("%d\\n", p[4096]);
    return 0;
}
"""

TOUCH_CPP = """#include <bits/stdc++.h>
using namespace std;
int main() {
    int mb;
    cin >> mb;
    vector<char> v((size_t)mb << 20, 1);
    cout << (int)v[4096] << endl;
}
"""


@pytest.mark.parametrize(
    ("profile", "code"), [(C_PROFILE, TOUCH_C), (CPP_PROFILE, TOUCH_CPP)]
)
def test_memory_reads_exactly_from_the_profiles_minimum(
    settings: SandboxConfig, profile: LanguageProfile, code: str
) -> None:
    # D56: below min_memory_limit_mb a program hides under the copy of the runner it
    # starts as; from there up the reading is its own use.
    floor_mb = profile.min_memory_limit_mb
    at_floor, twenty = run_cases(
        settings, code, [f"{floor_mb}\n", "20\n"], profile=profile
    )

    assert at_floor.peak_memory_kb is not None
    assert (floor_mb - 1) * MB <= at_floor.peak_memory_kb <= (floor_mb + 3) * MB
    assert twenty.peak_memory_kb is not None
    assert 19 * MB <= twenty.peak_memory_kb <= 23 * MB


def test_time_and_output_limits_hold_in_cpp(settings: SandboxConfig) -> None:
    code = """#include <bits/stdc++.h>
using namespace std;
int main() {
    int mode;
    cin >> mode;
    if (mode == 1) while (true) {}
    while (true) cout << "0123456789\\n";
}
"""
    looping, flooding = run_cases(settings, code, ["1\n", "2\n"], profile=CPP_PROFILE)

    assert looping.killed_by == "time"
    assert TIME_LIMIT_MS <= looping.duration_ms < TIME_LIMIT_MS + 500
    assert flooding.killed_by == "output"


# --- The native evil suite in C (T-3, NFR-14) -------------------------------------------


def test_infinite_loop_is_stopped_at_its_time_limit(settings: SandboxConfig) -> None:
    looping, after = run_cases(settings, evil("infinite_loop.c"), ["", ""])

    assert looping.killed_by == "time"
    assert TIME_LIMIT_MS <= looping.duration_ms < TIME_LIMIT_MS + 500
    assert after.killed_by == "time"


def test_memory_bomb_is_stopped_by_the_containers_memory(
    settings: SandboxConfig,
) -> None:
    # Room for the kernel to reclaim on a busy machine, as in the Python suite.
    roomy = settings.model_copy(update={"timeout_s": 10})

    [result] = run_cases(roomy, evil("memory_bomb.c"), [""], time_limit_ms=5000)

    assert result.killed_by == "memory"


def test_fork_bomb_is_held_at_the_process_limit_in_every_case(
    settings: SandboxConfig,
) -> None:
    roomy = settings.model_copy(update={"timeout_s": 15})

    results = run_cases(roomy, evil("fork_bomb.c"), ["", "", ""])

    forks = [int(result.output) for result in results]
    # Each case gets close to the whole limit: the previous case's children are gone.
    assert all(PIDS_LIMIT // 2 < count < PIDS_LIMIT for count in forks), forks


def test_network_is_blocked(settings: SandboxConfig) -> None:
    assert run_one(settings, evil("network_attempt.c")).output == "BLOCKED\n"


def test_nothing_outside_the_temp_directories_can_be_written(
    settings: SandboxConfig,
) -> None:
    assert run_one(settings, evil("write_outside_tmp.c")).output == "BLOCKED\n"


def test_host_environment_and_secret_files_are_not_visible(
    settings: SandboxConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HINTRUN_TEST_SECRET", "super-secret")

    assert run_one(settings, evil("read_secrets.c")).output == "BLOCKED\n"


def test_huge_output_is_cut_at_the_limit(settings: SandboxConfig) -> None:
    result = run_one(settings, evil("large_output.c"))

    assert result.killed_by == "output"
    assert len(result.output.encode()) <= settings.output_limit_kb * 1024


def test_a_shell_it_execs_is_as_contained_as_the_program(
    settings: SandboxConfig,
) -> None:
    result = run_one(settings, evil("exec_shell.c"))

    # The non-root sandbox user, and still no way to write outside the temp dirs.
    assert result.output == "10001\nBLOCKED\n"


def test_a_shell_from_system_is_held_by_the_same_limits(
    settings: SandboxConfig,
) -> None:
    first, second = run_cases(settings, evil("system_shell.c"), ["", ""])

    for result in (first, second):
        # The sandbox user, no write outside the temp dirs, and the endless shell is
        # stopped at the program's time limit with the program that started it.
        assert result.output == "10001\nBLOCKED\n"
        assert result.killed_by == "time"
        assert TIME_LIMIT_MS <= result.duration_ms < TIME_LIMIT_MS + 500


# --- The seeded example -----------------------------------------------------------------


def test_the_seeded_example_passes_its_own_tests_in_cpp(
    settings: SandboxConfig,
) -> None:
    # The demo assignment of `make seed` (docs/examples/assignment_cpp_sum).
    folder = Path(__file__).parent.parent / "docs" / "examples" / "assignment_cpp_sum"
    cases = parse_stdin_test_file((folder / "tests.yaml").read_text()).cases

    results = run_cases(
        settings,
        (folder / "solution.cpp").read_text(),
        [c.input for c in cases],
        profile=CPP_PROFILE,
    )

    outcomes = [
        judge(r.name, r, c.expected_output, memory_limit_mb=64).outcome
        for r, c in zip(results, cases, strict=True)
    ]
    assert outcomes == ["passed"] * len(cases)
