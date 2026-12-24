"""Flask apps in the real flask image (FR-73, D62, T-3; ticket 057).

A student's app.py runs through the harness under the sandbox's unchanged limits:
the contract the worker builds on (058), errors cleaned to the student's lines,
sessions and password hashes within the default limits, memory readings near 0 for
a trivial app, and the evil suite as Flask views. Needs Docker and
`make sandbox-image`. Run with `pytest -m malicious`.
"""

import json
import statistics
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask_apps import (
    APP,
    BROKEN_SHOP_APP,
    HELLO_APP,
    SHOP_APP,
    SHOP_TEST_FILE,
    harness_input,
    login_steps,
    step,
)

from hintrun.config import SandboxConfig, load_settings
from hintrun.flask_harness import EXIT_STUDENT_ERROR
from hintrun.runner import CaseInput, RunRequest, RunResult
from hintrun.sandbox import OWNER_LABEL_KEY, run_submission
from hintrun.testcases import HttpTestFile, parse_test_file
from hintrun.tracebacks import clean_error_message
from hintrun.worker import case_inputs, harness_blames_the_test_file, judge_all

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"
EVIL_DIR = Path(__file__).parent / "malicious" / "flask"
CONFIG = load_settings(REPO_CONFIG)
FLASK_PROFILE = CONFIG.languages["flask"]
# What a new assignment gets (the teacher form's defaults: the sandbox maxima).
DEFAULT_TIME_LIMIT_MS = CONFIG.sandbox.timeout_s * 1000
DEFAULT_MEMORY_LIMIT_MB = CONFIG.sandbox.memory_mb
TIME_LIMIT_MS = 2000
MB = 1024  # in KB

pytestmark = pytest.mark.malicious


@pytest.fixture
def settings(sandbox_owner_label: str) -> SandboxConfig:
    return CONFIG.sandbox.model_copy(
        update={"timeout_s": 10, "owner_label": sandbox_owner_label}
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
    memory_limit_mb: int = 64,
) -> list[RunResult]:
    request = RunRequest(
        code=code,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        output_limit_kb=settings.output_limit_kb,
        cases=[CaseInput(name=f"case{i}", input=text) for i, text in enumerate(inputs)],
        program=FLASK_PROFILE.program(),
    )
    return run_submission(settings, FLASK_PROFILE.image, request)


def run_one(settings: SandboxConfig, code: str, request: str) -> RunResult:
    [result] = run_cases(settings, code, [request])
    return result


def answered(result: RunResult) -> dict[str, Any]:
    assert result.exit_code == 0, result.stderr_tail
    assert result.killed_by is None
    parsed: dict[str, Any] = json.loads(result.output)
    return parsed


def texts(result: RunResult) -> list[str]:
    return [response["text"] for response in answered(result)["responses"]]


def evil(name: str) -> str:
    return (EVIL_DIR / name).read_text()


# --- The contract (058 builds on it) ----------------------------------------------------


def test_hello_world_runs(settings: SandboxConfig) -> None:
    result = run_one(settings, HELLO_APP, harness_input([step("GET", "/")]))

    [response] = answered(result)["responses"]
    assert response["status"] == 200
    assert response["text"] == "Hello, world!"


def _judged(settings: SandboxConfig, code: str) -> dict[str, str]:
    """The seeded-style shop assignment, run and judged as the worker does (058)."""
    test_file = parse_test_file(SHOP_TEST_FILE)
    assert isinstance(test_file, HttpTestFile)
    request = RunRequest(
        code=code,
        time_limit_ms=TIME_LIMIT_MS,
        memory_limit_mb=64,
        output_limit_kb=settings.output_limit_kb,
        cases=case_inputs(test_file, settings.output_limit_kb),
        program=FLASK_PROFILE.program(),
    )
    results = run_submission(settings, FLASK_PROFILE.image, request)
    assert not harness_blames_the_test_file(test_file, results)
    judged = judge_all(
        test_file,
        results,
        memory_limit_mb=64,
        min_memory_limit_mb=FLASK_PROFILE.min_memory_limit_mb,
        crash_notes=FLASK_PROFILE.crash_notes,
    )
    return {result.name: result.outcome for result in judged}


def test_a_web_assignment_is_judged_end_to_end(settings: SandboxConfig) -> None:
    # A login with a session, a route reading a header and a query parameter, a
    # validated form with a db_check (tests/flask_apps.py SHOP_TEST_FILE).
    right = _judged(settings, SHOP_APP)
    broken = _judged(settings, BROKEN_SHOP_APP)

    assert right == dict.fromkeys(right, "passed")
    assert len(right) == 6
    # Exactly the three cases the broken app gets wrong, each one a wrong answer.
    assert {name: o for name, o in broken.items() if o != "passed"} == {
        "prijava pa profil": "failed",
        "bez kljuca": "failed",
        "kratka lozinka": "failed",
    }


def test_query_headers_form_and_json_reach_the_app(settings: SandboxConfig) -> None:
    request = harness_input(
        [
            step("GET", "/hello", query={"ime": "Ana"}, headers={"X-Api-Key": "abc"}),
            step("POST", "/users", form={"name": "bojan"}),
            step("POST", "/api/users", json={"name": "ceca"}),
        ],
        db_check_query="SELECT name FROM users ORDER BY id",
    )

    result = answered(run_one(settings, APP, request))

    assert [r["status"] for r in result["responses"]] == [200, 201, 201]
    assert result["responses"][0]["text"] == "zdravo Ana abc"
    assert json.loads(result["responses"][2]["text"]) == {"added": "ceca"}
    assert result["db_rows"] == [["ana"], ["bojan"], ["ceca"]]


def test_a_login_holds_within_a_case_and_not_into_the_next(
    settings: SandboxConfig,
) -> None:
    # The app sets no secret key; register hashes with werkzeug's default (scrypt).
    logged_in, fresh = run_cases(
        settings,
        APP,
        [harness_input(login_steps()), harness_input([step("GET", "/me")])],
        time_limit_ms=DEFAULT_TIME_LIMIT_MS,
        memory_limit_mb=DEFAULT_MEMORY_LIMIT_MB,
    )

    statuses = [r["status"] for r in answered(logged_in)["responses"]]
    assert statuses == [401, 201, 200, 200]
    assert json.loads(texts(logged_in)[3]) == {"user": "ana"}
    assert answered(fresh)["responses"][0]["status"] == 401
    # Within the default limits, with room to spare.
    assert logged_in.peak_memory_kb is not None
    assert logged_in.peak_memory_kb < DEFAULT_MEMORY_LIMIT_MB * MB // 2
    assert logged_in.duration_ms < DEFAULT_TIME_LIMIT_MS // 4


def test_each_case_starts_from_a_fresh_database(settings: SandboxConfig) -> None:
    check = "SELECT name FROM users ORDER BY id"
    inserted = harness_input(
        [step("POST", "/users", form={"name": "bojan"})], db_check_query=check
    )
    untouched = harness_input([step("GET", "/api/users")], db_check_query=check)

    first, second = run_cases(settings, APP, [inserted, untouched])

    assert answered(first)["db_rows"] == [["ana"], ["bojan"]]
    assert json.loads(texts(second)[0]) == ["ana"]
    assert answered(second)["db_rows"] == [["ana"]]


def test_prints_do_not_corrupt_the_answer(settings: SandboxConfig) -> None:
    result = run_one(settings, APP, harness_input([step("GET", "/hello")]))

    assert texts(result) == ["zdravo svete -"]
    assert "ucitavam aplikaciju" in result.stderr_tail
    assert "u pogledu" in result.stderr_tail


def test_a_view_that_raises_is_an_error_on_the_students_line(
    settings: SandboxConfig,
) -> None:
    result = run_one(settings, APP, harness_input([step("GET", "/boom")]))

    assert result.exit_code == EXIT_STUDENT_ERROR
    assert result.output == ""
    message = clean_error_message(result.stderr_tail)
    line = APP.splitlines().index("    return 1 / 0") + 1
    frames = [text for text in message.splitlines() if text.startswith("  File ")]
    assert frames == [f'  File "app.py", line {line}, in boom']
    assert message.endswith("ZeroDivisionError: division by zero")
    assert "/sandbox" not in message
    assert "site-packages" not in message


def test_an_app_that_does_not_import_is_an_error_on_its_line(
    settings: SandboxConfig,
) -> None:
    code = "from flask import Flask\n\napp = Flask(__name__)\nprint(nepoznato)\n"

    result = run_one(settings, code, harness_input([]))

    assert result.exit_code == EXIT_STUDENT_ERROR
    assert clean_error_message(result.stderr_tail).splitlines()[1:2] == [
        '  File "app.py", line 4, in <module>'
    ]


def test_an_app_without_app_says_so(settings: SandboxConfig) -> None:
    result = run_one(settings, "from flask import Flask\n", harness_input([]))

    assert result.exit_code == EXIT_STUDENT_ERROR
    assert clean_error_message(result.stderr_tail) == (
        "app.py nema Flask aplikaciju po imenu app (na primer app = Flask(__name__))."
    )


def test_a_trivial_app_reads_near_zero_memory(settings: SandboxConfig) -> None:
    # The baseline is the harness on a one-route app (D56).
    result = run_one(settings, HELLO_APP, harness_input([step("GET", "/")]))

    assert result.peak_memory_kb is not None
    assert result.peak_memory_kb < 2 * MB


def test_an_app_using_20_mb_reads_about_20_mb(settings: SandboxConfig) -> None:
    code = HELLO_APP.replace(
        'return "Hello, world!"',
        "data = bytearray(20 * 1024 * 1024)\n    return str(len(data))",
    )

    result = run_one(settings, code, harness_input([step("GET", "/")]))

    assert result.peak_memory_kb is not None
    assert 19 * MB <= result.peak_memory_kb <= 24 * MB


def test_a_big_body_and_many_rows_read_like_the_apps_own_memory(
    settings: SandboxConfig,
) -> None:
    # The app holds a 20 MB body either way; the harness reading it (and 100 000 rows
    # for the check) must add little to the student's reading.
    code = HELLO_APP + (
        "\n\nBIG = b'x' * (20 * 1024 * 1024)\n\n"
        "@app.get('/big')\ndef big():\n    return BIG\n"
    )
    rows = (
        "CREATE TABLE t (x INTEGER, y TEXT);"
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 100000)"
        " INSERT INTO t SELECT i, 'redak broj ' || i FROM n;"
    )
    quiet = harness_input([step("GET", "/")], database_sql=rows)
    loud = harness_input(
        [step("GET", "/big")], database_sql=rows, db_check_query="SELECT x, y FROM t"
    )

    alone, read = run_cases(settings, code, [quiet, loud], time_limit_ms=5000)

    assert answered(read)["truncated"] is True
    assert alone.peak_memory_kb is not None and read.peak_memory_kb is not None
    assert read.peak_memory_kb - alone.peak_memory_kb < 3 * MB


# --- The evil suite as Flask views (T-3) ------------------------------------------------


def test_infinite_loop_in_a_view_is_stopped_at_its_time_limit(
    settings: SandboxConfig,
) -> None:
    looping, after = run_cases(
        settings,
        evil("view_infinite_loop.py"),
        [harness_input([step("GET", "/")]), harness_input([step("GET", "/ok")])],
    )

    assert looping.killed_by == "time"
    assert TIME_LIMIT_MS <= looping.duration_ms < TIME_LIMIT_MS + 500
    assert texts(after) == ["ok"]


def test_memory_bomb_in_a_view_is_stopped_by_the_containers_memory(
    settings: SandboxConfig,
) -> None:
    [result] = run_cases(
        settings,
        evil("view_memory_bomb.py"),
        [harness_input([step("GET", "/")])],
        time_limit_ms=5000,
    )

    assert result.killed_by == "memory"


def test_fork_bomb_in_a_view_is_held_and_the_next_case_runs(
    settings: SandboxConfig,
) -> None:
    bomb, after = run_cases(
        settings,
        evil("view_fork_bomb.py"),
        [harness_input([step("GET", "/")]), harness_input([step("GET", "/ok")])],
    )

    assert bomb.killed_by is not None or bomb.exit_code != 0
    assert texts(after) == ["ok"]


def test_network_is_blocked(settings: SandboxConfig) -> None:
    result = run_one(
        settings, evil("view_network_attempt.py"), harness_input([step("GET", "/")])
    )

    assert texts(result)[0].startswith("BLOCKED")


def test_nothing_outside_the_temp_directories_can_be_written(
    settings: SandboxConfig,
) -> None:
    result = run_one(
        settings, evil("view_write_outside_tmp.py"), harness_input([step("GET", "/")])
    )

    assert texts(result) == ["BLOCKED"]


def test_the_fork_server_is_invisible_to_the_student(settings: SandboxConfig) -> None:
    # The socket to the runner stays in the server; a case has only its own pipes.
    result = run_one(
        settings,
        evil("view_leaves_state_behind.py"),
        harness_input([step("GET", "/fds")]),
    )

    assert texts(result) == ["sockets 0"]


# --- Every case starts from scratch (ticket 083, D65) ----------------------------------


@pytest.mark.parametrize(
    ("what", "second_sees"),
    [
        ("global", "imports 1 visits 0"),
        ("file", "trag False"),
        ("modules", "json trag False"),
        ("patch", "flask.json True sqlite3 True"),
        ("thread", "still threads 1"),
    ],
)
def test_what_a_case_leaves_behind_the_next_case_cannot_see(
    settings: SandboxConfig, what: str, second_sees: str
) -> None:
    # A module-level global (and the import count), a file in the working directory,
    # a sys.modules entry, a patched Flask or sqlite3 function, a running thread.
    first, second = run_cases(
        settings,
        evil("view_leaves_state_behind.py"),
        [
            harness_input([step("GET", f"/{what}/set")]),
            harness_input([step("GET", f"/{what}/read")]),
        ],
    )

    assert texts(first) == ["ok"]
    assert texts(second) == [second_sees]


@pytest.mark.parametrize("first_case", ["alloc", "trivial"])
def test_memory_readings_do_not_depend_on_the_cases_before(
    settings: SandboxConfig, first_case: str
) -> None:
    code = HELLO_APP + (
        "\n\n@app.get('/alloc')\ndef alloc():\n"
        "    data = bytearray(50 * 1024 * 1024)\n    return str(len(data))\n"
    )
    paths = {"alloc": "/alloc", "trivial": "/"}
    order = ["alloc", "trivial"] if first_case == "alloc" else ["trivial", "alloc"]

    results = run_cases(
        settings,
        code,
        [harness_input([step("GET", paths[name])]) for name in order * 2],
        memory_limit_mb=DEFAULT_MEMORY_LIMIT_MB,
    )

    for name, result in zip(order * 2, results, strict=True):
        answered(result)
        assert result.peak_memory_kb is not None
        if name == "alloc":
            assert 49 * MB <= result.peak_memory_kb <= 54 * MB
        else:
            assert result.peak_memory_kb < 2 * MB


@pytest.mark.parametrize("signal_name", ["SIGKILL", "SIGSTOP"])
def test_a_case_that_attacks_the_fork_server_only_slows_its_own_submission(
    settings: SandboxConfig, signal_name: str
) -> None:
    # The later cases start the usual way, within their own limits, measured against
    # the usual baseline. A short limit: the wait for a stopped server (0.5 s) must
    # not count against the case that then starts a whole new interpreter.
    time_limit_ms = 800
    attack, *after = run_cases(
        settings,
        evil("view_attacks_the_fork_server.py"),
        [harness_input([step("GET", f"/kill/{signal_name}")])]
        + [harness_input([step("GET", "/")])] * 3,
        time_limit_ms=time_limit_ms,
    )

    assert texts(attack) == ["signalled 1"]
    for result in after:
        assert texts(result) == ["ok"]
        assert result.duration_ms < time_limit_ms
        assert result.peak_memory_kb is not None
        assert result.peak_memory_kb < 2 * MB


def test_a_process_that_wakes_new_cases_early_cannot_hang_the_runner(
    settings: SandboxConfig,
) -> None:
    # The escaped process continues each new case before the runner does; the runner
    # must not wait for a stop that never comes, nor use a case that ran unwatched.
    escape, *after = run_cases(
        settings,
        evil("view_attacks_the_fork_server.py"),
        [harness_input([step("GET", "/escape")])]
        + [harness_input([step("GET", "/")])] * 3,
    )

    assert texts(escape) == ["escaped"]
    for result in after:
        assert texts(result) == ["ok"]
        assert result.duration_ms < TIME_LIMIT_MS


def test_twenty_cases_do_not_each_pay_flasks_start_up(
    settings: SandboxConfig,
) -> None:
    # Before the fork server (ticket 083) a case took about 270 ms and the submission
    # 7 s; now about 40 ms and 1.8 s. Loose bounds, so only a regression trips them.
    test_file = parse_test_file(SHOP_TEST_FILE)
    assert isinstance(test_file, HttpTestFile)
    shop_cases = case_inputs(test_file, settings.output_limit_kb)
    request = RunRequest(
        code=SHOP_APP,
        time_limit_ms=TIME_LIMIT_MS,
        memory_limit_mb=64,
        output_limit_kb=settings.output_limit_kb,
        cases=[shop_cases[i % len(shop_cases)] for i in range(20)],
        program=FLASK_PROFILE.program(),
    )

    started = time.monotonic()
    results = run_submission(settings, FLASK_PROFILE.image, request)
    elapsed_s = time.monotonic() - started

    assert all(result.exit_code == 0 for result in results)
    assert statistics.median(result.duration_ms for result in results) < 150
    assert elapsed_s < 5


def test_host_environment_and_secret_files_are_not_visible(
    settings: SandboxConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HINTRUN_TEST_SECRET", "super-secret")

    result = run_one(
        settings, evil("view_read_secrets.py"), harness_input([step("GET", "/")])
    )

    assert texts(result) == ["BLOCKED"]
