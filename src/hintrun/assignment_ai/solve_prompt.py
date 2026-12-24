"""The "solve" action's request, prompt and answer (FR-120, ticket 189, D69).

The LLM reads the assignment's title, its text, the example from step 2 and the limits,
and writes one reference solution in the assignment's language. It never sees the
teacher's solution, a test other than the example, or anything about a student. After
a solution that did not build or failed the example, it is asked once more with its
previous program and what went wrong.
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hintrun.llm import Prompt

# Stored with each run (assignment_ai_runs.prompt_version): which prompt text ran.
SOLVE_PROMPT_VERSION = "solve-v1"

# An output, an expected output or an error longer than this is cut in what the retry
# is told about the failed attempt (the example itself is always whole): the model needs to see how the run went wrong, not all of it.
SHOWN_CHARS_IN_PROMPT = 600


class SolveExample(BaseModel):
    """The example from step 2: the first visible test, as the students see it."""

    model_config = ConfigDict(extra="forbid")

    input: str
    output: str


class SolveRequest(BaseModel):
    """What the page copies from the assignment into a "solve" run's request (190):
    nothing else, so no solution, hidden test or student data can reach the prompt."""

    model_config = ConfigDict(extra="forbid")

    title: str
    description: str = Field(min_length=1)
    language: str
    time_limit_ms: int
    memory_limit_mb: int
    # None: step 2 has no visible test, so nothing to check the solution against.
    example: SolveExample | None = None

    @field_validator("description")
    @classmethod
    def _has_text(cls, description: str) -> str:
        if not description.strip():
            raise ValueError("the text is blank")
        return description


class SolvedAnswer(BaseModel):
    """The LLM's answer. Extra keys are ignored."""

    model_config = ConfigDict(extra="ignore")

    code: str


def solve_system(language_label: str, conventions: str, style_example: str) -> str:
    """The system part: how the class writes the language, what a teacher's solution
    looks like, and the answer's shape."""
    return f"""\
You write the reference solution of a programming assignment for a gymnasium class \
(students aged 15 to 18) in {language_label}, from its title and text. The teacher \
reads it and may show it to the class, and its output on the tests becomes their \
expected output, so it must be right. The program reads its input from standard input \
and prints its answer to standard output.

{conventions}

Write the solution a good teacher would write for this class:
- correct on every input the text allows, its edge cases included (zero, negative \
numbers, equal values, a single element, the largest values it allows);
- clear: the plain method a student of this class can follow, with names that say \
what a value holds; a more efficient method only where the largest inputs the text \
allows need it to finish within the limits given;
- a short comment only where a step is not obvious, in the language of the \
assignment's text (for a Serbian text, Serbian in its script and ekavian forms);
- reading the input exactly in the format the text describes, and printing exactly \
what it asks, in its format, and nothing else (no request such as "Unesi n", no extra \
text);
- where the text leaves something open, taking the reading its words most plainly \
say. When an example is given, the program prints exactly its output for its input.

A solution of another task (read n, then n integers, print the largest), as the class \
writes it:

{style_example}
Answer with one JSON object and nothing else: no Markdown code fence, no text before \
or after it. The object has exactly one key:
- "code": the whole program, as one string.
"""


def solve_user(request: SolveRequest, failure: str | None) -> str:
    """The user part: the title, the text, the example and the limits, built from those
    fields only; after a failed attempt, what went wrong with it."""
    parts = [f"Title: {request.title}", f"Text:\n{request.description}"]
    if request.example is not None:
        parts.append(
            "The example (the program must print this output for this input):\n"
            f"Input:\n{delimited(request.example.input)}\n"
            f"Output:\n{delimited(request.example.output)}"
        )
    parts.append(
        f"Limits for one test: {request.time_limit_ms} ms of time and "
        f"{request.memory_limit_mb} MB of memory."
    )
    if failure is not None:
        parts.append(f"{failure}\n\nWrite the program again, fixing that.")
    return "\n\n".join(parts)


def solve_prompt(
    request: SolveRequest,
    language_label: str,
    conventions: str,
    style_example: str,
    failure: str | None,
    *,
    temperature: float,
) -> Prompt:
    return Prompt(
        system=solve_system(language_label, conventions, style_example),
        user=solve_user(request, failure),
        temperature=temperature,
    )


def shown(text: str, *, keep_end: bool = False) -> str:
    """What went wrong, for the retry: `delimited`, cut when long, from the start when
    its end matters (a traceback's last line names the error)."""
    if len(text) > SHOWN_CHARS_IN_PROMPT:
        if keep_end:
            text = "…" + text[-SHOWN_CHARS_IN_PROMPT:]
        else:
            text = text[:SHOWN_CHARS_IN_PROMPT] + "…"
    return delimited(text)


def delimited(text: str) -> str:
    """A text between lines that mark its ends, so an empty output or a trailing space
    is visible. Never cut: the example is bounded by the test file's limits, and the
    program must print all of it."""
    return f"<<<\n{text}\n>>>"
