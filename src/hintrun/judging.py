"""How a program's answer is compared with what a case expects (D23, FR-74).

The worker judges with these, and the hint prompt marks the step that differs with
the same comparison (FR-78), so the model and the verdict never disagree.
"""

import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from hintrun.testcases import DbCheck, DbValue, Expect, HttpCase

# right: the answer matches; wrong: it does not; no_answer: there is nothing to compare.
Verdict = Literal["right", "wrong", "no_answer"]
# One step, or the db_check, on a web page.
Mark = Literal["passed", "failed"]


def outputs_match(actual: str, expected: str) -> bool:
    """Compare a student's output with the expected output by the D23 rules.

    Forgiven: `\\r\\n` vs `\\n`, trailing whitespace on each line, and blank
    lines at the end. Everything else is exact: case, inner spaces, number
    formatting, blank lines in the middle, and leading whitespace (indentation
    can be part of the required output). A lone `\\r` is not a line break.
    """

    return _normalised_lines(actual) == _normalised_lines(expected)


def _normalised_lines(text: str) -> list[str]:
    """The lines of a text as the D23 comparison sees them."""
    lines = list(map(str.rstrip, text.replace("\r\n", "\n").split("\n")))
    while lines and lines[-1] == "":
        lines = lines[:-1]
    return lines


def first_difference(actual: str, expected: str) -> int | None:
    """The 1-based number of the first line where the two texts differ by the same
    rules as outputs_match, or None when they match. A text that stops early differs
    at the line after its last one."""
    actual_lines = _normalised_lines(actual)
    expected_lines = _normalised_lines(expected)
    for number, (a, e) in enumerate(zip(actual_lines, expected_lines, strict=False), 1):
        if a != e:
            return number
    if len(actual_lines) == len(expected_lines):
        return None
    return min(len(actual_lines), len(expected_lines)) + 1


class HarnessResponse(BaseModel):
    status: int
    # Every header the app sent, each value in order (057's contract).
    headers: dict[str, list[str]]
    text: str


class HarnessAnswer(BaseModel):
    """The harness's answer line. Strict, so 1 stays an int and 1.0 a float."""

    model_config = ConfigDict(strict=True)

    responses: list[HarnessResponse]
    db_rows: list[list[DbValue]] | None
    db_error: str | None
    truncated: bool


@dataclass(frozen=True)
class StepVerdict:
    """One step as the page shows it: passed or failed, or None when the step has no
    `expect` (it is shown as sent). `differs` names what did not match: "status",
    "json", "text", or "header:<name in lower case>"."""

    mark: Mark | None
    differs: tuple[str, ...] = ()


@dataclass(frozen=True)
class CaseVerdict:
    """Everything the judge decided about one web case. The worker's outcome and the
    pages' marks both come from here, so they cannot disagree."""

    verdict: Verdict
    # None when there is nothing to compare (no readable answer): no marks then.
    answer: HarnessAnswer | None
    steps: list[StepVerdict]
    # The db_check's own mark; None without a db_check or without a result for it.
    db_mark: Mark | None


def case_verdict(case: HttpCase, output: str) -> CaseVerdict:
    """Judge every step and the db_check, each on its own, so a step after a failed
    one still gets its mark.

    Only what a step names is compared: `status` exactly, `json` as data
    (same_data), `text` by outputs_match (D23), and each named header by name,
    case-insensitively, matching when one of its values is exactly the expected one.
    A db_check needs its rows exactly, in order; a check query that failed after the
    steps (the app dropped or renamed the table) is a wrong answer.
    """
    answer = read_answer(case, output)
    if answer is None:
        return CaseVerdict("no_answer", None, [], None)
    steps = [
        step_verdict(step.expect, response)
        for step, response in zip(case.steps, answer.responses, strict=True)
    ]
    db_mark: Mark | None = None
    if case.db_check is not None and not (
        answer.db_error is None and answer.db_rows is None
    ):
        db_mark = "passed" if db_rows_match(case.db_check, answer) else "failed"
    if any(step.mark == "failed" for step in steps):
        verdict: Verdict = "wrong"
    elif case.db_check is None:
        verdict = "right"
    elif db_mark is None:
        verdict = "no_answer"
    else:
        verdict = "right" if db_mark == "passed" else "wrong"
    return CaseVerdict(verdict, answer, steps, db_mark)


def http_verdict(case: HttpCase, output: str) -> Verdict:
    """The worker's verdict on a web case: see case_verdict."""
    return case_verdict(case, output).verdict


def step_verdict(expect: Expect | None, response: HarnessResponse) -> StepVerdict:
    if expect is None:
        return StepVerdict(None)
    differs = response_differences(expect, response)
    return StepVerdict("failed" if differs else "passed", differs)


def read_answer(case: HttpCase, output: str) -> HarnessAnswer | None:
    """The harness's answer for this case, or None when there is none to compare: no
    readable line, or not one response per step."""
    try:
        answer = HarnessAnswer.model_validate_json(output.strip())
    except ValidationError:
        return None
    if len(answer.responses) != len(case.steps):
        return None
    return answer


def db_rows_match(db_check: DbCheck, answer: HarnessAnswer) -> bool:
    """Whether the db_check's query returned exactly the expected rows."""
    if answer.db_error is not None or answer.db_rows is None:
        # A check query that failed after the steps: the app dropped or renamed the
        # table.
        return False
    if answer.truncated:
        # Rows are cut last, so a cut answer may hold only some of them, and a prefix
        # (or none) could equal what is expected. The responses filled the output
        # limit: that is the app's doing.
        return False
    return same_data(answer.db_rows, db_check.rows)


def response_matches(expect: Expect, response: HarnessResponse) -> bool:
    return not response_differences(expect, response)


def response_differences(expect: Expect, response: HarnessResponse) -> tuple[str, ...]:
    """What in the response does not match the expectation, in the order of the parts:
    "status", "json", "text", then "header:<name in lower case>" for each header."""
    differs: list[str] = []
    if expect.status is not None and response.status != expect.status:
        differs.append("status")
    if expect.expects_json and not _json_matches(expect.json_body, response.text):
        differs.append("json")
    if expect.text is not None and not outputs_match(response.text, expect.text):
        differs.append("text")
    for name, value in (expect.headers or {}).items():
        if value not in header_values(response, name):
            differs.append(f"header:{name.lower()}")
    return tuple(differs)


def header_values(response: HarnessResponse, name: str) -> list[str]:
    """Every value the app sent under this header name, in any letter case, in order."""
    return [
        value
        for sent_name, values in response.headers.items()
        if sent_name.lower() == name.lower()
        for value in values
    ]


def _json_matches(expected: Any, text: str) -> bool:
    try:
        body = json.loads(text)
    except (ValueError, RecursionError):
        # RecursionError: a body nested thousands deep (only a hostile app sends
        # one) is no match, not a crash of the judge.
        return False
    return same_data(body, expected)


def same_data(actual: Any, expected: Any) -> bool:
    """Equal as JSON data and type-strict: `true` is not `1`, `1` is not `1.0`.

    Key order does not matter, list order does.
    """
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            same_data(actual[key], expected[key]) for key in expected
        )
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            same_data(a, e) for a, e in zip(actual, expected, strict=True)
        )
    return bool(actual == expected)
