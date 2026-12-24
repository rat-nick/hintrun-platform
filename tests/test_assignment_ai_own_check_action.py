"""The "own_check" action (FR-117, ticket 179): a second solution from the text alone,
run next to the teacher's on inputs made from the text.

Most tests call the action with fake solutions behind the real `AiRunSandbox`, the fake
LLM recording every prompt. One goes through the worker and the database, and two run
real Python solutions in the real sandbox (`-m malicious`, needs Docker and the image).
"""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, cast

import psycopg
import pytest
from sandbox_helpers import REPO_CONFIG
from test_assignment_ai_runs import (
    new_assignment_without_check,
    run_of,
    run_round,
    teacher_of,
)
from test_assignment_ai_tests_action import Ran, Renews, item

from hintrun import worker
from hintrun.assignment_ai import job
from hintrun.assignment_ai.actions import ACTIONS
from hintrun.assignment_ai.own_check_action import (
    ReferenceDoesNotBuildError,
    SecondSolutionFailedError,
    run_own_check_action,
)
from hintrun.assignment_ai.own_check_prompt import OWN_CHECK_PROMPT_VERSION
from hintrun.assignment_ai.queue import RunRecorder, queue_ai_run
from hintrun.assignment_ai.tests_action import (
    NotStdinError,
    UnreadableAnswerError,
)
from hintrun.assignment_ai.tools import ActionTools, AiRunSandbox
from hintrun.config import Settings, load_settings
from hintrun.drafts.tools import DraftSandbox
from hintrun.fake_llm import FakeLLM
from hintrun.llm import LLMError, LLMResult, LLMTimeoutError
from hintrun.results import JudgeResult, Outcome
from hintrun.runner import STEP_MARGIN_S, RunRequest, RunResult
from hintrun.testcases import parse_stdin_test_file as parse_tests

TEACHER_MARKER = "TEACHER_CODE_ONLY_FOR_THE_CAUSE"
# The board's case: the teacher's solution skips the negative numbers, the text says
# "celih brojeva".
TEACHER = f"""\
n = int(input())
total = 0
for i in range(n):
    x = int(input())
    if x > 0:
        total += x
print(total)  # {TEACHER_MARKER}
"""
SECOND = """\
n = int(input())
print(sum(int(input()) for _ in range(n)))
"""
DESCRIPTION = (
    "Napiši program koji učitava listu celih brojeva i ispisuje njihov zbir.\n\n"
    "Ulaz: u prvom redu je broj n, koliko brojeva sledi. U svakom od sledećih n "
    "redova je po jedan ceo broj.\n\n"
    "Izlaz: jedan red sa zbirom tih n brojeva. Ako je n jednako 0, zbir je 0."
)
INPUT_SENTENCE = "U svakom od sledećih n redova je po jedan ceo broj."

# Ten inputs as the board's example: three with a negative number.
INPUTS = [
    "1\n5",
    "3\n1\n2\n3",
    "3\n-2\n5\n1",
    "0",
    "2\n1000000000\n1000000000",
    "5\n1\n1\n1\n1\n1",
    "3\n0\n0\n0",
    "2\n-4\n10",
    "1\n7",
    "2\n-1\n-1",
]


@pytest.fixture
def settings() -> Settings:
    return load_settings(REPO_CONFIG)


def request(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "Zbir brojeva",
        "description": DESCRIPTION,
        "language": "python",
        "time_limit_ms": 1000,
        "memory_limit_mb": 64,
        "reference_solution": TEACHER,
    }
    return base | changes


def result_of(text: str) -> LLMResult:
    return LLMResult(
        text=text, input_tokens=100, output_tokens=50, model="fake", latency_ms=1
    )


def inputs_answer(inputs: list[str] = INPUTS) -> LLMResult:
    items = [item(f"ulaz {k}", stdin) for k, stdin in enumerate(inputs, start=1)]
    return result_of(json.dumps({"tests": items}))


def second_answer(code: str = SECOND) -> LLMResult:
    return result_of(json.dumps({"readings": ["n može biti 0"], "code": code}))


def cause_answer(**changes: Any) -> LLMResult:
    base: dict[str, Any] = {
        "cause": "Vaše rešenje preskače negativne brojeve. Tekst kaže „celih "
        "brojeva”, pa se i negativni sabiraju.",
        "line": 5,
        "addition": "Sabiraju se samo pozitivni brojevi.",
        "addition_label": "samo pozitivni",
        "after": INPUT_SENTENCE,
    }
    return result_of(json.dumps(base | changes))


def numbers(stdin: str) -> list[int]:
    n, *rest = (int(line) for line in stdin.split())
    assert len(rest) == n
    return rest


def skips_negatives(stdin: str) -> Ran:
    return Ran(f"{sum(x for x in numbers(stdin) if x > 0)}\n")


def sums_all(stdin: str) -> Ran:
    return Ran(f"{sum(numbers(stdin))}\n")


class FakeSolutions:
    """Stands in for the sandbox: each code's behaviour says how it ends on an input."""

    def __init__(self, behaviours: dict[str, Callable[[str], Ran]]) -> None:
        self.behaviours = behaviours
        self.calls: list[tuple[str, list[str], int, int]] = []

    def __call__(
        self, *, code: str, cases_yaml: str, time_limit_ms: int, memory_limit_mb: int
    ) -> list[JudgeResult]:
        cases = parse_tests(cases_yaml).cases
        self.calls.append(
            (code, [case.input for case in cases], time_limit_ms, memory_limit_mb)
        )
        results = []
        for case in cases:
            assert case.expected_output == ""
            ran = self.behaviours[code](case.input)
            outcome = cast(Outcome, "failed" if ran.outcome == "ran" else ran.outcome)
            if ran.outcome == "ran" and ran.output == "":
                outcome = "passed"
            results.append(
                JudgeResult(
                    name=case.name,
                    outcome=outcome,
                    output=ran.output,
                    duration_ms=1,
                    stderr_tail=ran.stderr,
                )
            )
        return results

    def codes(self) -> list[str]:
        return [code for code, *_ in self.calls]


@dataclass
class Called:
    result: dict[str, Any]
    llm: FakeLLM
    solutions: FakeSolutions
    progress: list[dict[str, Any]]


def tools_for(
    settings: Settings, llm: FakeLLM, solutions: FakeSolutions
) -> tuple[ActionTools, list[dict[str, Any]]]:
    progress: list[dict[str, Any]] = []
    tools = ActionTools(
        llm=llm,
        sandbox=AiRunSandbox(
            settings,
            lambda language: DraftSandbox(run=solutions, image_differs=lambda: False),
            cast(RunRecorder, Renews()),
        ),
        progress=progress.append,
        settings=settings,
    )
    return tools, progress


def call(
    settings: Settings,
    answers: list[LLMResult | LLMError],
    second: Callable[[str], Ran] = sums_all,
    teacher: Callable[[str], Ran] = skips_negatives,
    **changes: Any,
) -> Called:
    llm = FakeLLM(answers)
    solutions = FakeSolutions({TEACHER: teacher, SECOND: second})
    tools, progress = tools_for(settings, llm, solutions)
    result = run_own_check_action(request(**changes), tools)
    return Called(result, llm, solutions, progress)


def disagreeing(settings: Settings, **cause: Any) -> Called:
    return call(settings, [inputs_answer(), second_answer(), cause_answer(**cause)])


def agreeing(settings: Settings) -> Called:
    return call(settings, [inputs_answer(), second_answer()], second=skips_negatives)


# --- the prompts ----------------------------------------------------------------------


def test_the_action_is_registered_as_own_check_with_its_prompt_version() -> None:
    assert ACTIONS["own_check"].run is run_own_check_action
    assert ACTIONS["own_check"].prompt_version == OWN_CHECK_PROMPT_VERSION
    assert OWN_CHECK_PROMPT_VERSION == "own-check-v1/tests-v1"


def test_the_inputs_and_the_second_solution_never_see_the_teachers_code(
    settings: Settings,
) -> None:
    called = disagreeing(settings)

    inputs, second, cause = called.llm.prompts
    for prompt in (inputs, second):
        whole = prompt.system + prompt.user
        assert TEACHER_MARKER not in whole
        assert "x > 0" not in whole
        assert "Zbir brojeva" in prompt.user
        assert DESCRIPTION in prompt.user
    # 175's proposer, asked for the configured count with edge cases.
    assert settings.assignment_ai.own_check_inputs == 10
    assert "exactly 10 new inputs" in inputs.system
    assert "include the edge cases" in inputs.system
    assert "Existing tests: none." in inputs.user
    # The second solution: its language, the class's conventions, the simplest direct
    # approach, at the configured temperature, above the hints' own.
    assert "in Python" in second.system
    assert "input()" in second.system
    assert "brute force" in second.system
    assert "simplest direct program" in second.system
    assert second.temperature == settings.assignment_ai.own_check_temperature
    assert second.temperature > cast(float, settings.llm.temperature)
    assert inputs.temperature is None
    assert cause.temperature is None


def test_the_cause_sees_the_text_the_numbered_teachers_code_and_the_differing_cases(
    settings: Settings,
) -> None:
    called = disagreeing(settings)

    cause = called.llm.prompts[2]
    assert DESCRIPTION in cause.user
    assert f"7 | print(total)  # {TEACHER_MARKER}" in cause.user
    assert "5 |     if x > 0:" in cause.user
    assert "differ on 3 of the inputs" in cause.user
    assert "Input 1:\n<<<\n3\n-2\n5\n1\n\n>>>" in cause.user
    assert "Teacher's solution printed:\n<<<\n6\n\n>>>" in cause.user
    assert "Second program printed:\n<<<\n4\n\n>>>" in cause.user
    # The second solution's code is never shown to the cause.
    assert "sum(int(input())" not in cause.user + cause.system
    assert "Dopuni tekst" in cause.system


# --- running and comparing ------------------------------------------------------------


def test_both_solutions_run_every_input_the_second_with_a_longer_time_limit(
    settings: Settings,
) -> None:
    called = call(
        settings,
        [inputs_answer(), second_answer(), cause_answer()],
        time_limit_ms=500,
        memory_limit_mb=32,
    )

    # The assignment's limits for the teacher's; the second solution gets
    # own_check_time_factor (10) times the time limit, the same memory limit.
    assert settings.assignment_ai.own_check_time_factor == 10
    limits = {TEACHER: (500, 32), SECOND: (5000, 32)}
    stdins = [f"{stdin}\n" for stdin in INPUTS]
    by_code: dict[str, list[str]] = {TEACHER: [], SECOND: []}
    for code, inputs, time_limit_ms, memory_limit_mb in called.solutions.calls:
        assert (time_limit_ms, memory_limit_mb) == limits[code]
        by_code[code].extend(inputs)
    assert by_code == {TEACHER: stdins, SECOND: stdins}
    # The teacher's first, before the second solution is even asked for.
    assert called.solutions.codes()[0] == TEACHER
    assert [p["stage"] for p in called.progress] == [
        "inputs",
        "reference",
        "solution",
        "running",
        "cause",
    ]


def test_the_second_solutions_time_limit_is_capped_at_what_the_sandbox_gives_a_case(
    settings: Settings,
) -> None:
    called = call(
        settings, [inputs_answer(), second_answer(), cause_answer()], time_limit_ms=3000
    )

    second_limits = {t for code, _, t, _ in called.solutions.calls if code == SECOND}
    assert second_limits == {settings.sandbox.timeout_s * 1000}


def test_the_runs_fit_the_sandboxs_deadline_for_all_cases(settings: Settings) -> None:
    called = call(
        settings,
        [inputs_answer(), second_answer(), cause_answer()],
        time_limit_ms=3000,
    )

    runs = called.solutions.calls
    assert len(runs) > 2
    for _, inputs, time_limit_ms, _ in runs:
        per_case_s = time_limit_ms / 1000 + STEP_MARGIN_S
        assert (
            len(inputs) == 1 or len(inputs) * per_case_s <= settings.sandbox.timeout_s
        )


def test_on_a_clear_text_they_agree_on_ten_of_ten_and_no_cause_is_asked(
    settings: Settings,
) -> None:
    # The fake LLM has no third answer: a cause call would fail the test.
    called = agreeing(settings)

    result = called.result
    assert (
        result["inputs"],
        result["compared"],
        result["agreed"],
        result["differing"],
        result["unsettled"],
    ) == (10, 10, 10, 0, 0)
    assert result["cases"] == []
    assert result["cause"] is None
    assert result["addition"] is None
    assert len(called.llm.prompts) == 2


def test_outputs_are_compared_as_judging_compares_them(settings: Settings) -> None:
    # Trailing spaces, \r\n and blank lines at the end are forgiven, as for a student.
    def loose(stdin: str) -> Ran:
        return Ran(skips_negatives(stdin).output.rstrip("\n") + "  \r\n\n")

    called = call(settings, [inputs_answer(), second_answer()], second=loose)

    assert called.result["agreed"] == 10


def test_a_disagreement_stores_counts_three_cases_the_cause_line_and_addition(
    settings: Settings,
) -> None:
    called = disagreeing(settings)

    result = called.result
    assert (result["inputs"], result["compared"], result["differing"]) == (10, 10, 3)
    assert result["agreed"] == 7
    assert result["cases"] == [
        {
            "input": "3\n-2\n5\n1\n",
            "teacher_output": "6\n",
            "teacher_reason": None,
            "second_output": "4\n",
        },
        {
            "input": "2\n-4\n10\n",
            "teacher_output": "10\n",
            "teacher_reason": None,
            "second_output": "6\n",
        },
        {
            "input": "2\n-1\n-1\n",
            "teacher_output": "0\n",
            "teacher_reason": None,
            "second_output": "-2\n",
        },
    ]
    assert result["cause"].startswith("Vaše rešenje preskače negativne brojeve.")
    assert result["line"] == 5
    assert result["addition"] == "Sabiraju se samo pozitivni brojevi."
    assert result["addition_label"] == "samo pozitivni"
    assert result["after"] == INPUT_SENTENCE
    assert result["insert_at"] == DESCRIPTION.index(INPUT_SENTENCE) + len(
        INPUT_SENTENCE
    )
    # The second solution is not stored for display.
    assert "sum(int(input())" not in json.dumps(result)


def test_at_most_three_differing_cases_are_kept(settings: Settings) -> None:
    def other(stdin: str) -> Ran:
        return Ran("drugo\n")

    called = call(
        settings, [inputs_answer(), second_answer(), cause_answer()], second=other
    )

    assert called.result["differing"] == 10
    assert len(called.result["cases"]) == 3
    assert "differ on 10 of the inputs. The first 3" in called.llm.prompts[2].user


def test_where_only_the_teachers_solution_crashes_the_two_differ(
    settings: Settings,
) -> None:
    def crashes_on_zero(stdin: str) -> Ran:
        if stdin.strip() == "0":
            return Ran(outcome="error", stderr="ZeroDivisionError: division by zero")
        return skips_negatives(stdin)

    called = call(
        settings,
        [inputs_answer(), second_answer(), cause_answer()],
        second=skips_negatives,
        teacher=crashes_on_zero,
    )

    assert (called.result["differing"], called.result["agreed"]) == (1, 9)
    [case] = called.result["cases"]
    assert (case["input"], case["teacher_reason"], case["second_output"]) == (
        "0\n",
        "crash",
        "0\n",
    )
    assert "(nothing: it crashed)\nZeroDivisionError" in called.llm.prompts[2].user


def test_a_long_traceback_keeps_its_last_line_in_the_cause_prompt(
    settings: Settings,
) -> None:
    frame = '  File "/sandbox/main.py", line 4, in <module>\n    x = total // n\n'
    traceback = (
        "Traceback (most recent call last):\n"
        + frame * 8
        + "ZeroDivisionError: integer division or modulo by zero"
    )
    assert len(traceback) > 300

    def crashes_on_zero(stdin: str) -> Ran:
        if stdin.strip() == "0":
            return Ran(outcome="error", stderr=traceback)
        return skips_negatives(stdin)

    called = call(
        settings,
        [inputs_answer(), second_answer(), cause_answer()],
        second=skips_negatives,
        teacher=crashes_on_zero,
    )

    user = called.llm.prompts[2].user
    assert "ZeroDivisionError: integer division or modulo by zero\n>>>" in user
    assert "(nothing: it crashed)\n…" in user


def test_where_only_the_second_solution_fails_nothing_is_claimed(
    settings: Settings,
) -> None:
    def times_out_on_zero(stdin: str) -> Ran:
        if stdin.strip() == "0":
            return Ran(outcome="tle")
        return skips_negatives(stdin)

    called = call(
        settings, [inputs_answer(), second_answer()], second=times_out_on_zero
    )

    result = called.result
    assert (result["inputs"], result["compared"]) == (10, 9)
    assert (result["agreed"], result["differing"], result["unsettled"]) == (9, 0, 1)


@pytest.mark.parametrize("failing", [6, 10])
def test_a_second_solution_failing_on_most_inputs_fails_the_check(
    settings: Settings, failing: int
) -> None:
    failing_inputs = {f"{stdin}\n" for stdin in INPUTS[:failing]}

    def mostly_crashes(stdin: str) -> Ran:
        if stdin in failing_inputs:
            return Ran(outcome="error")
        return sums_all(stdin)

    with pytest.raises(SecondSolutionFailedError):
        call(settings, [inputs_answer(), second_answer()], second=mostly_crashes)


def test_half_the_inputs_failing_is_not_most(settings: Settings) -> None:
    failing_inputs = {f"{stdin}\n" for stdin in INPUTS[:5]}

    def half_crashes(stdin: str) -> Ran:
        if stdin in failing_inputs:
            return Ran(outcome="error")
        return skips_negatives(stdin)

    called = call(settings, [inputs_answer(), second_answer()], second=half_crashes)

    assert (called.result["unsettled"], called.result["agreed"]) == (5, 5)


def test_a_second_solution_that_does_not_build_fails_the_check_after_one_run(
    settings: Settings,
) -> None:
    def does_not_build(stdin: str) -> Ran:
        return Ran(outcome="compile_error", stderr="SyntaxError")

    llm = FakeLLM([inputs_answer(), second_answer()])
    solutions = FakeSolutions({TEACHER: skips_negatives, SECOND: does_not_build})
    tools, _ = tools_for(settings, llm, solutions)
    with pytest.raises(SecondSolutionFailedError):
        run_own_check_action(request(time_limit_ms=3000), tools)
    called_runs = solutions.codes()
    assert called_runs.count(SECOND) == 1


def test_a_second_solution_the_sandbox_refuses_fails_the_check(
    settings: Settings,
) -> None:
    too_long = "#" * (settings.submissions.max_code_chars + 1)

    with pytest.raises(SecondSolutionFailedError):
        call(settings, [inputs_answer(), second_answer(too_long)])


def test_a_teachers_solution_that_does_not_build_ends_before_the_second_is_asked(
    settings: Settings,
) -> None:
    def does_not_build(stdin: str) -> Ran:
        return Ran(outcome="compile_error")

    llm = FakeLLM([inputs_answer()])
    solutions = FakeSolutions({TEACHER: does_not_build})
    tools, _ = tools_for(settings, llm, solutions)
    with pytest.raises(ReferenceDoesNotBuildError):
        run_own_check_action(request(), tools)
    assert len(llm.prompts) == 1


@pytest.mark.parametrize(
    "text",
    ["nije json", json.dumps({"readings": []}), json.dumps({"code": "   "})],
    ids=["not_json", "no_code", "blank_code"],
)
def test_an_unreadable_second_solution_fails_the_run(
    settings: Settings, text: str
) -> None:
    with pytest.raises(UnreadableAnswerError):
        call(settings, [inputs_answer(), result_of(text)])


def test_a_second_solution_in_a_code_fence_is_read(settings: Settings) -> None:
    fenced = result_of(
        "```json\n" + json.dumps({"readings": [], "code": SECOND}) + "\n```"
    )

    called = call(settings, [inputs_answer(), fenced, cause_answer()])

    assert called.result["differing"] == 3


def test_a_web_assignment_is_refused_before_any_call(settings: Settings) -> None:
    with pytest.raises(NotStdinError):
        call(settings, [], language="flask")


# --- the cause's answer ---------------------------------------------------------------


def test_a_failed_cause_call_keeps_the_disagreement_without_a_cause(
    settings: Settings,
) -> None:
    called = call(
        settings,
        [inputs_answer(), second_answer(), LLMTimeoutError("timeout")],
    )

    result = called.result
    assert (result["inputs"], result["differing"], len(result["cases"])) == (10, 3, 3)
    assert [result[k] for k in ("cause", "line", "addition", "insert_at")] == [None] * 4


def test_an_unreadable_cause_keeps_the_disagreement_without_a_cause(
    settings: Settings,
) -> None:
    called = call(settings, [inputs_answer(), second_answer(), result_of("nije json")])

    result = called.result
    assert (result["differing"], len(result["cases"])) == (3, 3)
    assert [result[k] for k in ("cause", "line", "addition", "insert_at")] == [None] * 4


@pytest.mark.parametrize("line", [0, 9, True, "5", None, 2.5])
def test_a_line_that_is_not_one_of_the_teachers_is_dropped(
    settings: Settings, line: Any
) -> None:
    called = disagreeing(settings, line=line)

    assert called.result["line"] is None
    assert called.result["cause"] is not None


def test_the_last_line_of_the_teachers_code_can_be_named(settings: Settings) -> None:
    # Line 8 is the empty line after the last line break, as the editor counts too.
    assert disagreeing(settings, line=8).result["line"] == 8


def test_an_addition_too_long_or_blank_is_dropped_with_its_label(
    settings: Settings,
) -> None:
    max_chars = settings.assignment_ai.clarity_addition_max_chars
    for addition in ["x" * (max_chars + 1), "   ", None]:
        result = disagreeing(settings, addition=addition).result
        assert (result["addition"], result["addition_label"]) == (None, None)
        assert result["insert_at"] is None


def test_without_a_label_the_addition_is_the_label_cut(settings: Settings) -> None:
    addition = "Brojevi su pozitivni. " * 5

    result = disagreeing(settings, addition=addition, addition_label=None).result

    assert result["addition_label"].startswith("Brojevi su pozitivni.")
    assert len(result["addition_label"]) <= 60
    assert result["addition_label"].endswith("…")


def test_an_after_not_in_the_text_puts_the_addition_at_the_end(
    settings: Settings,
) -> None:
    result = disagreeing(settings, after="reči kojih nema").result

    assert (result["after"], result["insert_at"]) == (None, None)
    assert result["addition"] == "Sabiraju se samo pozitivni brojevi."


# --- through the worker ---------------------------------------------------------------


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    connection = psycopg.connect(db_url)
    try:
        yield connection
    finally:
        connection.rollback()
        connection.execute("TRUNCATE teachers, students CASCADE")
        connection.commit()
        connection.close()


@pytest.fixture(autouse=True)
def not_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hand-back marks the process as stopping; each test starts with a fresh one."""
    import threading

    monkeypatch.setattr(job, "_STOPPING", threading.Event())


def by_code_sandbox(
    settings: object, image: str, run: RunRequest, ready: object = None
) -> list[RunResult]:
    """run_submission for the two solutions: each behaves as its fake does."""
    behaviour = {TEACHER: skips_negatives, SECOND: sums_all}[run.code]
    return [
        RunResult(
            name=case.name,
            output=behaviour(case.input).output,
            stderr_tail="",
            exit_code=0,
            duration_ms=1,
            killed_by=None,
        )
        for case in run.cases
    ]


def queue_own_check(
    conn: psycopg.Connection, settings: Settings, **changes: Any
) -> int:
    run_id = queue_ai_run(
        conn,
        new_assignment_without_check(conn),
        teacher_of(conn),
        "own_check",
        request(**changes),
        settings=settings,
    )
    conn.commit()
    return run_id


def test_a_queued_own_check_stores_its_result_cost_and_prompt_version(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "run_submission", by_code_sandbox)
    run_id = queue_own_check(conn, settings)
    llm = FakeLLM([inputs_answer(), second_answer(), cause_answer()])

    run_round(conn, settings, llm)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.prompt_version) == ("done", OWN_CHECK_PROMPT_VERSION)
    assert stored.result is not None
    assert (stored.result["differing"], stored.result["line"]) == (3, 5)
    assert (stored.input_tokens, stored.output_tokens) == (300, 150)
    assert stored.cost > 0


def test_a_failed_second_solution_ends_the_run_failed_with_its_reason(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crashing_second(
        settings: object, image: str, run: RunRequest, ready: object = None
    ) -> list[RunResult]:
        if run.code == SECOND:
            return [
                RunResult(
                    name=case.name,
                    output="",
                    stderr_tail="ValueError",
                    exit_code=1,
                    duration_ms=1,
                    killed_by=None,
                )
                for case in run.cases
            ]
        return by_code_sandbox(settings, image, run, ready)

    monkeypatch.setattr(worker, "run_submission", crashing_second)
    run_id = queue_own_check(conn, settings)

    run_round(conn, settings, FakeLLM([inputs_answer(), second_answer()]))

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "SecondSolutionFailedError")
    assert stored.result is None


# --- the real sandbox -----------------------------------------------------------------


def real_settings(settings: Settings, owner_label: str) -> Settings:
    sandbox = settings.sandbox.model_copy(update={"owner_label": owner_label})
    return settings.model_copy(update={"sandbox": sandbox})


@pytest.mark.malicious
def test_the_real_sandbox_shows_the_negative_numbers_disagreement(
    conn: psycopg.Connection, settings: Settings, sandbox_owner_label: str
) -> None:
    real = real_settings(settings, sandbox_owner_label)
    run_id = queue_own_check(conn, real)
    llm = FakeLLM([inputs_answer(), second_answer(), cause_answer()])

    run_round(conn, real, llm)

    stored = run_of(conn, run_id)
    assert stored.status == "done", stored.reason
    assert stored.result is not None
    assert (stored.result["inputs"], stored.result["differing"]) == (10, 3)
    assert stored.result["cases"][0]["teacher_output"] == "6\n"
    assert stored.result["cases"][0]["second_output"] == "4\n"


CRASHING_SECOND = """\
n = int(input())
values = [int(input()) for _ in range(n)]
print(sum(values) // (n - 1))
"""


@pytest.mark.malicious
def test_the_real_sandbox_fails_a_second_solution_that_crashes_on_most_inputs(
    conn: psycopg.Connection, settings: Settings, sandbox_owner_label: str
) -> None:
    real = real_settings(settings, sandbox_owner_label)
    # Crashes on n = 1 and on input that is not one number per line.
    inputs = ["1\n5", "1\n7", "1\n-3", "3\n1 2 3", "2\n1 2", "2\n4\n6"]
    run_id = queue_own_check(conn, real)
    llm = FakeLLM([inputs_answer(inputs), second_answer(CRASHING_SECOND)])

    run_round(conn, real, llm)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "SecondSolutionFailedError")
