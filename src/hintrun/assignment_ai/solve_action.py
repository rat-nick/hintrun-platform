"""The "solve" action (FR-120, ticket 189): one reference solution, written from the
assignment's title and text, run on the example from step 2.

1. The model writes a clear solution in the assignment's language (`solve_prompt`),
   never seeing the teacher's solution, at assignment_ai.solve_temperature, so
   "Napravi ponovo" can give another one.
2. The solution runs in the sandbox on the example (the first visible test), with the
   assignment's limits, judged as a student's code is. Without an example it runs once
   on empty input, only to learn whether it builds (for a profile whose errors are
   Python tracebacks, whether it parses): whatever else it does there says nothing.
3. An answer that is unreadable, a program the sandbox refuses, one that does not
   build, or one that fails the example is asked for again once, with what went wrong.
   The second program is returned with its outcome whatever it is, so the teacher sees
   it; when the second answer is unusable or cannot be had (a provider failure, a
   spent budget), the first program is returned if it ran.
   Only when no program ran does the run fail (`UnreadableAnswerError`,
   `SolutionRefusedError`). Limits or an example the sandbox would refuse fail it
   before any call (`SolveRequestRefusedError`); `solve_request` refuses them before
   a run is queued.

The result: `{"code", "outcome", "input", "expected", "output", "detail", "attempts"}`.
`outcome` is one of `OUTCOMES`; `input` and `expected` are the example's (None
without one); `output` is what the solution printed, for "wrong" only, cut at
submissions.result_output_max_chars; `detail` the end of its stderr for "crash" and
"compile_error" (None when it printed none); `attempts` the LLM calls it took (1 or 2).
Applying it is the page's (190). Progress is `{"stage": s, "attempt": k}`, s
"solution" while the model writes, then "running".

Web assignments have no "solve": `solve_request` refuses them before a run is queued,
and the action refuses them before any call.
"""

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from hintrun.assignment_ai.answer import exactly_storable, parsed_json, without_fence
from hintrun.assignment_ai.budget import AiRunBudgetSpent
from hintrun.assignment_ai.own_check_action import NoLanguageNotesError
from hintrun.assignment_ai.solve_prompt import (
    SolvedAnswer,
    SolveExample,
    SolveRequest,
    shown,
    solve_prompt,
)
from hintrun.assignment_ai.tests_action import (
    REASON_BY_OUTCOME,
    NotStdinError,
    UnreadableAnswerError,
    stderr_detail,
)
from hintrun.assignment_ai.tools import (
    ActionTools,
    RunRefusedError,
    UnknownLanguageError,
)
from hintrun.config import Settings
from hintrun.drafts.prompts import LANGUAGE_NOTES, LanguageNotes
from hintrun.limits import limit_problems
from hintrun.llm import LLMError
from hintrun.results import JudgeResult
from hintrun.test_case_form import CaseRow, find_problems, to_test_file

# How many times the model is asked: once, then once more after a failed attempt.
MAX_ASKS = 2

# What the result's `outcome` may be: the example passed, printed something else, or
# ended in one of REASON_BY_OUTCOME's ways; or there was no example and it built.
PASSED = "passed"
WRONG = "wrong"
NO_EXAMPLE = "no_example"
OUTCOMES = (PASSED, WRONG, NO_EXAMPLE, *sorted(set(REASON_BY_OUTCOME.values())))
# Outcomes that are not asked for again.
_GOOD = (PASSED, NO_EXAMPLE)

# How a traceback's last line starts when the program did not parse.
_PARSE_ERRORS = ("SyntaxError", "IndentationError", "TabError")

# The test case names the sandbox runs under; never shown.
_EXAMPLE_NAME = "primer"
_BUILD_NAME = "build"

_UNREADABLE = (
    "Your previous answer was not the JSON object asked for, with the whole program "
    'under "code".'
)


class SolutionRefusedError(Exception):
    """No program ran: the sandbox refused every one asked for as too long
    (submissions.max_code_chars), so there is nothing to show."""


class SolveRequestRefusedError(Exception):
    """The request's limits or example are what a save would refuse: no program could
    run on them, so nothing is queued and no call is paid for. `problems` holds one
    code each."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("solve request refused")
        self.problems = problems


@dataclass(frozen=True)
class _Tried:
    """One program and how it ended on the example."""

    code: str
    outcome: str
    output: str | None = None
    # The whole stderr tail, for the retry prompt.
    stderr: str | None = None
    detail: str | None = None


def solve_request(
    settings: Settings,
    *,
    title: str,
    description: str,
    language: str,
    time_limit_ms: int,
    memory_limit_mb: int,
    example: tuple[str, str] | None,
) -> dict[str, Any]:
    """The "solve" run's request, copied from the assignment: the example is step 2's
    first visible test (input, expected output), None when it has none. Raises
    NotStdinError for a web assignment, UnknownLanguageError and NoLanguageNotesError
    as the action would, and SolveRequestRefusedError for limits or an example the
    sandbox would refuse, so the page never queues a run that can only fail."""
    _stdin_language(settings, language)
    request = SolveRequest(
        title=title,
        description=description,
        language=language,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        example=None
        if example is None
        else SolveExample(input=example[0], output=example[1]),
    )
    _check_runnable(request, settings)
    return request.model_dump()


def run_solve_action(raw: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
    """The action registered as "solve" (`actions.ACTIONS`)."""
    request = SolveRequest.model_validate(raw)
    settings = tools.settings
    label, notes = _stdin_language(settings, request.language)
    _check_runnable(request, settings)
    failure: str | None = None
    error: type[Exception] = UnreadableAnswerError
    # The last program that ran: returned when a later answer is unusable.
    last: _Tried | None = None
    for attempt in range(1, MAX_ASKS + 1):
        tools.progress({"stage": "solution", "attempt": attempt})
        prompt = solve_prompt(
            request,
            label,
            notes.conventions,
            notes.example,
            failure,
            temperature=settings.assignment_ai.solve_temperature,
        )
        try:
            answer = tools.llm.generate(prompt)
        except (LLMError, AiRunBudgetSpent):
            if last is None:
                raise
            # The retry could not be made (a provider failure, a spent budget): the
            # program that ran is still the teacher's to see, with the calls it took.
            return _result(request, last, attempt - 1, settings)
        code = _code(answer.text)
        if code is None:
            failure, error = _UNREADABLE, UnreadableAnswerError
            continue
        tools.progress({"stage": "running", "attempt": attempt})
        try:
            tried = _run(request, code, tools)
        except RunRefusedError as refused:
            # The limits and the example were checked before the first call, so only
            # the program's length is left for a new answer to fix.
            if refused.problems != ["code_too_long"]:
                raise
            failure, error = _too_long(settings), SolutionRefusedError
            continue
        if tried.outcome in _GOOD or attempt == MAX_ASKS:
            return _result(request, tried, attempt, settings)
        last = tried
        failure = _failure(request, tried)
    if last is not None:
        # An earlier program ran and failed the example: the teacher still sees it.
        return _result(request, last, MAX_ASKS, settings)
    raise error()


def _check_runnable(request: SolveRequest, settings: Settings) -> None:
    """Raises SolveRequestRefusedError for limits the sandbox refuses, or an example no
    test file can hold."""
    problems = limit_problems(
        settings.sandbox, request.time_limit_ms, request.memory_limit_mb
    )
    case = _case(request)
    problems += [problem.code for problem in find_problems([case])]
    if not exactly_storable(case.input) or not exactly_storable(case.expected_output):
        problems.append("example_unstorable")
    if not problems:
        try:
            to_test_file([case])
        except (ValueError, RuntimeError):
            problems.append("example_unusable")
    if problems:
        raise SolveRequestRefusedError(problems)


def _stdin_language(settings: Settings, language: str) -> tuple[str, LanguageNotes]:
    """The language's label and stdin notes. Raises UnknownLanguageError, NotStdinError
    or NoLanguageNotesError."""
    profile = settings.languages.get(language)
    if profile is None:
        raise UnknownLanguageError()
    if profile.test_kind != "stdin":
        raise NotStdinError()
    notes = LANGUAGE_NOTES.get(language)
    if not isinstance(notes, LanguageNotes):
        raise NoLanguageNotesError()
    return profile.label, notes


def _code(text: str) -> str | None:
    """The answer's program, or None for an answer that is not the JSON object asked
    for, holds no code, or holds code the database would store changed."""
    try:
        answer = SolvedAnswer.model_validate(parsed_json(text))
    except (ValueError, ValidationError):
        return None
    # A model that fences the program inside the JSON string still meant the program.
    code = without_fence(answer.code)
    if not code.strip() or not exactly_storable(code):
        return None
    if not code.endswith("\n"):
        code += "\n"
    return code


# --- the sandbox ----------------------------------------------------------------------


def _run(request: SolveRequest, code: str, tools: ActionTools) -> _Tried:
    """How the program ends on the example; without one, whether it builds."""
    case = _case(request)
    judged = tools.sandbox.run(
        language=request.language,
        code=code,
        cases_yaml=to_test_file([case]),
        time_limit_ms=request.time_limit_ms,
        memory_limit_mb=request.memory_limit_mb,
    )
    profile = tools.settings.languages[request.language]
    return _tried(
        code,
        judged[0],
        has_example=request.example is not None,
        tracebacks=profile.error_style == "python",
    )


def _case(request: SolveRequest) -> CaseRow:
    if request.example is None:
        return CaseRow(name=_BUILD_NAME, input="", expected_output="")
    return CaseRow(
        name=_EXAMPLE_NAME,
        input=request.example.input,
        expected_output=request.example.output,
    )


def _tried(
    code: str, result: JudgeResult, *, has_example: bool, tracebacks: bool
) -> _Tried:
    if result.outcome == "compile_error":
        return _failed(code, result)
    if not has_example:
        if tracebacks and result.outcome == "error" and _did_not_parse(result):
            # An interpreted program has no build step: one that does not parse is
            # the build failure the run on empty input is there to find.
            return _failed(code, result, reason="compile_error")
        return _Tried(code, NO_EXAMPLE)
    if result.outcome == "passed":
        return _Tried(code, PASSED)
    if result.outcome == "failed":
        return _Tried(code, WRONG, output=result.output or "")
    return _failed(code, result)


def _did_not_parse(result: JudgeResult) -> bool:
    """Whether the interpreter's traceback ends in a parse error (SyntaxError,
    IndentationError or its TabError), raised before any line ran."""
    lines = [line for line in (result.stderr_tail or "").splitlines() if line.strip()]
    if not lines:
        return False
    return lines[-1].startswith(_PARSE_ERRORS)


def _failed(code: str, result: JudgeResult, reason: str | None = None) -> _Tried:
    return _Tried(
        code,
        reason or REASON_BY_OUTCOME[result.outcome],
        stderr=result.stderr_tail,
        detail=stderr_detail(result),
    )


def _result(
    request: SolveRequest, tried: _Tried, attempts: int, settings: Settings
) -> dict[str, Any]:
    example = request.example
    max_chars = settings.submissions.result_output_max_chars
    shows_stderr = tried.outcome in ("crash", "compile_error")
    return {
        "code": tried.code,
        "outcome": tried.outcome,
        "input": None if example is None else example.input,
        "expected": None if example is None else example.output,
        "output": None if tried.output is None else tried.output[:max_chars],
        "detail": tried.detail if shows_stderr else None,
        "attempts": attempts,
    }


# --- what the retry is told -----------------------------------------------------------


def _too_long(settings: Settings) -> str:
    limit = settings.submissions.max_code_chars
    return (
        f"Your previous program was refused before it ran: it is longer than "
        f"{limit} characters."
    )


def _failure(request: SolveRequest, tried: _Tried) -> str:
    """The previous program and what went wrong with it."""
    return f"Your previous program:\n<<<\n{tried.code}>>>\n\n{_what_went_wrong(request, tried)}"


def _what_went_wrong(request: SolveRequest, tried: _Tried) -> str:
    stderr = tried.stderr.strip() if tried.stderr else ""
    if tried.outcome == "compile_error":
        if not stderr:
            return "It did not build."
        return f"It did not build:\n{shown(stderr, keep_end=True)}"
    if tried.outcome == WRONG and request.example is not None:
        return (
            f"On the example it printed:\n{shown(tried.output or '')}\n"
            f"instead of:\n{shown(request.example.output)}"
        )
    if tried.outcome == "crash":
        if not stderr:
            return "On the example it crashed."
        return f"On the example it crashed:\n{shown(stderr, keep_end=True)}"
    if tried.outcome == "timeout":
        return (
            f"On the example it went over the time limit of {request.time_limit_ms} ms."
        )
    if tried.outcome == "memory":
        return (
            f"On the example it went over the memory limit of "
            f"{request.memory_limit_mb} MB."
        )
    return "On the example it printed more than the output limit allows."
