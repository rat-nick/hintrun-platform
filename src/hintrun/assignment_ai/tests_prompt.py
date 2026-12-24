"""The "tests" action's request, prompt and answer (FR-116, ticket 175, D69).

The LLM proposes inputs only (a name, why the input matters, the input), from the
assignment's title and text. It never sees the reference solution: the action runs the
solution on each input in the sandbox, and that output is the expected output. Nothing
the LLM says about outputs is read.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hintrun.llm import Prompt
from hintrun.testcases import INPUT_MAX_LENGTH

# Stored with each run (assignment_ai_runs.prompt_version): which prompt text ran.
TESTS_PROMPT_VERSION = "tests-v1"

# The existing tests shown to the LLM so "Predloži još" does not repeat them. Capped so a
# long test file cannot crowd out the text; the action still drops any proposal whose
# input equals an existing one, whatever the prompt showed.
EXISTING_IN_PROMPT = 30
EXISTING_INPUT_CHARS_IN_PROMPT = 300
# What the prompt asks a name to stay under: the table shows it in a narrow column.
# FR-5a's own limit (testcases.NAME_MAX_LENGTH) is what the action enforces.
NAME_CHARS_ASKED = 40


class ExistingTest(BaseModel):
    """A test the assignment already has, as the page copied it into the request."""

    model_config = ConfigDict(extra="forbid")

    name: str
    input: str


class TestsRequest(BaseModel):
    """What the page copies from the assignment into a "tests" run's request (176)."""

    model_config = ConfigDict(extra="forbid")
    __test__ = False  # a model, not a pytest test class

    title: str
    description: str
    language: str
    time_limit_ms: int
    memory_limit_mb: int
    # Runs in the sandbox; never in the prompt.
    reference_solution: str = Field(min_length=1)
    # One of assignment_ai.test_counts and assignment_ai.visible_counts.
    count: int
    visible: int
    edge_cases: bool
    existing: list[ExistingTest]


class ProposedInput(BaseModel):
    """One proposal of the LLM's answer. Extra keys are ignored, so an "expected" or
    "output" the model adds anyway is never read."""

    model_config = ConfigDict(extra="ignore")

    name: str
    why: str
    input: str


class ProposedInputs(BaseModel):
    """The LLM's answer. Its items are read one by one (`ProposedInput`), so one bad
    item costs that proposal, not the run."""

    model_config = ConfigDict(extra="ignore")

    tests: list[Any]


def tests_system(request: TestsRequest, language_label: str) -> str:
    """The system part of the prompt: the method, the rules and the answer's shape."""
    count = request.count
    if request.edge_cases:
        edges = (
            "- include the edge cases the text allows: the smallest input it permits, "
            "zeros, negative numbers, equal values, a single element, an empty list "
            "where the text allows one, and the largest numbers it allows (large "
            "values, not long inputs: as many values as the text allows would not fit "
            "the character limit below). When the text warns about a limit (a result "
            "too large for int, a range), one input whose answer really goes past it: "
            "work the answer out to be sure;"
        )
    else:
        edges = (
            "- use ordinary inputs like the text's example, of different sizes and "
            "values; the teacher asked for no edge cases (no empty input, no zeros "
            "unless the text's example has them, no extreme values);"
        )
    return f"""\
You propose test inputs for a programming assignment in a gymnasium class (students \
aged 15 to 18, writing {language_label}). You get the assignment's title and text as \
the students read them, and the tests the assignment already has. A student's program \
reads its input from standard input and prints its answer to standard output.

Propose exactly {count} new inputs. Expected outputs are not your job: the teacher's \
own solution runs on every input you propose, and its output becomes the expected \
output. So write no outputs, and propose only inputs the text clearly allows: an input \
outside the text's rules tests nothing the students were asked to handle.

The inputs together:
- follow the input format the text describes exactly: the order of the values, one \
per line or several on a line, as the text and its example show. A count in the input \
(such as n) always equals the number of values that follow it;
- tell a correct program from a wrong one: each catches at least one typical beginner \
mistake (a loop one step too short or too long, a wrong comparison such as < for <=, \
a wrong starting value such as a maximum that starts at 0 when every number is \
negative, a forgotten case the text mentions);
{edges}
- differ in what they test: no two inputs that every wrong program passes or fails \
together, and none that repeats an existing test's input;
- are small: at most {INPUT_MAX_LENGTH} characters each, a few lines that a teacher \
reads at a glance.

Answer with one JSON object and nothing else: no Markdown code fence, no text before \
or after it. The object has exactly one key, "tests": a list of {count} objects, each \
with exactly these keys:

- "name": a short name for the test, at most {NAME_CHARS_ASKED} characters, in the \
language and script of the assignment's text, saying what the input is (for example \
"svi brojevi negativni"). Every name differs from the others and from the existing \
tests' names.
- "why": one short sentence in the language and script of the assignment's text: \
which mistake this input catches.
- "input": the whole standard input, exactly as the program reads it, lines separated \
by \\n.
"""


def tests_user(request: TestsRequest) -> str:
    """The user part: the assignment's title and text and its existing tests. Built
    from those fields only: never the reference solution."""
    parts = [
        f"Title: {request.title}",
        f"Text:\n{request.description}",
        _existing_text(request.existing),
        f"Propose {request.count} new inputs.",
    ]
    return "\n\n".join(parts)


def tests_prompt(request: TestsRequest, language_label: str) -> Prompt:
    return Prompt(
        system=tests_system(request, language_label), user=tests_user(request)
    )


def _existing_text(existing: list[ExistingTest]) -> str:
    if not existing:
        return "Existing tests: none."
    shown = existing[:EXISTING_IN_PROMPT]
    lines = ["Existing tests (do not repeat their inputs or names):"]
    for test in shown:
        lines.append(f"- {test.name}: {_shown_input(test.input)}")
    if len(existing) > len(shown):
        lines.append(f"- and {len(existing) - len(shown)} more.")
    return "\n".join(lines)


def _shown_input(text: str) -> str:
    """An input on one line, as a JSON-like quoted string, cut when long."""
    if len(text) > EXISTING_INPUT_CHARS_IN_PROMPT:
        text = text[:EXISTING_INPUT_CHARS_IN_PROMPT] + "…"
    escaped = text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
    return f'"{escaped}"'
