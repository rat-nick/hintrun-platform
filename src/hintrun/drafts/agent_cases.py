"""Test-file edits the draft agent makes itself (FR-90, ticket 100): hidden cases get
their expected output from the reference solution, and a wrong solution's killing input
becomes a new hidden case. Pure functions on FR-5a's YAML, so they are tested apart from
the graph."""

from typing import Any

import yaml

from hintrun.drafts.queue import storable_text
from hintrun.judging import outputs_match
from hintrun.test_case_form import BlockStyleDumper
from hintrun.testcases import OUTPUT_MAX_LENGTH, parse_stdin_test_file

# The name of the one case in a probe file; it never reaches a draft.
PROBE_NAME = "probe"
# Outcomes after which a program's output is the whole of what it printed: it ran to the
# end within its limits ("failed" is only a wrong answer).
FINISHED = ("passed", "failed")
# Names for the cases the agent adds, per ui_language; a number makes each unique.
ADDED_CASE_NAMES = {"sr": "dodatni skriveni primer", "en": "extra hidden case"}


def usable_output(outcome: str, actual: str) -> bool:
    """Whether a run's output can be stored as an expected output: the program
    finished, and its output fits the test file (OUTPUT_MAX_LENGTH)."""
    return outcome in FINISHED and len(actual) <= OUTPUT_MAX_LENGTH


def same_output(first: str, second: str) -> bool:
    """The judge's comparison (D23), so a difference the judge forgives is none."""
    return outputs_match(first, second)


def with_outputs(cases_yaml: str, outputs: dict[str, str]) -> str:
    """The test file with the expected output of each case named in `outputs` set."""
    cases = _cases(cases_yaml)
    for case in cases:
        if case["name"] in outputs:
            case["expected_output"] = outputs[case["name"]]
    return _dump(cases)


def with_hidden_case(
    cases_yaml: str, stdin: str, expected_output: str, ui_language: str
) -> str:
    """The test file with one more hidden case, under a name no case has yet."""
    cases = _cases(cases_yaml)
    base = ADDED_CASE_NAMES.get(ui_language, ADDED_CASE_NAMES["en"])
    names = {case["name"] for case in cases}
    number = 1
    while f"{base} {number}" in names:
        number += 1
    cases.append(
        {
            "name": f"{base} {number}",
            "hidden": True,
            "input": as_stdin(stdin),
            "expected_output": expected_output,
        }
    )
    return _dump(cases)


def probe_file(stdin: str) -> str:
    """A one-case test file to learn what a program prints for `stdin`: its expected
    output is empty, so the run reports the program's own output."""
    return _dump(
        [
            {
                "name": PROBE_NAME,
                "hidden": True,
                "input": as_stdin(stdin),
                "expected_output": "",
            }
        ]
    )


def as_stdin(text: str) -> str:
    """Input as a program reads it: a non-empty input ends its last line."""
    if text and not text.endswith("\n"):
        return text + "\n"
    return text


def _cases(cases_yaml: str) -> list[dict[str, Any]]:
    # As the tools ran it (storable_text): a NUL the model wrote would stop YAML.
    text = storable_text(cases_yaml)
    return [case.model_dump() for case in parse_stdin_test_file(text).cases]


def _dump(cases: list[dict[str, Any]]) -> str:
    """FR-5a YAML in the form's style. Raises if the file would not read back as the
    same cases, so an edit can never store a file that means something else."""
    text = yaml.dump(
        {"cases": cases},
        Dumper=BlockStyleDumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    if _cases(text) != cases:
        raise RuntimeError("edited test file does not round-trip")
    return text
