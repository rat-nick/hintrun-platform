"""The "own_check" action (FR-117, ticket 179): a second solution, written from the text
alone, run next to the teacher's on inputs made from the text.

1. The "tests" prompt (`tests_prompt`, ticket 175) proposes assignment_ai.own_check_inputs
   inputs from the title and text, never seeing a solution.
2. The teacher's solution runs on every input in the sandbox, with the assignment's
   limits. A solution that does not build ends the run (ReferenceDoesNotBuildError):
   the page allows the check only once the solution passed the example.
3. A second solution is asked for from the title and text alone, in the assignment's
   language, at assignment_ai.own_check_temperature, and runs on the same inputs with
   assignment_ai.own_check_time_factor times the assignment's time limit (at most what
   the sandbox gives one case): the simplest direct method may be slower.
   Where it does not build, or fails on most inputs, the run ends
   (SecondSolutionFailedError: "provera nije uspela, pokušajte ponovo") and claims no
   disagreement.
4. The outputs are compared as judging compares a student's (`outputs_match`). On an
   input where only the second solution failed nothing is claimed (`unsettled`); where
   only the teacher's failed, the two differ.
5. Only when they differ, one more call sees the teacher's code, the text and the
   differing inputs, and names the shared cause, the teacher's line when one line is
   to blame, and an addition that makes the text say what the solution does.

The result: `inputs` (inputs both ran on) = `agreed` + `differing` + `unsettled`, and
`compared` = `agreed` + `differing`, the inputs where the two could be compared; `cases`
(the first SHOWN_CASES differing inputs, each `{"input", "teacher_output",
"teacher_reason", "second_output"}`, `teacher_reason` set when the teacher's solution
failed there); `cause`, `line`, `addition`, `addition_label`, `after` and `insert_at`
(None when nothing differs, or the cause's answer was unreadable); `dropped`, the
inputs prompt's dropped items. The second solution's code is not stored. Progress is
`{"stage": s}`, s one of `inputs`, `reference`, `solution`, `running`, `cause`.
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError

from hintrun.assignment_ai.answer import exactly_storable, one_line, parsed_json
from hintrun.assignment_ai.clarity_action import paragraph_end
from hintrun.assignment_ai.own_check_prompt import (
    OUTPUT_CHARS_IN_PROMPT,
    OwnCheckRequest,
    ProposedCause,
    SecondSolution,
    cause_prompt,
    solution_prompt,
)
from hintrun.assignment_ai.tests_action import (
    RAN,
    REASON_BY_OUTCOME,
    NoProposalsError,
    NotStdinError,
    Proposal,
    UnreadableAnswerError,
    cases_per_run,
    pick_proposals,
    stderr_detail,
)
from hintrun.assignment_ai.tests_prompt import TestsRequest, tests_prompt
from hintrun.assignment_ai.tools import (
    ActionTools,
    RunRefusedError,
    UnknownLanguageError,
)
from hintrun.config import Settings
from hintrun.drafts.prompts import LANGUAGE_NOTES, LanguageNotes
from hintrun.judging import outputs_match
from hintrun.llm import LLMError
from hintrun.results import JudgeResult
from hintrun.test_case_form import CaseRow, to_test_file

# Differing inputs the result keeps with both outputs, and the cause prompt sees: the
# board shows one and "i još N ulaza".
SHOWN_CASES = 3
# An output longer than this is cut in the result, with "…": the page shows it in a
# table cell next to the other.
OUTPUT_SHOWN_MAX_CHARS = 500
# The cause is two or three sentences; a longer one is cut, not dropped.
CAUSE_MAX_CHARS = 600
# The button reads "Dopuni tekst: <label>".
ADDITION_LABEL_MAX_CHARS = 60

# How a failed run of the teacher's solution is shown to the cause prompt, by reason.
_FAILURE_IN_PROMPT = {
    "crash": "(nothing: it crashed)",
    "timeout": "(nothing: it went over the time limit)",
    "memory": "(nothing: it went over the memory limit)",
    "output_limit": "(nothing: it printed more than the output limit)",
}

Comparison = Literal["agreed", "differing", "unsettled"]


class NoLanguageNotesError(Exception):
    """The language has no stdin notes (`drafts.prompts.LANGUAGE_NOTES`): the second
    solution's prompt could not say how the class writes it."""


class ReferenceDoesNotBuildError(Exception):
    """The teacher's solution did not build: nothing to compare with."""


class SecondSolutionFailedError(Exception):
    """The second solution was refused by the sandbox, did not build, or failed on
    most inputs: the check says nothing about the teacher's solution."""


@dataclass(frozen=True)
class _Input:
    name: str
    stdin: str


def run_own_check_action(raw: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
    """The action registered as "own_check" (`actions.ACTIONS`)."""
    request = OwnCheckRequest.model_validate(raw)
    settings = tools.settings
    profile = settings.languages.get(request.language)
    if profile is None:
        raise UnknownLanguageError()
    if profile.test_kind != "stdin":
        raise NotStdinError()
    notes = LANGUAGE_NOTES.get(request.language)
    if not isinstance(notes, LanguageNotes):
        raise NoLanguageNotesError()
    config = settings.assignment_ai

    tools.progress({"stage": "inputs"})
    inputs, dropped = _inputs(request, profile.label, config.own_check_inputs, tools)

    tools.progress({"stage": "reference"})
    teacher = _run_all(
        request, request.reference_solution, inputs, tools, request.time_limit_ms
    )
    if any(result.outcome == "compile_error" for result in teacher):
        raise ReferenceDoesNotBuildError()

    tools.progress({"stage": "solution"})
    prompt = solution_prompt(
        request, profile.label, notes.conventions, config.own_check_temperature
    )
    code = _second_code(tools.llm.generate(prompt).text)

    tools.progress({"stage": "running"})
    try:
        second = _run_all(
            request, code, inputs, tools, _second_time_limit_ms(request, settings)
        )
    except RunRefusedError:
        raise SecondSolutionFailedError() from None
    _check_second(second)

    comparisons = [
        compare(mine, theirs) for mine, theirs in zip(teacher, second, strict=True)
    ]
    differing = [
        (case, mine, theirs)
        for case, mine, theirs, comparison in zip(
            inputs, teacher, second, comparisons, strict=True
        )
        if comparison == "differing"
    ][:SHOWN_CASES]
    result: dict[str, Any] = {
        "inputs": len(inputs),
        "compared": sum(c != "unsettled" for c in comparisons),
        "agreed": comparisons.count("agreed"),
        "differing": comparisons.count("differing"),
        "unsettled": comparisons.count("unsettled"),
        "cases": [_shown_case(*case) for case in differing],
        "dropped": dropped,
    }
    cause = _no_cause()
    if differing:
        tools.progress({"stage": "cause"})
        cause = _cause(request, differing, result["differing"], tools)
    return result | cause


# --- the inputs and the second solution -----------------------------------------------


def _inputs(
    request: OwnCheckRequest, label: str, count: int, tools: ActionTools
) -> tuple[list[_Input], dict[str, int]]:
    """The inputs from the "tests" prompt, read as the "tests" action reads them."""
    inputs_request = TestsRequest(
        title=request.title,
        description=request.description,
        language=request.language,
        time_limit_ms=request.time_limit_ms,
        memory_limit_mb=request.memory_limit_mb,
        reference_solution=request.reference_solution,
        count=count,
        visible=0,
        # Edge cases are where two readings of a text split.
        edge_cases=True,
        existing=[],
    )
    answer = tools.llm.generate(tests_prompt(inputs_request, label))
    proposals, dropped = pick_proposals(answer.text, inputs_request)
    if not proposals:
        raise NoProposalsError()
    return [_as_input(proposal) for proposal in proposals], dropped


def _as_input(proposal: Proposal) -> _Input:
    return _Input(name=proposal.name, stdin=proposal.input)


def _second_code(text: str) -> str:
    """The second solution's code. Raises UnreadableAnswerError for an answer that is
    not the JSON object asked for, or holds no code."""
    try:
        answer = SecondSolution.model_validate(parsed_json(text))
    except (ValueError, ValidationError):
        raise UnreadableAnswerError() from None
    if not answer.code.strip():
        raise UnreadableAnswerError()
    return answer.code


def _check_second(second: list[JudgeResult]) -> None:
    """Raises SecondSolutionFailedError when the second solution did not build, or
    failed on more than half the inputs."""
    if any(result.outcome == "compile_error" for result in second):
        raise SecondSolutionFailedError()
    failed = sum(result.outcome not in RAN for result in second)
    if failed * 2 > len(second):
        raise SecondSolutionFailedError()


# --- the sandbox ----------------------------------------------------------------------


def _second_time_limit_ms(request: OwnCheckRequest, settings: Settings) -> int:
    """The second solution's time limit per input: assignment_ai.own_check_time_factor
    times the assignment's, so a direct method that is slower than the teacher's still
    finishes on the largest inputs, never above what the sandbox gives one case (the
    highest limit a teacher may set, `limits.limit_problems`)."""
    factor = settings.assignment_ai.own_check_time_factor
    return min(request.time_limit_ms * factor, settings.sandbox.timeout_s * 1000)


def _run_all(
    request: OwnCheckRequest,
    code: str,
    inputs: list[_Input],
    tools: ActionTools,
    time_limit_ms: int,
) -> list[JudgeResult]:
    """One result per input, in order, from as few runs as sandbox.timeout_s allows at
    `time_limit_ms` per input. Every case expects nothing: only how the run ended and
    what it printed are read. A build failure stops after the first run: each run
    would build again."""
    size = cases_per_run(time_limit_ms, tools.settings.sandbox)
    results: list[JudgeResult] = []
    for start in range(0, len(inputs), size):
        batch = inputs[start : start + size]
        cases = [CaseRow(name=i.name, input=i.stdin, expected_output="") for i in batch]
        judged = tools.sandbox.run(
            language=request.language,
            code=code,
            cases_yaml=to_test_file(cases),
            time_limit_ms=time_limit_ms,
            memory_limit_mb=request.memory_limit_mb,
        )
        results.extend(judged)
        build_failure = next(
            (result for result in judged if result.outcome == "compile_error"), None
        )
        if build_failure is not None:
            results.extend(build_failure for _ in inputs[start + size :])
            break
    return results


def compare(teacher: JudgeResult, second: JudgeResult) -> Comparison:
    """How the two solutions ended on one input. Nothing is claimed where the second
    solution failed; where only the teacher's failed, they differ."""
    if second.outcome not in RAN:
        return "unsettled"
    if teacher.outcome not in RAN:
        return "differing"
    if outputs_match(second.output or "", teacher.output or ""):
        return "agreed"
    return "differing"


def _teacher_reason(result: JudgeResult) -> str | None:
    if result.outcome in RAN:
        return None
    return REASON_BY_OUTCOME[result.outcome]


def _shown_case(
    case: _Input, teacher: JudgeResult, second: JudgeResult
) -> dict[str, Any]:
    return {
        "input": case.stdin,
        "teacher_output": _cut(teacher.output or ""),
        "teacher_reason": _teacher_reason(teacher),
        "second_output": _cut(second.output or ""),
    }


def _cut(text: str) -> str:
    if len(text) > OUTPUT_SHOWN_MAX_CHARS:
        return text[: OUTPUT_SHOWN_MAX_CHARS - 1] + "…"
    return text


# --- the cause ------------------------------------------------------------------------


def _no_cause() -> dict[str, Any]:
    return {
        "cause": None,
        "line": None,
        "addition": None,
        "addition_label": None,
        "after": None,
        "insert_at": None,
    }


def _cause(
    request: OwnCheckRequest,
    differing: list[tuple[_Input, JudgeResult, JudgeResult]],
    count: int,
    tools: ActionTools,
) -> dict[str, Any]:
    """The cause's fields from one more call; all None when the call fails or its
    answer is unreadable: the comparison is paid for, and the disagreement stands
    without a cause. A spent budget or a lost run still ends the run (neither is an
    LLMError)."""
    cases = [
        (case.stdin, _teacher_in_prompt(teacher), second.output or "")
        for case, teacher, second in differing
    ]
    config = tools.settings.assignment_ai
    prompt = cause_prompt(request, cases, count, config.clarity_addition_max_chars)
    try:
        answer = tools.llm.generate(prompt)
    except LLMError:
        return _no_cause()
    try:
        proposed = ProposedCause.model_validate(parsed_json(answer.text))
    except (ValueError, ValidationError):
        return _no_cause()
    cause = one_line(proposed.cause, CAUSE_MAX_CHARS)
    if not cause or not exactly_storable(cause):
        return _no_cause()
    fields = _no_cause() | {
        "cause": cause,
        "line": _line(proposed.line, request.reference_solution),
    }
    addition = _addition(proposed.addition, config.clarity_addition_max_chars)
    if addition is None:
        return fields
    label = _addition_label(proposed.addition_label, addition)
    after = proposed.after if exactly_storable(proposed.after or "") else None
    insert_at = paragraph_end(after, request.description)
    return fields | {
        "addition": addition,
        "addition_label": label,
        "after": None if insert_at is None else (after or "").strip(),
        "insert_at": insert_at,
    }


def _teacher_in_prompt(result: JudgeResult) -> str:
    reason = _teacher_reason(result)
    if reason is None:
        return result.output or ""
    said = _FAILURE_IN_PROMPT.get(reason, f"(nothing: {reason})")
    detail = stderr_detail(result)
    if detail is None:
        return said
    # Cut here, from the start, to fit the prompt's cut: a traceback's last line
    # names the error.
    room = OUTPUT_CHARS_IN_PROMPT - len(said) - 1
    if len(detail) > room:
        detail = "…" + detail[-(room - 1) :]
    return f"{said}\n{detail}"


def _line(line: Any, code: str) -> int | None:
    """The line when it is one of the code's, else None."""
    if not isinstance(line, int) or isinstance(line, bool):
        return None
    if 1 <= line <= len(code.split("\n")):
        return line
    return None


def _addition(text: str | None, max_chars: int) -> str | None:
    if text is None:
        return None
    addition = text.replace("\r\n", "\n").strip()
    if not addition or len(addition) > max_chars or not exactly_storable(addition):
        return None
    return addition


def _addition_label(text: str | None, addition: str) -> str:
    """The model's label, else the addition itself, on one line and cut."""
    label = one_line(text or "", ADDITION_LABEL_MAX_CHARS)
    if label and exactly_storable(label):
        return label
    return one_line(addition, ADDITION_LABEL_MAX_CHARS)
