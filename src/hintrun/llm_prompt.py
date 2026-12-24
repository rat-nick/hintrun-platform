"""The prompt a teacher copies into any LLM to get test cases (FR-81, ticket 064).

hintrun calls no LLM. The text lives in templates/llm_test_prompt.txt; the limits and
the web example come from the code that validates uploads, so the prompt cannot
promise what the upload check refuses. The form's live values are filled in by the
browser: the page carries the prompt with placeholder tokens (`live=True`).
"""

from dataclasses import dataclass

from flask import render_template

from hintrun.testcases import (
    INPUT_MAX_LENGTH,
    MAX_CASES_PER_TEST_FILE,
    NAME_MAX_LENGTH,
    OUTPUT_MAX_LENGTH,
)
from hintrun.web_test_form import EXAMPLE_CASES

# One example per kind, each checked by a test against the real parser.
STDIN_EXAMPLE = """\
cases:
  - name: primer iz opisa
    input: |
      2
      3
    expected_output: |
      5
  - name: negativni brojevi
    hidden: true
    input: |
      -4
      1
    expected_output: |
      -3
  - name: nula
    hidden: true
    input: |
      0
      0
    expected_output: |
      0
"""
WEB_EXAMPLE = EXAMPLE_CASES

# The browser swaps these for the typed values (static/copy.js).
TOKENS = {
    "description": "⟦OPIS⟧",
    "solution": "⟦REŠENJE⟧",
    "sql": "⟦SQL⟧",
    "language": "⟦JEZIK⟧",
}


@dataclass(frozen=True)
class _Markers:
    """Around a part that exists only when its field is filled: nothing on the server
    (the part is simply left out), tokens in the live text for the browser to resolve."""

    live: bool

    def open(self, name: str) -> str:
        return f"⟦{name}⟧" if self.live else ""

    def close(self, name: str) -> str:
        return f"⟦/{name}⟧" if self.live else ""


def build_llm_prompt(
    *,
    kind: str,
    description: str,
    solution: str,
    language: str,
    database: str,
    want_solution: bool,
    live: bool = False,
) -> str:
    """The prompt for the form as it is. With live=True the typed fields become tokens
    and optional parts are wrapped in markers, so the browser can fill them in."""
    is_web = kind == "http"
    text = render_template(
        "llm_test_prompt.txt",
        kind=kind,
        description=TOKENS["description"] if live else description.strip(),
        solution=TOKENS["solution"] if live else solution.strip(),
        sql=(TOKENS["sql"] if live else database.strip()) if is_web else "",
        language=TOKENS["language"] if live else language,
        want_solution=want_solution,
        example=WEB_EXAMPLE if is_web else STDIN_EXAMPLE,
        max_rows=MAX_CASES_PER_TEST_FILE,
        name_max=NAME_MAX_LENGTH,
        io_max=INPUT_MAX_LENGTH,
        output_max=OUTPUT_MAX_LENGTH,
        m=_Markers(live),
    )
    return text.strip() + "\n"
