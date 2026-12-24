"""The "tests" action (FR-116, ticket 175): test inputs from the assignment's text,
expected outputs from the teacher's solution.

One LLM call proposes inputs (`tests_prompt`), never seeing the solution. Each input
then runs through the reference solution in the sandbox, one run per input so the page
can show "k od N", and its stdout becomes the expected output. A last run of all the
inputs that ran (in as few runs as sandbox.timeout_s allows), judged against those
outputs as a student's code is, confirms each one: a solution that prints something else on a second run, or that is over the memory
limit, fails that proposal there. A failed proposal has no expected output and cannot
be added (176).

The result is `{"proposals": [...], "dropped": {...}}`, each proposal a
`Proposal.as_json()`. The progress is `{"stage": "inputs"}` while the LLM writes, then
`{"stage": "running", "current": k, "total": n}` before input k runs; the page words
them ("Predlozi ulaza", "Pokreće se rešenje: k od N").
"""

import math
from dataclasses import dataclass
from typing import Any

import yaml
from pydantic import ValidationError

from hintrun.assignment_ai.answer import exactly_storable, one_line, parsed_json
from hintrun.assignment_ai.tests_prompt import (
    ProposedInput,
    ProposedInputs,
    TestsRequest,
    tests_prompt,
)
from hintrun.assignment_ai.tools import ActionTools, UnknownLanguageError
from hintrun.config import AssignmentAiConfig, SandboxConfig
from hintrun.results import JudgeResult
from hintrun.runner import STEP_MARGIN_S
from hintrun.test_case_form import BlockStyleDumper, CaseRow, as_stdin, to_test_file
from hintrun.testcases import INPUT_MAX_LENGTH, NAME_MAX_LENGTH, OUTPUT_MAX_LENGTH

OK = "ok"
FAILED = "failed"

# Why a proposal failed, by the outcome its run had; the page words them (176).
REASON_BY_OUTCOME = {
    "error": "crash",
    "tle": "timeout",
    "mle": "memory",
    "correct_mle": "memory",
    "ole": "output_limit",
    "compile_error": "compile_error",
}
# The solution ran, but its output cannot be a test's expected output: longer than
# FR-5a allows, or with a character no test file can hold (NUL).
OUTPUT_TOO_LONG = "output_too_long"
UNSTORABLE_OUTPUT = "unstorable_output"
# The confirming run printed something else than the first run on the same input.
NONDETERMINISTIC = "nondeterministic"

# The end of the solution's stderr kept with a failed proposal, so the teacher sees why
# it crashed (the solution is the teacher's own code, never a student's).
DETAIL_MAX_CHARS = 500
# A proposal's "why" is one sentence in the table; a longer one is cut.
WHY_MAX_CHARS = 300
# The name a proposal gets when the LLM gave none (the k-th proposal).
FALLBACK_NAME = "Test {k}"

# Outcomes of a run that ended normally: its output is the expected output.
RAN = ("passed", "failed")


class NotStdinError(Exception):
    """A web assignment has no "tests" action (FR-116): its tests are steps, not
    inputs."""


class CountNotOfferedError(Exception):
    """The request's count or visible count is not one config offers."""


class UnreadableAnswerError(Exception):
    """The LLM's answer is not the JSON object the prompt asked for."""


class NoProposalsError(Exception):
    """Nothing usable was left of the LLM's answer: every input was invalid, too long or
    an existing test's."""


@dataclass
class Proposal:
    """One proposed test, as the run stores it."""

    name: str
    why: str
    input: str
    expected_output: str | None = None
    # Set exactly when the proposal failed (see REASON_BY_OUTCOME and the constants).
    reason: str | None = None
    detail: str | None = None
    hidden: bool = True

    @property
    def ok(self) -> bool:
        return self.reason is None

    def fail(self, reason: str, detail: str | None) -> None:
        self.reason = reason
        self.detail = detail
        self.expected_output = None

    def as_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "why": self.why,
            "input": self.input,
            "status": OK if self.ok else FAILED,
            "expected_output": self.expected_output,
            "hidden": self.hidden,
            "reason": self.reason,
            "detail": self.detail,
        }


def run_tests_action(raw: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
    """The action registered as "tests" (`actions.ACTIONS`)."""
    request = TestsRequest.model_validate(raw)
    settings = tools.settings
    profile = settings.languages.get(request.language)
    if profile is None:
        raise UnknownLanguageError()
    if profile.test_kind != "stdin":
        raise NotStdinError()
    _check_counts(request, settings.assignment_ai)

    tools.progress({"stage": "inputs"})
    answer = tools.llm.generate(tests_prompt(request, profile.label))
    proposals, dropped = pick_proposals(answer.text, request)
    if not proposals:
        raise NoProposalsError()
    _run_each(proposals, request, tools)
    _confirm(proposals, request, tools)
    _mark_visible(proposals, request.visible)
    return {
        "proposals": [proposal.as_json() for proposal in proposals],
        "dropped": dropped,
    }


def _check_counts(request: TestsRequest, config: AssignmentAiConfig) -> None:
    if request.count not in config.test_counts:
        raise CountNotOfferedError()
    if request.visible not in config.visible_counts:
        raise CountNotOfferedError()


# --- the LLM's answer -----------------------------------------------------------------


def pick_proposals(
    text: str, request: TestsRequest
) -> tuple[list[Proposal], dict[str, int]]:
    """The proposals to run, in the answer's order, and how many items were dropped and
    why: `invalid` (not a name, why and input, or text no test file can hold),
    `too_long` (an input over FR-5a's limit), `duplicate` (an existing test's input or
    an earlier proposal's) and `over_count` (past the requested count). Names are made
    valid and unique (`_unique_name`). Raises UnreadableAnswerError."""
    answer = _parsed(text)
    dropped = {"invalid": 0, "too_long": 0, "duplicate": 0, "over_count": 0}
    names = {test.name for test in request.existing}
    inputs = {_as_input(test.input) for test in request.existing}
    proposals: list[Proposal] = []
    for item in answer.tests:
        try:
            proposed = ProposedInput.model_validate(item)
        except ValidationError:
            dropped["invalid"] += 1
            continue
        stdin = _as_input(proposed.input)
        if not all(_storable(t) for t in (proposed.name, proposed.why, stdin)):
            dropped["invalid"] += 1
            continue
        if len(stdin) > INPUT_MAX_LENGTH:
            dropped["too_long"] += 1
            continue
        if stdin in inputs:
            dropped["duplicate"] += 1
            continue
        if len(proposals) == request.count:
            dropped["over_count"] += 1
            continue
        inputs.add(stdin)
        name = _unique_name(_clean_name(proposed.name, len(proposals) + 1), names)
        names.add(name)
        proposals.append(
            Proposal(name=name, why=one_line(proposed.why, WHY_MAX_CHARS), input=stdin)
        )
    return proposals, dropped


def _parsed(text: str) -> ProposedInputs:
    try:
        return ProposedInputs.model_validate(parsed_json(text))
    except (ValueError, ValidationError):
        raise UnreadableAnswerError() from None


def _as_input(text: str) -> str:
    """An input as the assignment form stores one (`as_stdin`), so equal inputs compare
    equal whichever way their last line ended."""
    return as_stdin(text.replace("\r\n", "\n"))


def _storable(text: str) -> bool:
    """Whether a test file and the sandbox can hold the text exactly: no NUL, no lone
    surrogate (`AiRunSandbox` refuses both) and nothing YAML reads back as another text
    (U+0085 comes back as a line break). Any of them in one proposal would otherwise
    end the whole run."""
    if not exactly_storable(text):
        return False
    # The value as `to_test_file` writes it, read back as the parser reads it.
    stored = as_stdin(text)
    dumped = yaml.dump(stored, Dumper=BlockStyleDumper, allow_unicode=True)
    return bool(yaml.safe_load(dumped) == stored)


def _clean_name(name: str, k: int) -> str:
    """One line, within FR-5a's length; the k-th fallback name when nothing is left."""
    cleaned = " ".join(name.split())[:NAME_MAX_LENGTH].strip()
    return cleaned or FALLBACK_NAME.format(k=k)


def _unique_name(name: str, taken: set[str]) -> str:
    """The name, or the name with " (2)", " (3)" ... added, cut to fit FR-5a's length:
    test names are unique within a test file, existing tests' included."""
    if name not in taken:
        return name
    number = 2
    while True:
        suffix = f" ({number})"
        candidate = name[: NAME_MAX_LENGTH - len(suffix)].rstrip() + suffix
        if candidate not in taken:
            return candidate
        number += 1


# --- the sandbox ----------------------------------------------------------------------


def _run_each(
    proposals: list[Proposal], request: TestsRequest, tools: ActionTools
) -> None:
    """Run the solution on each input alone; its output is the expected output. A build
    failure fails every proposal, and nothing more runs: each run would build again."""
    total = len(proposals)
    # The build's failure (its reason and detail), once one input showed it.
    build_failure: tuple[str, str | None] | None = None
    for k, proposal in enumerate(proposals, start=1):
        if build_failure is not None:
            proposal.fail(*build_failure)
            continue
        tools.progress({"stage": "running", "current": k, "total": total})
        case = CaseRow(name=proposal.name, input=proposal.input, expected_output="")
        [judged] = _run(request, tools, [case])
        if judged.outcome in RAN:
            output = judged.output or ""
            problem = _output_problem(output)
            if problem is None:
                proposal.expected_output = output
            else:
                proposal.fail(problem, None)
        else:
            failure = (REASON_BY_OUTCOME[judged.outcome], stderr_detail(judged))
            proposal.fail(*failure)
            if judged.outcome == "compile_error":
                build_failure = failure


def _confirm(
    proposals: list[Proposal], request: TestsRequest, tools: ActionTools
) -> None:
    """Judge every proposal that ran against its expected output, in batches, as a
    student's code would be: only a pass keeps it. This is where an output that changes
    from run to run, and a peak over the memory limit, show (the first run's expected
    output was empty, so it could not tell a right answer from a wrong one)."""
    ran = [proposal for proposal in proposals if proposal.ok]
    size = cases_per_run(request.time_limit_ms, tools.settings.sandbox)
    for start in range(0, len(ran), size):
        batch = ran[start : start + size]
        cases = [
            CaseRow(
                name=proposal.name,
                input=proposal.input,
                expected_output=proposal.expected_output or "",
            )
            for proposal in batch
        ]
        judged = _run(request, tools, cases)
        for proposal, result in zip(batch, judged, strict=True):
            if result.outcome == "passed":
                continue
            if result.outcome == "failed":
                proposal.fail(NONDETERMINISTIC, None)
            else:
                proposal.fail(REASON_BY_OUTCOME[result.outcome], stderr_detail(result))


def cases_per_run(time_limit_ms: int, sandbox: SandboxConfig) -> int:
    """How many cases one run of several may hold: a container gives all its cases
    together at most sandbox.timeout_s, so a fuller one would cut the last cases off
    as timeouts although each ran within its limit alone."""
    per_case_s = time_limit_ms / 1000 + STEP_MARGIN_S
    return max(1, math.floor(sandbox.timeout_s / per_case_s))


def _run(
    request: TestsRequest, tools: ActionTools, cases: list[CaseRow]
) -> list[JudgeResult]:
    return tools.sandbox.run(
        language=request.language,
        code=request.reference_solution,
        cases_yaml=to_test_file(cases),
        time_limit_ms=request.time_limit_ms,
        memory_limit_mb=request.memory_limit_mb,
    )


def _output_problem(output: str) -> str | None:
    if not _storable(output):
        return UNSTORABLE_OUTPUT
    if len(as_stdin(output)) > OUTPUT_MAX_LENGTH:
        return OUTPUT_TOO_LONG
    return None


def stderr_detail(result: JudgeResult) -> str | None:
    """The end of a failed run's stderr, for the teacher (their own code's)."""
    tail = (result.stderr_tail or "").strip()
    if not tail:
        return None
    return tail[-DETAIL_MAX_CHARS:]


def _mark_visible(proposals: list[Proposal], visible: int) -> None:
    """The first `visible` proposals that ran are visible, every other one hidden."""
    shown = 0
    for proposal in proposals:
        proposal.hidden = not (proposal.ok and shown < visible)
        if not proposal.hidden:
            shown += 1
