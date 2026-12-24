import json
from typing import Any

import pytest
import yaml

from hintrun.judging import outputs_match, same_data
from hintrun.runner import KillReason, RunResult
from hintrun.testcases import HttpCase, HttpTestFile, parse_test_file
from hintrun.tracebacks import NO_ANSWER_MESSAGE
from hintrun.worker import judge, judge_http

LIMIT_MB = 16
LIMIT_KB = LIMIT_MB * 1024


def _run(
    output: str = "3\n",
    exit_code: int | None = 0,
    killed_by: KillReason | None = None,
    peak_memory_kb: int | None = None,
) -> RunResult:
    return RunResult(
        name="case_1",
        output=output,
        stderr_tail="",
        exit_code=exit_code,
        duration_ms=12,
        killed_by=killed_by,
        peak_memory_kb=peak_memory_kb,
    )


@pytest.mark.parametrize(
    ("run", "expected_outcome"),
    [
        pytest.param(_run(), "passed", id="matching-output"),
        pytest.param(_run(output="4\n"), "failed", id="wrong-answer"),
        pytest.param(_run(output="", exit_code=1), "error", id="crash-no-output"),
        # A program that prints the right answer and then crashes is still broken.
        pytest.param(_run(exit_code=1), "error", id="crash-after-right-output"),
        # A killed case has no exit code at all: the runner never saw it finish.
        pytest.param(_run(exit_code=None, killed_by="time"), "tle", id="time"),
        pytest.param(_run(exit_code=None, killed_by="memory"), "mle", id="memory"),
        pytest.param(_run(exit_code=None, killed_by="output"), "ole", id="output"),
        # D49: the assignment's memory limit is judged from the measured peak.
        pytest.param(_run(peak_memory_kb=LIMIT_KB), "passed", id="at-memory-limit"),
        pytest.param(
            _run(peak_memory_kb=LIMIT_KB + 1), "correct_mle", id="correct-over-memory"
        ),
        pytest.param(
            _run(output="4\n", peak_memory_kb=LIMIT_KB * 4),
            "failed",
            id="wrong-and-over-memory",
        ),
        pytest.param(
            _run(exit_code=1, peak_memory_kb=LIMIT_KB * 4),
            "error",
            id="crash-and-over-memory",
        ),
        # Not measured is not blamed on the student.
        pytest.param(_run(peak_memory_kb=None), "passed", id="memory-not-measured"),
        # Nothing stops a hog at the limit any more, so it runs into the time or
        # output kill. Over the memory limit, memory is the reason, not speed.
        pytest.param(
            _run(exit_code=None, killed_by="time", peak_memory_kb=LIMIT_KB + 1),
            "mle",
            id="time-kill-over-memory",
        ),
        pytest.param(
            _run(exit_code=None, killed_by="output", peak_memory_kb=LIMIT_KB * 2),
            "mle",
            id="output-kill-over-memory",
        ),
        pytest.param(
            _run(exit_code=None, killed_by="time", peak_memory_kb=LIMIT_KB),
            "tle",
            id="time-kill-within-memory",
        ),
        # The container's own memory kill stays mle, whatever the output was.
        pytest.param(
            _run(exit_code=None, killed_by="memory", peak_memory_kb=LIMIT_KB * 15),
            "mle",
            id="container-memory-kill",
        ),
    ],
)
def test_judge_outcome(run: RunResult, expected_outcome: str) -> None:
    result = judge("case_1", run, "3\n", memory_limit_mb=LIMIT_MB)

    assert result.outcome == expected_outcome


def test_judge_keeps_the_measured_peak() -> None:
    result = judge("case_1", _run(peak_memory_kb=1234), "3\n", memory_limit_mb=LIMIT_MB)

    assert result.peak_memory_kb == 1234


def test_judge_keeps_name_and_duration() -> None:
    result = judge("case_1", _run(), "3\n", memory_limit_mb=LIMIT_MB)

    assert result.name == "case_1"
    assert result.duration_ms == 12


def test_killed_run_is_judged_by_kill_reason_not_by_output() -> None:
    # Output that happens to match must not turn a timeout into a pass.
    result = judge(
        "case_1",
        _run(output="3\n", exit_code=None, killed_by="time"),
        "3\n",
        memory_limit_mb=LIMIT_MB,
    )

    assert result.outcome == "tle"


def test_trailing_newline_difference_is_ignored() -> None:
    result = judge("case_1", _run(output="3"), "3\n", memory_limit_mb=LIMIT_MB)

    assert result.outcome == "passed"


@pytest.mark.parametrize(
    ("actual", "expected", "should_match"),
    [
        pytest.param("3\n", "3\n", True, id="exact-match"),
        pytest.param("3", "3\n", True, id="actual-lacks-trailing-newline"),
        pytest.param("3\n", "3", True, id="expected-lacks-trailing-newline"),
        pytest.param("3\n", "4\n", False, id="wrong-answer"),
        pytest.param("3\n", "3\n\n", True, id="expected-has-trailing-blank-line"),
        pytest.param("3\n\n", "3\n", True, id="actual-has-trailing-blank-line"),
        pytest.param("3\n\n\n", "3\n", True, id="several-trailing-blank-lines"),
        # A last line with only spaces is blank once its right side is stripped.
        pytest.param("3\n  \n", "3\n", True, id="trailing-whitespace-only-line"),
        pytest.param("", "\n", True, id="empty-vs-lone-newline"),
        pytest.param("1\r\n2\r\n", "1\n2\n", True, id="crlf-line-endings"),
        pytest.param("1 \n2\t\n", "1\n2\n", True, id="trailing-whitespace-per-line"),
        # Truncated or extra output must be a mismatch, never a crash or a pass.
        pytest.param("1", "1\n2\n", False, id="truncated-output"),
        pytest.param("1\n", "1\n2\n", False, id="fewer-lines-than-expected"),
        pytest.param("1\n2\n", "1\n", False, id="more-lines-than-expected"),
        pytest.param("", "0\n", False, id="no-output-is-not-a-pass"),
        pytest.param("1\n", "1\n\n\n2", False, id="expected-has-more-after-blanks"),
        # Everything except line ends is exact.
        pytest.param("  3\n", "3\n", False, id="leading-whitespace-in-actual"),
        pytest.param("3\n", "  3\n", False, id="leading-whitespace-in-expected"),
        pytest.param("1\n\n2\n", "1\n2\n", False, id="blank-line-in-the-middle"),
        pytest.param("\n3\n", "3\n", False, id="leading-blank-line"),
        pytest.param("1 2\n", "1  2\n", False, id="inner-spaces-differ"),
        pytest.param("Hello\n", "hello\n", False, id="case-differs"),
        pytest.param("3.0\n", "3\n", False, id="number-formatting-differs"),
        # D23 normalizes only \r\n; a lone \r is not a line break.
        pytest.param("1\r2\n", "1\n2\n", False, id="lone-carriage-return"),
    ],
)
def test_outputs_match(actual: str, expected: str, should_match: bool) -> None:
    assert outputs_match(actual, expected) is should_match


@pytest.mark.parametrize(
    ("output", "expected_output", "expected_outcome"),
    [
        pytest.param("3\r\n", "3\n", "passed", id="crlf-passes"),
        pytest.param("3 \n\n", "3\n", "passed", id="trailing-whitespace-passes"),
        # Guards the call site: judge must use outputs_match, not str.strip().
        pytest.param("  3\n", "3\n", "failed", id="leading-whitespace-fails"),
        pytest.param("1", "1\n2\n", "failed", id="truncated-output-fails"),
        pytest.param("", "0\n", "failed", id="no-output-fails"),
    ],
)
def test_judge_uses_the_comparison_rules(
    output: str, expected_output: str, expected_outcome: str
) -> None:
    result = judge(
        "case_1", _run(output=output), expected_output, memory_limit_mb=LIMIT_MB
    )

    assert result.outcome == expected_outcome


def test_judge_carries_the_stderr_tail_through() -> None:
    run = RunResult(
        name="case_1",
        output="",
        stderr_tail="ZeroDivisionError: division by zero",
        exit_code=1,
        duration_ms=12,
        killed_by=None,
    )

    result = judge("case_1", run, "3\n", memory_limit_mb=LIMIT_MB)

    assert result.outcome == "error"
    assert result.stderr_tail == "ZeroDivisionError: division by zero"


@pytest.mark.parametrize("hidden", [True, False])
def test_judge_carries_the_hidden_flag_through(hidden: bool) -> None:
    result = judge("case_1", _run(), "3\n", hidden, memory_limit_mb=LIMIT_MB)

    assert result.hidden is hidden


def test_judge_cases_are_visible_by_default() -> None:
    assert judge("case_1", _run(), "3\n", memory_limit_mb=LIMIT_MB).hidden is False


@pytest.mark.parametrize("killed_by", [None, "time", "memory"])
def test_a_failed_build_is_a_compile_error_whatever_it_printed(
    killed_by: KillReason | None,
) -> None:
    # FR-55: never a pass on an empty expected output, nor the student's time or
    # memory limit: a build stopped for time or memory is still a build that failed.
    run = RunResult(
        name="a",
        output="",
        stderr_tail="error: invalid instruction\n",
        exit_code=None if killed_by else 1,
        duration_ms=0,
        killed_by=killed_by,
        build_failed=True,
    )

    assert judge("a", run, "", memory_limit_mb=64).outcome == "compile_error"


# --- FR-55: endings no tool explains get a readable line ------------------------------


def _crashed(exit_code: int, stderr: str = "") -> RunResult:
    return RunResult(
        name="a",
        output="",
        stderr_tail=stderr,
        exit_code=exit_code,
        duration_ms=3,
        killed_by=None,
    )


def test_a_segmentation_fault_is_an_error_with_a_readable_message() -> None:
    result = judge("a", _crashed(-11), "3\n", memory_limit_mb=64)

    assert result.outcome == "error"
    assert result.stderr_tail is not None
    assert "SIGSEGV" in result.stderr_tail
    assert "greška segmentacije" in result.stderr_tail


def test_a_division_by_zero_signal_names_the_cause() -> None:
    result = judge("a", _crashed(-8), "3\n", memory_limit_mb=64)

    assert result.stderr_tail is not None
    assert "SIGFPE" in result.stderr_tail
    assert "deljenje nulom" in result.stderr_tail


def test_an_exit_code_without_a_message_is_explained() -> None:
    # A NASM program that ends without `xor eax, eax` returns whatever eax held.
    result = judge("a", _crashed(5), "3\n", memory_limit_mb=64)

    assert result.outcome == "error"
    assert result.stderr_tail == (
        "Program je završio rad sa izlaznim kodom 5 umesto 0.\n"
    )


def test_a_python_traceback_gets_nothing_added() -> None:
    traceback = "Traceback (most recent call last):\nValueError: boom\n"

    result = judge("a", _crashed(1, traceback), "3\n", memory_limit_mb=64)

    assert result.stderr_tail == traceback


def test_a_build_stopped_for_time_says_so() -> None:
    run = RunResult(
        name="a",
        output="",
        stderr_tail="",
        exit_code=None,
        duration_ms=0,
        killed_by="time",
        build_failed=True,
    )

    result = judge("a", run, "", memory_limit_mb=64)

    assert result.outcome == "compile_error"
    assert result.stderr_tail == (
        "Prevođenje programa je trajalo predugo, pa je prekinuto.\n"
    )


# --- D49, ticket 031: a limit below the language's measurable minimum -------------------


def test_memory_gives_no_verdict_below_the_languages_minimum() -> None:
    # NASM's minimum is 16 MB: a 10 MB limit cannot be judged from the reading.
    over = _run(peak_memory_kb=12 * 1024)

    result = judge("a", over, "3\n", memory_limit_mb=10, min_memory_limit_mb=16)

    assert result.outcome == "passed"


def test_a_time_kill_below_the_minimum_stays_a_time_kill() -> None:
    killed = _run(exit_code=None, killed_by="time", peak_memory_kb=12 * 1024)

    result = judge("a", killed, "3\n", memory_limit_mb=10, min_memory_limit_mb=16)

    assert result.outcome == "tle"


def test_at_the_minimum_memory_is_judged_again() -> None:
    over = _run(peak_memory_kb=20 * 1024)

    result = judge("a", over, "3\n", memory_limit_mb=16, min_memory_limit_mb=16)

    assert result.outcome == "correct_mle"


# --- Web cases (FR-74, ticket 058) ------------------------------------------------------


def _web_case(
    expect: dict[str, Any] | None, db_check: dict[str, Any] | None = None
) -> HttpCase:
    """A case of a login step without expectation, then the step under test."""
    case: dict[str, Any] = {
        "name": "web",
        "steps": [
            {"method": "POST", "path": "/login", "form": {"user": "ana"}},
            {"method": "GET", "path": "/me"},
        ],
    }
    if expect is not None:
        case["steps"][1]["expect"] = expect
    if db_check is not None:
        case["db_check"] = db_check
    parsed = parse_test_file(
        yaml.safe_dump(
            {"kind": "http", "database": "CREATE TABLE t (x);", "cases": [case]}
        )
    )
    assert isinstance(parsed, HttpTestFile)
    return parsed.cases[0]


def _response(
    status: int = 200, headers: dict[str, list[str]] | None = None, text: str = ""
) -> dict[str, Any]:
    return {"status": status, "headers": headers or {}, "text": text}


def _answer(
    second: dict[str, Any],
    *,
    db_rows: list[list[Any]] | None = None,
    db_error: str | None = None,
) -> str:
    # The first step (the login) answers 500: it expects nothing, so it never counts.
    return (
        json.dumps(
            {
                "responses": [_response(status=500, text="boom"), second],
                "db_rows": db_rows,
                "db_error": db_error,
                "truncated": False,
            }
        )
        + "\n"
    )


JSON_TYPE = {"Content-Type": ["application/json"]}


@pytest.mark.parametrize(
    ("expect", "response", "outcome"),
    [
        pytest.param({"status": 200}, _response(200), "passed", id="status"),
        pytest.param({"status": 201}, _response(200), "failed", id="other-status"),
        # json: parsed and compared as data, type-strict.
        pytest.param(
            {"json": {"a": 1, "b": [1, 2]}},
            _response(text='{"b": [1, 2], "a": 1}'),
            "passed",
            id="json-key-order-ignored",
        ),
        pytest.param(
            {"json": {"b": [1, 2]}},
            _response(text='{"b": [2, 1]}'),
            "failed",
            id="json-list-order-kept",
        ),
        pytest.param(
            {"json": {"ok": True}},
            _response(text='{"ok": 1}'),
            "failed",
            id="json-true-is-not-1",
        ),
        pytest.param(
            {"json": {"n": 1}},
            _response(text='{"n": 1.0}'),
            "failed",
            id="json-1-is-not-1.0",
        ),
        pytest.param(
            {"json": {"n": 1.5}},
            _response(text='{"n": 1.5}'),
            "passed",
            id="json-float",
        ),
        pytest.param(
            {"json": {"a": 1}},
            _response(text='{"a": 1, "b": 2}'),
            "failed",
            id="json-extra-key",
        ),
        pytest.param(
            {"json": None}, _response(text="null"), "passed", id="json-null-body"
        ),
        pytest.param(
            {"json": None}, _response(text=""), "failed", id="json-null-but-empty-body"
        ),
        pytest.param(
            {"json": {"a": 1}},
            _response(text="<p>a</p>"),
            "failed",
            id="body-is-not-json",
        ),
        pytest.param(
            {"json": "ana"}, _response(text='"ana"'), "passed", id="json-string"
        ),
        # text: by outputs_match (D23).
        pytest.param(
            {"text": "zdravo\n"},
            _response(text="zdravo  \r\n\n"),
            "passed",
            id="text-forgives-trailing-space",
        ),
        pytest.param(
            {"text": "zdravo"}, _response(text="Zdravo"), "failed", id="text-case"
        ),
        # headers: names case-insensitive, values exact, any of several values.
        pytest.param(
            {"headers": {"content-type": "application/json"}},
            _response(headers=JSON_TYPE),
            "passed",
            id="header-name-any-case",
        ),
        pytest.param(
            {"headers": {"Content-Type": "Application/JSON"}},
            _response(headers=JSON_TYPE),
            "failed",
            id="header-value-exact",
        ),
        pytest.param(
            {"headers": {"Set-Cookie": "b=2; Path=/"}},
            _response(headers={"Set-Cookie": ["a=1; Path=/", "b=2; Path=/"]}),
            "passed",
            id="header-one-of-several-values",
        ),
        pytest.param(
            {"headers": {"Location": "/me"}},
            _response(headers=JSON_TYPE),
            "failed",
            id="header-missing",
        ),
        pytest.param(
            {
                "status": 200,
                "json": {"a": 1},
                "headers": {"Content-Type": "application/json"},
            },
            _response(200, JSON_TYPE, '{"a": 1}'),
            "passed",
            id="all-at-once",
        ),
        pytest.param(
            {"status": 200, "json": {"a": 1}},
            _response(404, JSON_TYPE, '{"a": 1}'),
            "failed",
            id="one-of-several-wrong",
        ),
    ],
)
def test_a_web_step_is_judged_by_what_it_expects(
    expect: dict[str, Any], response: dict[str, Any], outcome: str
) -> None:
    result = judge_http(
        _web_case(expect), _run(output=_answer(response)), memory_limit_mb=LIMIT_MB
    )

    assert result.outcome == outcome


ROWS_CHECK = {"query": "SELECT x FROM t", "rows": [["ana", 1], ["maja", 2.5]]}


@pytest.mark.parametrize(
    ("db_rows", "db_error", "outcome"),
    [
        pytest.param([["ana", 1], ["maja", 2.5]], None, "passed", id="same-rows"),
        pytest.param([["maja", 2.5], ["ana", 1]], None, "failed", id="other-order"),
        pytest.param([["ana", 1]], None, "failed", id="a-row-missing"),
        pytest.param([["ana", 1.0], ["maja", 2.5]], None, "failed", id="1-is-not-1.0"),
        pytest.param([["ana", "1"], ["maja", 2.5]], None, "failed", id="1-is-not-text"),
        # The app dropped or renamed the table: the student's doing.
        pytest.param(None, "no such table: t", "failed", id="query-failed"),
        # Neither rows nor an error: not the harness's answer.
        pytest.param(None, None, "error", id="no-rows"),
    ],
)
def test_a_db_check_needs_the_rows_exactly_and_in_order(
    db_rows: list[list[Any]] | None, db_error: str | None, outcome: str
) -> None:
    case = _web_case({"status": 200}, db_check=ROWS_CHECK)
    output = _answer(_response(200), db_rows=db_rows, db_error=db_error)

    result = judge_http(case, _run(output=output), memory_limit_mb=LIMIT_MB)

    assert result.outcome == outcome


@pytest.mark.parametrize(
    ("expected_rows", "cut_rows"),
    [
        pytest.param([], [], id="no-row-fitted"),
        pytest.param([["ana"]], [["ana"]], id="a-prefix-fitted"),
    ],
)
def test_rows_cut_to_fit_the_output_limit_never_pass(
    expected_rows: list[list[Any]], cut_rows: list[list[Any]]
) -> None:
    # A huge body left room for none or some of the rows; the rows that fit may equal
    # what is expected while the database is wrong.
    case = _web_case(
        {"status": 200}, {"query": "SELECT x FROM t", "rows": expected_rows}
    )
    cut = json.loads(_answer(_response(200), db_rows=cut_rows))
    cut["truncated"] = True

    result = judge_http(case, _run(output=json.dumps(cut)), memory_limit_mb=LIMIT_MB)

    assert result.outcome == "failed"


@pytest.mark.parametrize(
    ("run", "outcome"),
    [
        # os._exit(0) in the student's code: no answer line at all.
        pytest.param(_run(output=""), "error", id="exit-0-without-answer"),
        pytest.param(_run(output="hello\n"), "error", id="not-the-answer"),
        pytest.param(
            _run(
                output=json.dumps(
                    {
                        "responses": [_response()],
                        "db_rows": None,
                        "db_error": None,
                        "truncated": False,
                    }
                )
            ),
            "error",
            id="too-few-responses",
        ),
        pytest.param(_run(output="", exit_code=1), "error", id="the-app-failed"),
        # Exit 2 and 3 can be faked by the student's code; the worker confirms 3 on the
        # host before blaming the test file (harness_blames_the_test_file).
        pytest.param(_run(output="", exit_code=3), "error", id="exit-3"),
        pytest.param(
            _run(output="", exit_code=None, killed_by="time"), "tle", id="time"
        ),
        pytest.param(
            _run(output="", exit_code=None, killed_by="output"), "ole", id="output"
        ),
        pytest.param(
            _run(output=_answer(_response()), peak_memory_kb=LIMIT_KB + 1),
            "correct_mle",
            id="right-but-over-memory",
        ),
        pytest.param(
            _run(output=_answer(_response(404)), peak_memory_kb=LIMIT_KB + 1),
            "failed",
            id="wrong-and-over-memory",
        ),
    ],
)
def test_a_web_case_that_did_not_answer_is_judged_like_any_program(
    run: RunResult, outcome: str
) -> None:
    result = judge_http(_web_case({"status": 200}), run, memory_limit_mb=LIMIT_MB)

    assert result.outcome == outcome


def test_an_exit_without_an_answer_says_so_and_keeps_the_answer_line() -> None:
    silent = judge_http(
        _web_case({"status": 200}), _run(output=""), memory_limit_mb=LIMIT_MB
    )
    answered = _answer(_response())
    passed = judge_http(
        _web_case({"status": 200}), _run(output=answered), memory_limit_mb=LIMIT_MB
    )

    assert silent.stderr_tail == NO_ANSWER_MESSAGE + "\n"
    # The answer line is stored as it came, so ticket 060 can show the responses.
    assert passed.output == answered
    assert passed.name == "web"


@pytest.mark.parametrize(
    ("actual", "expected", "same"),
    [
        ({"a": [1, {"b": None}]}, {"a": [1, {"b": None}]}, True),
        (True, 1, False),
        (1, True, False),
        (0, False, False),
        (1, 1.0, False),
        ("1", 1, False),
        ([1, 2], [2, 1], False),
        # Key order never matters, also inside lists; list order always does (his rule).
        ({"b": 2, "a": 1}, {"a": 1, "b": 2}, True),
        ([{"y": 2, "x": 1}], [{"x": 1, "y": 2}], True),
        ([{"x": 1}, {"x": 2}], [{"x": 2}, {"x": 1}], False),
        ({"a": 1}, {"a": 1, "b": 2}, False),
        ([], {}, False),
        (None, None, True),
    ],
)
def test_same_data_is_type_strict(actual: Any, expected: Any, same: bool) -> None:
    assert same_data(actual, expected) is same
