"""The draft agent's own test-file edits (FR-90, ticket 100): pure functions on FR-5a's
YAML, no graph."""

import pytest

from hintrun.drafts.agent_cases import (
    PROBE_NAME,
    as_stdin,
    probe_file,
    same_output,
    usable_output,
    with_hidden_case,
    with_outputs,
)
from hintrun.drafts.stub import STUB_CASES_YAML
from hintrun.testcases import INPUT_MAX_LENGTH, OUTPUT_MAX_LENGTH, parse_stdin_test_file


def cases(cases_yaml: str) -> dict[str, tuple[bool, str, str]]:
    return {
        case.name: (case.hidden, case.input, case.expected_output)
        for case in parse_stdin_test_file(cases_yaml).cases
    }


def test_with_outputs_sets_only_the_named_cases() -> None:
    edited = with_outputs(STUB_CASES_YAML, {"large": "42\n"})

    assert cases(edited)["large"] == (True, "1000000 2000000\n", "42\n")
    before, after = cases(STUB_CASES_YAML), cases(edited)
    assert {k: v for k, v in after.items() if k != "large"} == {
        k: v for k, v in before.items() if k != "large"
    }


def test_with_hidden_case_adds_one_under_a_free_name() -> None:
    once = with_hidden_case(STUB_CASES_YAML, "5 6", "11\n", "en")
    twice = with_hidden_case(once, "7 8", "15\n", "en")

    assert cases(twice)["extra hidden case 1"] == (True, "5 6\n", "11\n")
    assert cases(twice)["extra hidden case 2"] == (True, "7 8\n", "15\n")
    assert len(cases(twice)) == len(cases(STUB_CASES_YAML)) + 2


def test_with_hidden_case_names_it_in_the_text_language() -> None:
    edited = with_hidden_case(STUB_CASES_YAML, "1 1", "2\n", "sr")

    assert "dodatni skriveni primer 1" in cases(edited)


def test_a_probe_file_has_one_hidden_case_with_an_empty_expected_output() -> None:
    assert cases(probe_file("3\n1 2 3")) == {PROBE_NAME: (True, "3\n1 2 3\n", "")}


def test_a_probe_input_too_long_for_a_case_is_refused() -> None:
    with pytest.raises(ValueError):
        probe_file("1" * (INPUT_MAX_LENGTH + 1))


def test_as_stdin_ends_a_non_empty_input_with_a_newline() -> None:
    assert (as_stdin("5"), as_stdin("5\n"), as_stdin("")) == ("5\n", "5\n", "")


@pytest.mark.parametrize(
    ("outcome", "actual", "usable"),
    [
        ("passed", "1\n", True),
        ("failed", "1\n", True),
        ("failed", "x" * OUTPUT_MAX_LENGTH, True),
        ("failed", "x" * (OUTPUT_MAX_LENGTH + 1), False),
        ("error", "1\n", False),
        ("tle", "", False),
    ],
)
def test_usable_output_needs_a_finished_run_and_an_output_that_fits(
    outcome: str, actual: str, usable: bool
) -> None:
    assert usable_output(outcome, actual) is usable


def test_same_output_forgives_what_the_judge_forgives() -> None:
    assert same_output("4  \n\n", "4\n")
    assert not same_output("4\n", "5\n")


def test_a_nul_the_model_wrote_is_edited_as_the_tools_ran_it() -> None:
    # The tools run storable_text(cases_yaml), where a NUL is the NUL symbol; raw, it
    # would stop YAML and fail a draft whose reference had passed (code review).
    with_nul = STUB_CASES_YAML.replace("name: small", "name: sm\x00all")

    edited = with_outputs(with_nul, {"large": "42\n"})

    assert cases(edited)["sm␀all"] == (False, "1 2\n", "3\n")
