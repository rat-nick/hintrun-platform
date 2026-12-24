"""The test-case editor behind the assignment form (FR-5, FR-5a, D40).

Teachers fill in one row per case (name, hidden, input, expected output) and never see
YAML. The rows are turned into the same YAML test file the CLI accepts, and that file
is checked by parse_test_file, the worker's own validator, before it is stored. So the
worker still only ever receives a file that passed the strict schema.

Problems are stable codes; the words are chosen in the template (D30).
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import yaml

from hintrun.testcases import (
    EMPTY_STDIN_FILE,
    INPUT_MAX_LENGTH,
    MAX_CASES_PER_TEST_FILE,
    MAX_TEST_FILE_BYTES,
    NAME_MAX_LENGTH,
    OUTPUT_MAX_LENGTH,
    WebTestFileError,
    parse_stdin_test_file,
)

# A few spare rows over the case limit, so a teacher who goes one over sees the
# "too many cases" message instead of silently losing rows.
MAX_FORM_ROWS = MAX_CASES_PER_TEST_FILE + 5


@dataclass(frozen=True)
class CaseRow:
    """One row of the form, as typed. Input and output keep the teacher's text."""

    name: str = ""
    hidden: bool = False
    input: str = ""
    expected_output: str = ""

    def is_blank(self) -> bool:
        # An untouched row is ignored, so the form can always offer an empty one.
        return not (self.name or self.input or self.expected_output or self.hidden)


@dataclass(frozen=True)
class CaseProblem:
    row: int | None  # index into the form rows; None for a problem with all cases
    code: str


def read_rows(form: Mapping[str, str]) -> list[CaseRow]:
    """The case rows of a submitted form.

    Field names are case-<i>-name, case-<i>-hidden, case-<i>-input and
    case-<i>-expected, for i below case_count. A missing field reads as empty.
    """
    try:
        count = int(form.get("case_count", "0"))
    except ValueError:
        count = 0
    count = max(0, min(count, MAX_FORM_ROWS))

    rows = []
    for i in range(count):
        rows.append(
            CaseRow(
                name=form.get(f"case-{i}-name", "").strip(),
                hidden=form.get(f"case-{i}-hidden") == "on",
                input=_browser_text(form.get(f"case-{i}-input", "")),
                expected_output=_browser_text(form.get(f"case-{i}-expected", "")),
            )
        )
    return rows


def _browser_text(text: str) -> str:
    # Browsers send textarea line breaks as \r\n.
    return text.replace("\r\n", "\n")


def as_stdin(text: str) -> str:
    """Input and output end with a line break, like a file typed in an editor.

    A teacher types "3" in the box, and the program should read the line "3\\n", as
    it would from the keyboard. The examples in docs/examples do the same.
    """
    if text and not text.endswith("\n"):
        return text + "\n"
    return text


def find_problems(rows: list[CaseRow]) -> list[CaseProblem]:
    """Every problem in the cases, so the teacher can fix them all in one go.

    The limits are the ones in testcases.py; parse_test_file checks them again on the
    generated file, so this function only has to make the messages precise.
    """
    problems: list[CaseProblem] = []
    filled = [(i, row) for i, row in enumerate(rows) if not row.is_blank()]
    if not filled:
        return [CaseProblem(None, "no_cases")]
    if len(filled) > MAX_CASES_PER_TEST_FILE:
        problems.append(CaseProblem(None, "too_many_cases"))

    seen: set[str] = set()
    for i, row in filled:
        if row.name == "":
            problems.append(CaseProblem(i, "name_missing"))
        elif len(row.name) > NAME_MAX_LENGTH:
            problems.append(CaseProblem(i, "name_too_long"))
        elif row.name in seen:
            problems.append(CaseProblem(i, "name_duplicate"))
        seen.add(row.name)

        if len(as_stdin(row.input)) > INPUT_MAX_LENGTH:
            problems.append(CaseProblem(i, "input_too_long"))
        if len(as_stdin(row.expected_output)) > OUTPUT_MAX_LENGTH:
            problems.append(CaseProblem(i, "expected_too_long"))
    return problems


class BlockStyleDumper(yaml.SafeDumper):
    """Writes multi-line text as a `|` block, so the stored file reads like the
    hand-written examples. PyYAML falls back to a quoted string by itself when a
    block cannot represent the text exactly (for example trailing spaces)."""


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


BlockStyleDumper.add_representer(str, _represent_str)


def to_test_file(rows: list[CaseRow]) -> str:
    """The YAML test file for these rows. Call only when find_problems found none.

    Raises ValueError if the file does not pass parse_test_file, and RuntimeError if
    it parses to something other than what the teacher typed. Neither should happen;
    both are there so a bug here can never store a file that means something else.
    """
    cases: list[dict[str, Any]] = [
        {
            "name": row.name,
            "hidden": row.hidden,
            "input": as_stdin(row.input),
            "expected_output": as_stdin(row.expected_output),
        }
        for row in rows
        if not row.is_blank()
    ]
    if not cases:
        # No test yet (FR-114): not a file the sandbox could judge.
        return EMPTY_STDIN_FILE
    text = yaml.dump(
        {"cases": cases},
        Dumper=BlockStyleDumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    parsed = parse_stdin_test_file(text)
    if [case.model_dump() for case in parsed.cases] != cases:
        raise RuntimeError("generated test file does not round-trip")
    return text


def rows_from_test_file(test_file: str) -> list[CaseRow]:
    """The form rows for a stored test file, for the edit page.

    Raises testcases.WebTestFileError for a web file: the row editor is for stdin
    cases only (FR-74), and a web file's requests have no row to go in.

    The final line break is removed for display; as_stdin puts it back on save, so
    opening and saving an assignment does not change its file.
    """
    return [
        CaseRow(
            name=case.name,
            hidden=case.hidden,
            input=case.input.removesuffix("\n"),
            expected_output=case.expected_output.removesuffix("\n"),
        )
        for case in parse_stdin_test_file(test_file).cases
    ]


class PasteError(ValueError):
    """Pasted YAML that cannot become rows. The code picks the message (D30)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# LLMs wrap YAML in a fenced block; one surrounding fence is dropped.
_FENCE = re.compile(r"\A```[A-Za-z]*[ \t]*\n(.*?)\n?```\Z", re.DOTALL)


def rows_from_pasted_yaml(text: str) -> list[CaseRow]:
    """The rows for YAML a teacher pasted (FR-80), checked by parse_stdin_test_file,
    the one place that knows FR-5a's rules. Raises PasteError: "empty", "web" or
    "invalid" (bad YAML, wrong shape, or over a limit)."""
    text = _browser_text(text).strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1)
    if not text.strip():
        raise PasteError("empty")
    if len(text.encode()) > MAX_TEST_FILE_BYTES:
        raise PasteError("invalid")
    try:
        return rows_from_test_file(text)
    except WebTestFileError as e:
        raise PasteError("web") from e
    except (ValueError, RecursionError) as e:  # deep nesting overflows the parser
        raise PasteError("invalid") from e
