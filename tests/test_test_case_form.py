import pytest

from hintrun.test_case_form import (
    MAX_FORM_ROWS,
    CaseProblem,
    CaseRow,
    find_problems,
    read_rows,
    rows_from_test_file,
    to_test_file,
)
from hintrun.testcases import (
    INPUT_MAX_LENGTH,
    MAX_CASES_PER_TEST_FILE,
    NAME_MAX_LENGTH,
    parse_stdin_test_file,
)


def form_for(rows: list[CaseRow]) -> dict[str, str]:
    """The form fields a browser sends for these rows."""
    form = {"case_count": str(len(rows))}
    for i, row in enumerate(rows):
        form[f"case-{i}-name"] = row.name
        form[f"case-{i}-input"] = row.input
        form[f"case-{i}-expected"] = row.expected_output
        if row.hidden:
            form[f"case-{i}-hidden"] = "on"
    return form


# --- reading the form ---


def test_read_rows_reads_every_field() -> None:
    rows = [CaseRow("a", True, "1\n2", "3"), CaseRow("b", False, "", "x")]
    assert read_rows(form_for(rows)) == rows


def test_read_rows_turns_browser_line_breaks_into_newlines() -> None:
    form = form_for([CaseRow("a", False, "1\r\n2", "3\r\n")])
    assert read_rows(form) == [CaseRow("a", False, "1\n2", "3\n")]


def test_read_rows_strips_the_name_but_not_the_input() -> None:
    form = form_for([CaseRow("  a  ", False, "  1  ", " 2")])
    assert read_rows(form) == [CaseRow("a", False, "  1  ", " 2")]


@pytest.mark.parametrize("count", ["", "abc", "-3"])
def test_read_rows_treats_a_bad_count_as_no_rows(count: str) -> None:
    assert read_rows({"case_count": count, "case-0-name": "a"}) == []


def test_read_rows_never_reads_more_than_the_form_limit() -> None:
    # A crafted case_count must not make the server build a huge list.
    assert len(read_rows({"case_count": "1000000"})) == MAX_FORM_ROWS


# --- problems ---


def test_valid_rows_have_no_problems() -> None:
    assert find_problems([CaseRow("a", False, "1", "1")]) == []


def test_blank_rows_are_ignored() -> None:
    rows = [CaseRow(), CaseRow("a", False, "1", "1"), CaseRow()]
    assert find_problems(rows) == []


def test_only_blank_rows_means_no_cases() -> None:
    assert find_problems([CaseRow(), CaseRow()]) == [CaseProblem(None, "no_cases")]


def test_a_hidden_row_without_a_name_is_not_blank() -> None:
    # Ticking "hidden" is input; the teacher must not lose it silently.
    assert find_problems([CaseRow(hidden=True)]) == [CaseProblem(0, "name_missing")]


def test_problems_point_at_the_form_row() -> None:
    rows = [CaseRow(), CaseRow("", False, "1", "1")]
    assert find_problems(rows) == [CaseProblem(1, "name_missing")]


def test_duplicate_names_are_reported_on_the_later_row() -> None:
    rows = [CaseRow("a", False, "1", "1"), CaseRow("a", False, "2", "2")]
    assert find_problems(rows) == [CaseProblem(1, "name_duplicate")]


def test_too_long_name_is_reported() -> None:
    rows = [CaseRow("a" * (NAME_MAX_LENGTH + 1), False, "1", "1")]
    assert find_problems(rows) == [CaseProblem(0, "name_too_long")]


def test_input_limit_counts_the_added_line_break() -> None:
    # The stored input gets a final "\n", so it must fit with it.
    at_limit = CaseRow("a", False, "x" * (INPUT_MAX_LENGTH - 1), "1")
    over = CaseRow("b", False, "x" * INPUT_MAX_LENGTH, "1")
    assert find_problems([at_limit, over]) == [CaseProblem(1, "input_too_long")]


def test_too_many_cases_is_reported() -> None:
    rows = [
        CaseRow(f"t{i}", False, "1", "1") for i in range(MAX_CASES_PER_TEST_FILE + 1)
    ]
    assert CaseProblem(None, "too_many_cases") in find_problems(rows)


def test_every_problem_is_reported_at_once() -> None:
    rows = [CaseRow("", False, "x" * 2000, "y" * 2000)]
    assert find_problems(rows) == [
        CaseProblem(0, "name_missing"),
        CaseProblem(0, "input_too_long"),
        CaseProblem(0, "expected_too_long"),
    ]


# --- the generated test file ---


def test_generated_file_passes_the_worker_validator() -> None:
    text = to_test_file([CaseRow("a", True, "1\n2", "3")])
    parsed = parse_stdin_test_file(text)
    assert [(c.name, c.hidden, c.input, c.expected_output) for c in parsed.cases] == [
        ("a", True, "1\n2\n", "3\n")
    ]


def test_blank_rows_are_left_out_of_the_file() -> None:
    text = to_test_file([CaseRow(), CaseRow("a", False, "1", "1")])
    assert [c.name for c in parse_stdin_test_file(text).cases] == ["a"]


@pytest.mark.parametrize(
    "value",
    [
        "5",  # YAML would read a bare 5 as a number
        "no",  # and a bare no as a boolean
        "null",
        "1.0",
        "- a",
        "# not a comment",
        "key: value",
        "trailing spaces   ",
        "\n\nleading blank lines",
        "tab\there",
        "ćirilica ђ и latinica š",
        '"quoted"',
        "a: b\n  - c\n---\n...",
    ],
)
def test_text_that_looks_like_yaml_stays_text(value: str) -> None:
    # The teacher never sees YAML, so nothing they type may be reinterpreted by it.
    text = to_test_file([CaseRow("case", False, value, value)])
    case = parse_stdin_test_file(text).cases[0]
    assert case.input == value + "\n"
    assert case.expected_output == value + "\n"


def test_empty_input_stays_empty() -> None:
    # A program that reads nothing gets an empty stdin, not a blank line.
    text = to_test_file([CaseRow("a", False, "", "hello")])
    assert parse_stdin_test_file(text).cases[0].input == ""


def test_multi_line_text_is_written_as_a_readable_block() -> None:
    text = to_test_file([CaseRow("a", False, "1\n2", "3")])
    assert "input: |" in text


def test_editing_and_saving_without_changes_keeps_the_cases() -> None:
    original = to_test_file(
        [CaseRow("a", True, "1\n2", "3"), CaseRow("b", False, "", "x\n\ny")]
    )
    resaved = to_test_file(rows_from_test_file(original))
    assert parse_stdin_test_file(resaved).cases == parse_stdin_test_file(original).cases


def test_rows_from_a_hand_written_file() -> None:
    hand_written = "cases:\n  - name: one\n    hidden: true\n    input: |\n      5\n    expected_output: |\n      5\n"
    assert rows_from_test_file(hand_written) == [CaseRow("one", True, "5", "5")]
