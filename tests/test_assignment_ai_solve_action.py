"""The "solve" action (FR-120, ticket 189): one reference solution from the title and
text, run on the example from step 2, asked for again once when it fails.

Most tests call the action with fake programs behind the real `AiRunSandbox`, the fake
LLM recording every prompt. Two go through the worker and the database, and two run
real Python programs in the real sandbox (`-m malicious`, needs Docker and the image).
"""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

import psycopg
import pytest
from pydantic import ValidationError
from sandbox_helpers import REPO_CONFIG
from test_assignment_ai_runs import (
    new_assignment_without_check,
    run_of,
    run_round,
    teacher_of,
)
from test_assignment_ai_tests_action import Ran, Renews

from hintrun import worker
from hintrun.assignment_ai import job
from hintrun.assignment_ai.actions import ACTIONS
from hintrun.assignment_ai.own_check_action import NoLanguageNotesError
from hintrun.assignment_ai.queue import RunRecorder, queue_ai_run
from hintrun.assignment_ai.solve_action import (
    OUTCOMES,
    SolutionRefusedError,
    SolveRequestRefusedError,
    run_solve_action,
    solve_request,
)
from hintrun.assignment_ai.solve_prompt import SOLVE_PROMPT_VERSION, SolveRequest
from hintrun.assignment_ai.tests_action import NotStdinError, UnreadableAnswerError
from hintrun.assignment_ai.tools import ActionTools, AiRunSandbox
from hintrun.config import Settings, load_settings
from hintrun.drafts.prompts import LANGUAGE_NOTES, LanguageNotes
from hintrun.drafts.tools import DraftSandbox
from hintrun.fake_llm import FakeLLM
from hintrun.judging import outputs_match
from hintrun.llm import LLMError, LLMResult, LLMTimeoutError
from hintrun.results import JudgeResult, Outcome
from hintrun.runner import RunRequest, RunResult
from hintrun.testcases import parse_stdin_test_file as parse_tests

DESCRIPTION = (
    "Napiši program koji učitava listu celih brojeva i ispisuje njihov zbir.\n\n"
    "Ulaz: u prvom redu je broj n, koliko brojeva sledi. U svakom od sledećih n "
    "redova je po jedan ceo broj.\n\n"
    "Izlaz: jedan red sa zbirom tih n brojeva."
)
EXAMPLE_INPUT = "3\n1\n-2\n5\n"
EXAMPLE_OUTPUT = "4\n"

RIGHT = """\
n = int(input())
total = 0
for _ in range(n):
    total += int(input())
print(total)
"""
# Skips the negative numbers: prints 6 on the example.
WRONG = """\
n = int(input())
values = [int(input()) for _ in range(n)]
print(sum(v for v in values if v > 0))
"""
BROKEN = "int main( {\n"
CRASHING = "print(1 // 0)\n"
SLOW = "while True: pass\n"
GREEDY = "x = [0] * 10**9\n"
LOUD = "print('x' * 10**9)\n"
# What the teacher's own solution would hold; it must never reach a prompt.
TEACHER_MARKER = "TEACHER_SOLUTION_NEVER_IN_A_PROMPT"


def numbers(stdin: str) -> list[int]:
    n, *rest = (int(line) for line in stdin.split())
    assert len(rest) == n
    return rest


BEHAVIOURS: dict[str, Callable[[str], Ran]] = {
    RIGHT: lambda stdin: Ran(f"{sum(numbers(stdin))}\n"),
    WRONG: lambda stdin: Ran(f"{sum(x for x in numbers(stdin) if x > 0)}\n"),
    BROKEN: lambda stdin: Ran(outcome="compile_error", stderr="error: expected ')'"),
    CRASHING: lambda stdin: Ran(outcome="error", stderr="ZeroDivisionError"),
    SLOW: lambda stdin: Ran(outcome="tle"),
    GREEDY: lambda stdin: Ran(outcome="mle"),
    LOUD: lambda stdin: Ran(outcome="ole"),
}


# Does not parse: Python says so before any line runs, whatever the input.
UNPARSABLE = "n = int(input()\nprint(n)\n"
PARSE_ERROR = (
    'Traceback (most recent call last):\n  File "/sandbox/solution.py", line 1\n'
    "    n = int(input()\n           ^\nSyntaxError: '(' was never closed\n"
)
EOF_ERROR = (
    'Traceback (most recent call last):\n  File "/sandbox/solution.py", line 1\n'
    "EOFError: EOF when reading a line\n"
)


def on_empty_input(code: str) -> Ran:
    """How a program ends on the empty input of the run without an example."""
    if code == BROKEN:
        return Ran(outcome="compile_error", stderr="error: expected ')'")
    if code == UNPARSABLE:
        return Ran(outcome="error", stderr=PARSE_ERROR)
    return Ran(outcome="error", stderr=EOF_ERROR)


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
        "example": {"input": EXAMPLE_INPUT, "output": EXAMPLE_OUTPUT},
    }
    return base | changes


def result_of(text: str) -> LLMResult:
    return LLMResult(
        text=text, input_tokens=400, output_tokens=150, model="fake", latency_ms=1
    )


def answer(code: str) -> LLMResult:
    return result_of(json.dumps({"code": code}))


class FakePrograms:
    """Stands in for the sandbox: each code's behaviour says how it ends on an input,
    and a normal end is judged against the case's expected output as the worker
    judges it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str], int, int]] = []

    def sandbox_for(self, language: str) -> DraftSandbox:
        def run(
            *, code: str, cases_yaml: str, time_limit_ms: int, memory_limit_mb: int
        ) -> list[JudgeResult]:
            cases = parse_tests(cases_yaml).cases
            self.calls.append(
                (
                    language,
                    code,
                    [case.input for case in cases],
                    time_limit_ms,
                    memory_limit_mb,
                )
            )
            return [
                self._judged(code, case.name, case.input, case.expected_output)
                for case in cases
            ]

        return DraftSandbox(run=run, image_differs=lambda: False)

    @staticmethod
    def _judged(code: str, name: str, stdin: str, expected: str) -> JudgeResult:
        ran = BEHAVIOURS[code](stdin) if stdin.strip() else on_empty_input(code)
        outcome = ran.outcome
        if outcome == "ran":
            outcome = "passed" if outputs_match(ran.output, expected) else "failed"
        return JudgeResult(
            name=name,
            outcome=cast(Outcome, outcome),
            output=ran.output,
            duration_ms=1,
            stderr_tail=ran.stderr,
        )


@dataclass
class Called:
    result: dict[str, Any]
    llm: FakeLLM
    programs: FakePrograms
    progress: list[dict[str, Any]]

    def users(self) -> list[str]:
        return [prompt.user for prompt in self.llm.prompts]


def tools_for(
    settings: Settings, llm: FakeLLM, programs: FakePrograms
) -> tuple[ActionTools, list[dict[str, Any]]]:
    progress: list[dict[str, Any]] = []
    tools = ActionTools(
        llm=llm,
        sandbox=AiRunSandbox(
            settings, programs.sandbox_for, cast(RunRecorder, Renews())
        ),
        progress=progress.append,
        settings=settings,
    )
    return tools, progress


def call(
    settings: Settings, answers: list[LLMResult | LLMError], **changes: Any
) -> Called:
    llm = FakeLLM(answers)
    programs = FakePrograms()
    tools, progress = tools_for(settings, llm, programs)
    result = run_solve_action(request(**changes), tools)
    return Called(result, llm, programs, progress)


def failing_call(
    settings: Settings, answers: list[LLMResult | LLMError], error: type[Exception]
) -> FakeLLM:
    llm = FakeLLM(answers)
    tools, _ = tools_for(settings, llm, FakePrograms())
    with pytest.raises(error):
        run_solve_action(request(), tools)
    return llm


# --- the request and the prompt -------------------------------------------------------


def test_the_action_is_registered_as_solve_with_its_prompt_version() -> None:
    assert ACTIONS["solve"].run is run_solve_action
    assert ACTIONS["solve"].prompt_version == SOLVE_PROMPT_VERSION == "solve-v1"


def test_the_prompt_holds_the_title_text_example_and_limits_and_no_solution(
    settings: Settings,
) -> None:
    called = call(settings, [answer(RIGHT)])

    (prompt,) = called.llm.prompts
    assert "Title: Zbir brojeva" in prompt.user
    assert DESCRIPTION in prompt.user
    assert f"Input:\n<<<\n{EXAMPLE_INPUT}\n>>>" in prompt.user
    assert f"Output:\n<<<\n{EXAMPLE_OUTPUT}\n>>>" in prompt.user
    assert "1000 ms of time and 64 MB of memory" in prompt.user
    whole = prompt.system + prompt.user
    assert "reference_solution" not in whole
    assert TEACHER_MARKER not in whole
    assert prompt.temperature == settings.assignment_ai.solve_temperature


@pytest.mark.parametrize("extra", ["reference_solution", "tests", "student_id"])
def test_a_request_with_a_solution_or_anything_else_is_refused(
    settings: Settings, extra: str
) -> None:
    with pytest.raises(ValidationError):
        SolveRequest.model_validate(request(**{extra: TEACHER_MARKER}))
    llm = FakeLLM([])
    tools, _ = tools_for(settings, llm, FakePrograms())
    with pytest.raises(ValidationError):
        run_solve_action(request(**{extra: TEACHER_MARKER}), tools)
    assert llm.prompts == []


def test_the_prompt_asks_for_a_clear_teachers_solution(settings: Settings) -> None:
    system = call(settings, [answer(RIGHT)]).llm.prompts[0].system

    assert "the solution a good teacher would write" in system
    assert "clear: the plain method a student of this class can follow" in system
    assert '"code": the whole program' in system
    assert "simplest direct" not in system


def test_the_request_is_built_from_the_assignment_with_its_example(
    settings: Settings,
) -> None:
    built = solve_request(
        settings,
        title="Zbir brojeva",
        description=DESCRIPTION,
        language="python",
        time_limit_ms=1000,
        memory_limit_mb=64,
        example=(EXAMPLE_INPUT, EXAMPLE_OUTPUT),
    )
    assert built == request()
    without = solve_request(
        settings,
        title="Zbir brojeva",
        description=DESCRIPTION,
        language="python",
        time_limit_ms=1000,
        memory_limit_mb=64,
        example=None,
    )
    assert without["example"] is None


@pytest.mark.parametrize("description", ["", " \n "])
def test_a_blank_text_is_refused(settings: Settings, description: str) -> None:
    with pytest.raises(ValidationError):
        SolveRequest.model_validate(request(description=description))


# --- the languages --------------------------------------------------------------------


@pytest.mark.parametrize("language", ["python", "c", "cpp", "nasm"])
def test_every_stdin_language_gets_its_own_notes_and_sandbox(
    settings: Settings, language: str
) -> None:
    called = call(settings, [answer(RIGHT)], language=language)

    notes = LANGUAGE_NOTES[language]
    assert isinstance(notes, LanguageNotes)
    system = called.llm.prompts[0].system
    assert f"in {settings.languages[language].label}, from its title" in system
    assert notes.conventions in system
    assert notes.example in system
    assert [call[0] for call in called.programs.calls] == [language]
    assert called.result["outcome"] == "passed"


def test_every_stdin_profile_has_notes(settings: Settings) -> None:
    stdin = [k for k, p in settings.languages.items() if p.test_kind == "stdin"]
    assert sorted(stdin) == ["c", "cpp", "nasm", "python"]
    for language in stdin:
        assert isinstance(LANGUAGE_NOTES.get(language), LanguageNotes)


def test_a_web_assignment_is_refused_before_any_call(settings: Settings) -> None:
    llm = FakeLLM([])
    tools, _ = tools_for(settings, llm, FakePrograms())
    with pytest.raises(NotStdinError):
        run_solve_action(request(language="flask"), tools)
    assert llm.prompts == []


def test_a_web_assignment_is_refused_before_queueing(settings: Settings) -> None:
    with pytest.raises(NotStdinError):
        solve_request(
            settings,
            title="Prijava",
            description="Napravi stranicu za prijavu.",
            language="flask",
            time_limit_ms=1000,
            memory_limit_mb=64,
            example=None,
        )


def test_a_stdin_language_without_notes_is_refused_before_queueing(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delitem(LANGUAGE_NOTES, "c")
    with pytest.raises(NoLanguageNotesError):
        solve_request(
            settings,
            title="Zbir",
            description=DESCRIPTION,
            language="c",
            time_limit_ms=1000,
            memory_limit_mb=64,
            example=None,
        )


# --- the outcomes ---------------------------------------------------------------------


def test_a_solution_that_passes_the_example_is_returned_after_one_run(
    settings: Settings,
) -> None:
    called = call(settings, [answer(RIGHT)])

    assert called.result == {
        "code": RIGHT,
        "outcome": "passed",
        "input": EXAMPLE_INPUT,
        "expected": EXAMPLE_OUTPUT,
        "output": None,
        "detail": None,
        "attempts": 1,
    }
    assert called.programs.calls == [("python", RIGHT, [EXAMPLE_INPUT], 1000, 64)]
    assert called.progress == [
        {"stage": "solution", "attempt": 1},
        {"stage": "running", "attempt": 1},
    ]


def test_a_wrong_solution_is_asked_again_once_with_both_outputs(
    settings: Settings,
) -> None:
    called = call(settings, [answer(WRONG), answer(RIGHT)])

    assert (called.result["outcome"], called.result["attempts"]) == ("passed", 2)
    assert called.result["code"] == RIGHT
    first, second = called.users()
    assert "previous program" not in first
    assert f"Your previous program:\n<<<\n{WRONG}>>>" in second
    assert "On the example it printed:\n<<<\n6\n\n>>>\ninstead of:\n<<<\n4\n" in second
    assert second.startswith(first)


def test_a_second_wrong_solution_is_returned_with_both_outputs(
    settings: Settings,
) -> None:
    called = call(settings, [answer(CRASHING), answer(WRONG)])

    assert called.result == {
        "code": WRONG,
        "outcome": "wrong",
        "input": EXAMPLE_INPUT,
        "expected": EXAMPLE_OUTPUT,
        "output": "6\n",
        "detail": None,
        "attempts": 2,
    }


@pytest.mark.parametrize(
    ("code", "outcome", "said", "detail"),
    [
        (
            BROKEN,
            "compile_error",
            "It did not build:\n<<<\nerror: expected ')'",
            "error: expected ')'",
        ),
        (
            CRASHING,
            "crash",
            "On the example it crashed:\n<<<\nZeroDivisionError",
            "ZeroDivisionError",
        ),
        (SLOW, "timeout", "went over the time limit of 1000 ms", None),
        (GREEDY, "memory", "went over the memory limit of 64 MB", None),
        (LOUD, "output_limit", "printed more than the output limit", None),
    ],
)
def test_a_failing_solution_is_asked_again_and_the_second_is_returned_either_way(
    settings: Settings, code: str, outcome: str, said: str, detail: str | None
) -> None:
    called = call(settings, [answer(code), answer(code)])

    assert outcome in OUTCOMES
    assert called.result["outcome"] == outcome
    assert (called.result["code"], called.result["attempts"]) == (code, 2)
    assert called.result["detail"] == detail
    assert called.result["output"] is None
    assert said in called.users()[1]
    assert len(called.programs.calls) == 2


def test_a_failing_then_passing_solution_ends_passed(settings: Settings) -> None:
    called = call(settings, [answer(CRASHING), answer(RIGHT)])

    assert (called.result["outcome"], called.result["code"]) == ("passed", RIGHT)
    assert called.progress[-1] == {"stage": "running", "attempt": 2}


def test_a_long_output_is_cut_in_the_result(settings: Settings) -> None:
    long_output = "x" * (settings.submissions.result_output_max_chars + 50)
    BEHAVIOURS["LONG\n"] = lambda stdin: Ran(long_output)
    try:
        called = call(settings, [answer("LONG\n"), answer("LONG\n")])
    finally:
        del BEHAVIOURS["LONG\n"]

    assert called.result["outcome"] == "wrong"
    assert len(called.result["output"]) == settings.submissions.result_output_max_chars


# --- without an example ---------------------------------------------------------------


def test_without_an_example_it_runs_once_on_empty_input_to_learn_it_builds(
    settings: Settings,
) -> None:
    called = call(settings, [answer(RIGHT)], example=None)

    assert called.result == {
        "code": RIGHT,
        "outcome": "no_example",
        "input": None,
        "expected": None,
        "output": None,
        "detail": None,
        "attempts": 1,
    }
    assert called.programs.calls == [("python", RIGHT, [""], 1000, 64)]
    assert "The example" not in called.users()[0]


def test_without_an_example_a_build_failure_is_asked_again(settings: Settings) -> None:
    called = call(settings, [answer(BROKEN), answer(RIGHT)], example=None)

    assert (called.result["outcome"], called.result["attempts"]) == ("no_example", 2)
    assert "It did not build" in called.users()[1]


@pytest.mark.parametrize(
    "error",
    [
        "SyntaxError: invalid syntax",
        "IndentationError: unexpected indent",
        "TabError: inconsistent use of tabs and spaces in indentation",
    ],
)
def test_without_an_example_python_that_does_not_parse_is_a_build_failure(
    settings: Settings, error: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stderr = PARSE_ERROR.replace("SyntaxError: '(' was never closed", error)
    monkeypatch.setitem(globals(), "PARSE_ERROR", stderr)

    called = call(settings, [answer(UNPARSABLE), answer(UNPARSABLE)], example=None)

    assert (called.result["outcome"], called.result["attempts"]) == (
        "compile_error",
        2,
    )
    assert called.result["detail"].endswith(error)
    assert "It did not build:\n<<<\n" in called.users()[1]
    assert error in called.users()[1]


def test_without_an_example_a_runtime_error_is_not_a_build_failure(
    settings: Settings,
) -> None:
    """EOFError on empty input says nothing: the program parsed."""
    called = call(settings, [answer(RIGHT)], example=None)

    assert (called.result["outcome"], called.result["attempts"]) == ("no_example", 1)


def test_without_an_example_unparsable_python_is_asked_again(
    settings: Settings,
) -> None:
    called = call(settings, [answer(UNPARSABLE), answer(RIGHT)], example=None)

    assert (called.result["outcome"], called.result["code"]) == ("no_example", RIGHT)
    assert called.result["attempts"] == 2


def test_without_an_example_a_traceback_of_a_native_profile_is_not_read(
    settings: Settings,
) -> None:
    """Only a profile whose errors are Python tracebacks is read for a parse error."""
    called = call(settings, [answer(UNPARSABLE)], example=None, language="c")

    assert (called.result["outcome"], called.result["attempts"]) == ("no_example", 1)


def test_the_example_is_given_whole_however_long(settings: Settings) -> None:
    from hintrun.assignment_ai.solve_prompt import SHOWN_CHARS_IN_PROMPT

    long_input = "1\n" * (SHOWN_CHARS_IN_PROMPT // 2 + 50)
    count = long_input.count("\n")
    example = {"input": f"{count}\n{long_input}", "output": f"{count}\n"}
    called = call(settings, [answer(RIGHT)], example=example)

    assert len(example["input"]) > SHOWN_CHARS_IN_PROMPT
    user = called.users()[0]
    assert f"Input:\n<<<\n{example['input']}\n>>>" in user
    assert "…" not in user


# --- unreadable and refused answers ---------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        json.dumps({"program": RIGHT}),
        json.dumps({"code": "  \n"}),
        json.dumps({"code": 5}),
        json.dumps({"code": "print(1)\x00"}),
    ],
    ids=["text", "no_code", "blank", "number", "nul"],
)
def test_an_unreadable_answer_is_asked_again_once(
    settings: Settings, text: str
) -> None:
    called = call(settings, [result_of(text), answer(RIGHT)])

    assert (called.result["outcome"], called.result["attempts"]) == ("passed", 2)
    assert "was not the JSON object asked for" in called.users()[1]
    assert len(called.programs.calls) == 1


@pytest.mark.parametrize(
    "failure", [LLMTimeoutError("slow"), LLMError("down")], ids=["timeout", "provider"]
)
def test_a_failed_retry_call_returns_the_program_that_ran(
    settings: Settings, failure: LLMError
) -> None:
    called = call(settings, [answer(WRONG), failure])

    assert (called.result["code"], called.result["outcome"]) == (WRONG, "wrong")
    assert called.result["attempts"] == 1
    assert len(called.llm.prompts) == 2


def test_a_failed_call_before_any_program_ran_fails_the_run(
    settings: Settings,
) -> None:
    llm = FakeLLM([result_of("not json"), LLMTimeoutError("slow")])
    tools, _ = tools_for(settings, llm, FakePrograms())
    with pytest.raises(LLMTimeoutError):
        run_solve_action(request(), tools)


def test_two_unreadable_answers_fail_the_run(settings: Settings) -> None:
    llm = failing_call(
        settings, [result_of("no"), result_of("still no")], UnreadableAnswerError
    )
    assert len(llm.prompts) == 2


def test_a_fenced_program_in_the_json_is_read(settings: Settings) -> None:
    called = call(settings, [answer(f"```python\n{RIGHT}```")])

    assert (called.result["code"], called.result["outcome"]) == (RIGHT, "passed")


def test_a_program_the_sandbox_refuses_is_asked_again_with_why(
    settings: Settings,
) -> None:
    too_long = "#" * (settings.submissions.max_code_chars + 1)
    called = call(settings, [answer(too_long), answer(RIGHT)])

    assert (called.result["outcome"], called.result["attempts"]) == ("passed", 2)
    limit = settings.submissions.max_code_chars
    assert f"it is longer than {limit} characters" in called.users()[1]
    assert too_long not in called.users()[1]


def test_two_refused_programs_fail_the_run(settings: Settings) -> None:
    too_long = "#" * (settings.submissions.max_code_chars + 1)
    failing_call(settings, [answer(too_long), answer(too_long)], SolutionRefusedError)


@pytest.mark.parametrize(
    "second",
    [result_of("not json"), answer("#" * 10**6)],
    ids=["unreadable", "too_long"],
)
def test_a_program_that_ran_is_returned_when_the_second_answer_is_unusable(
    settings: Settings, second: LLMResult
) -> None:
    called = call(settings, [answer(WRONG), second])

    assert (called.result["code"], called.result["outcome"]) == (WRONG, "wrong")
    assert (called.result["output"], called.result["attempts"]) == ("6\n", 2)
    assert len(called.programs.calls) == 1


# --- a request no program could run on ------------------------------------------------


UNRUNNABLE = [
    ({"time_limit_ms": 60_000}, "time"),
    ({"memory_limit_mb": 1}, "memory"),
    ({"example": {"input": "1\n" * 600, "output": "1\n"}}, "input_too_long"),
    ({"example": {"input": "1\n", "output": "1\n" * 600}}, "expected_too_long"),
    ({"example": {"input": "1\x00\n", "output": "1\n"}}, "example_unstorable"),
]


@pytest.mark.parametrize(("changes", "problem"), UNRUNNABLE)
def test_limits_or_an_example_the_sandbox_refuses_fail_before_any_call(
    settings: Settings, changes: dict[str, Any], problem: str
) -> None:
    llm = FakeLLM([])
    tools, _ = tools_for(settings, llm, FakePrograms())
    with pytest.raises(SolveRequestRefusedError) as refused:
        run_solve_action(request(**changes), tools)
    assert any(problem in code for code in refused.value.problems)
    assert llm.prompts == []


@pytest.mark.parametrize(("changes", "problem"), UNRUNNABLE)
def test_limits_or_an_example_the_sandbox_refuses_are_refused_before_queueing(
    settings: Settings, changes: dict[str, Any], problem: str
) -> None:
    fields = request(**changes)
    example = fields.pop("example")
    with pytest.raises(SolveRequestRefusedError):
        solve_request(settings, **fields, example=(example["input"], example["output"]))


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
    """run_submission for the fake programs: RIGHT and WRONG print their sums."""
    return [
        RunResult(
            name=case.name,
            output=BEHAVIOURS[run.code](case.input).output,
            stderr_tail="",
            exit_code=0,
            duration_ms=1,
            killed_by=None,
        )
        for case in run.cases
    ]


def queue_solve(conn: psycopg.Connection, settings: Settings, **changes: Any) -> int:
    run_id = queue_ai_run(
        conn,
        new_assignment_without_check(conn),
        teacher_of(conn),
        "solve",
        request(**changes),
        settings=settings,
    )
    conn.commit()
    return run_id


def test_a_queued_solve_run_stores_its_solution_cost_and_prompt_version(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "run_submission", by_code_sandbox)
    run_id = queue_solve(conn, settings)

    run_round(conn, settings, FakeLLM([answer(WRONG), answer(RIGHT)]))

    stored = run_of(conn, run_id)
    assert (stored.status, stored.prompt_version) == ("done", SOLVE_PROMPT_VERSION)
    assert stored.result is not None
    assert (stored.result["code"], stored.result["outcome"]) == (RIGHT, "passed")
    assert (stored.input_tokens, stored.output_tokens) == (800, 300)
    assert stored.cost > 0


def test_the_second_ask_counts_against_the_assignments_ai_budget(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-115: the first call spends the assignment's whole budget, so the second ask
    is never made and the run ends `budget`."""
    monkeypatch.setattr(worker, "run_submission", by_code_sandbox)
    tiny = settings.model_copy(
        update={
            "assignment_ai": settings.assignment_ai.model_copy(
                update={"max_cost": Decimal("0.0000001")}
            )
        }
    )
    run_id = queue_solve(conn, tiny)
    llm = FakeLLM([answer(WRONG), answer(RIGHT)])

    run_round(conn, tiny, llm)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.prompt_version) == ("done", SOLVE_PROMPT_VERSION)
    assert stored.result is not None
    assert (stored.result["code"], stored.result["outcome"]) == (WRONG, "wrong")
    assert stored.result["attempts"] == 1
    assert len(llm.prompts) == 1
    assert stored.cost > 0


def test_a_spent_budget_before_any_program_ran_fails_the_run(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "run_submission", by_code_sandbox)
    tiny = settings.model_copy(
        update={
            "assignment_ai": settings.assignment_ai.model_copy(
                update={"max_cost": Decimal("0.0000001")}
            )
        }
    )
    run_id = queue_solve(conn, tiny)
    llm = FakeLLM([result_of("not json"), answer(RIGHT)])

    run_round(conn, tiny, llm)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "budget")
    assert len(llm.prompts) == 1


# --- the real sandbox -----------------------------------------------------------------


def real_settings(settings: Settings, owner_label: str) -> Settings:
    sandbox = settings.sandbox.model_copy(update={"owner_label": owner_label})
    return settings.model_copy(update={"sandbox": sandbox})


@pytest.mark.malicious
def test_the_real_sandbox_runs_a_python_solution_on_the_example(
    conn: psycopg.Connection, settings: Settings, sandbox_owner_label: str
) -> None:
    real = real_settings(settings, sandbox_owner_label)
    run_id = queue_solve(conn, real)

    run_round(conn, real, FakeLLM([answer(RIGHT)]))

    stored = run_of(conn, run_id)
    assert stored.status == "done", stored.reason
    assert stored.result is not None
    assert (stored.result["outcome"], stored.result["attempts"]) == ("passed", 1)


@pytest.mark.malicious
def test_the_real_sandbox_returns_a_second_wrong_solution_with_its_output(
    conn: psycopg.Connection, settings: Settings, sandbox_owner_label: str
) -> None:
    real = real_settings(settings, sandbox_owner_label)
    run_id = queue_solve(conn, real)

    run_round(conn, real, FakeLLM([answer(CRASHING), answer(WRONG)]))

    stored = run_of(conn, run_id)
    assert stored.status == "done", stored.reason
    assert stored.result is not None
    assert stored.result["outcome"] == "wrong"
    assert (stored.result["output"], stored.result["attempts"]) == ("6\n", 2)


@pytest.mark.malicious
def test_the_real_sandbox_finds_python_that_does_not_parse_without_an_example(
    conn: psycopg.Connection, settings: Settings, sandbox_owner_label: str
) -> None:
    real = real_settings(settings, sandbox_owner_label)
    run_id = queue_solve(conn, real, example=None)
    llm = FakeLLM([answer(UNPARSABLE), answer(RIGHT)])

    run_round(conn, real, llm)

    stored = run_of(conn, run_id)
    assert stored.status == "done", stored.reason
    assert stored.result is not None
    assert (stored.result["outcome"], stored.result["attempts"]) == ("no_example", 2)
    assert stored.result["code"] == RIGHT
    assert "SyntaxError" in llm.prompts[1].user
