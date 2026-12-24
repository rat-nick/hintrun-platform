"""The "own_check" action's request, prompts and answers (FR-117, ticket 179, D69).

Three calls. The inputs come from the "tests" prompt (`tests_prompt`, ticket 175),
which sees the title and text only. The second solution is written from the title and
text alone, never seeing the teacher's code. Only when the two solutions print
different outputs does a last call see the teacher's code, next to the text and the
inputs they split on, to name the shared cause.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hintrun.assignment_ai.tests_prompt import TESTS_PROMPT_VERSION
from hintrun.llm import Prompt

# Stored with each run (assignment_ai_runs.prompt_version): the second solution's and
# the cause's prompt text, and the inputs prompt's own version after the slash.
OWN_CHECK_PROMPT_VERSION = f"own-check-v1/{TESTS_PROMPT_VERSION}"

# What the cause prompt asks the button's label to stay under ("Dopuni tekst: …").
ADDITION_LABEL_CHARS_ASKED = 40
# An output or crash message longer than this is cut in the cause prompt: the model
# needs to see how the outputs differ, not all of them.
OUTPUT_CHARS_IN_PROMPT = 300


class OwnCheckRequest(BaseModel):
    """What the page copies from the assignment into an "own_check" run's request
    (180): nothing else, so no test or student data can reach a prompt."""

    model_config = ConfigDict(extra="forbid")

    title: str
    description: str = Field(min_length=1)
    language: str
    time_limit_ms: int
    memory_limit_mb: int
    # Runs in the sandbox; only the cause prompt sees it.
    reference_solution: str = Field(min_length=1)


class SecondSolution(BaseModel):
    """The second solution's answer. "readings" is asked for so the model settles each
    open point before it writes code, and is never read."""

    model_config = ConfigDict(extra="ignore")

    code: str


class ProposedCause(BaseModel):
    """The cause's answer. Extra keys are ignored."""

    model_config = ConfigDict(extra="ignore")

    cause: str
    # The teacher's line to blame, 1-based; None when no single line is.
    line: Any = None
    # The sentence that makes the text say what the teacher's solution does; None when
    # the text already says the opposite plainly.
    addition: str | None = None
    addition_label: str | None = None
    # Words of the paragraph the addition goes at the end of; None: the text's end.
    after: str | None = None


# --- the second solution --------------------------------------------------------------


def solution_system(language_label: str, conventions: str) -> str:
    """The system part of the second solution's prompt: the method, the rules and the
    answer's shape. Never the teacher's code."""
    return f"""\
You solve a programming assignment for a gymnasium class (students aged 15 to 18) in \
{language_label}, from its title and text alone, exactly as a careful student would. \
The program reads its input from standard input and prints its answer to standard \
output.

{conventions}

Your program is an independent check of the teacher's own solution, which you do not \
see: both run on the same inputs, and where they print different things, the text may \
allow two readings. So:
- write the simplest direct program that does what the text says and still finishes \
within a few seconds on the largest inputs the text allows: brute force where those \
inputs allow it, a direct method otherwise, and no cleverness beyond what they need;
- read the text word by word and follow it literally. Where it leaves something open, \
take the reading its words most plainly say, not the one a typical task of this kind \
usually wants;
- handle every input the text allows, its edge cases included (zero, negative \
numbers, equal values, a single element, the largest values it allows);
- read the input exactly in the format the text describes, and print exactly what it \
asks, in its format, and nothing else (no request such as "Unesi n", no extra text).

Answer with one JSON object and nothing else: no Markdown code fence, no text before \
or after it. The object has exactly two keys, in this order:
- "readings": a list of short sentences, one per point the text leaves open (the \
range of the values, the input layout, rounding, empty input, ties, the output \
format), each saying how your program reads it. An empty list when nothing is open.
- "code": the whole program, as one string.
"""


def solution_user(request: OwnCheckRequest) -> str:
    """The user part: the assignment's title and text. Built from those fields only:
    never the reference solution."""
    return f"Title: {request.title}\n\nText:\n{request.description}"


def solution_prompt(
    request: OwnCheckRequest, language_label: str, conventions: str, temperature: float
) -> Prompt:
    return Prompt(
        system=solution_system(language_label, conventions),
        user=solution_user(request),
        temperature=temperature,
    )


# --- the cause ------------------------------------------------------------------------


def cause_system(addition_max_chars: int) -> str:
    """The system part of the cause's prompt."""
    return f"""\
You help a teacher of a gymnasium programming class check their own solution to an \
assignment before the students get it. A second program was written from the \
assignment's text alone, without seeing the teacher's solution, and both ran on the \
same inputs. On the inputs below they print different things. You get the text, the \
teacher's code with its line numbers, and those inputs with both outputs.

Find the one cause the differing inputs share, as the teacher would say it in plain \
words. Usually the text allows two readings and the two programs took different ones \
(negative numbers skipped or summed, a tie broken by the first or the last, a count \
that may be 0); sometimes the teacher's code has a mistake the text does not allow. \
You never declare either program right: the teacher decides whether to fix the \
solution or to make the text say what the solution does.

Write in the language of the assignment's text: English for an English text; for a \
Serbian text, Serbian in the text's script and its ekavian forms, addressing the \
teacher formally ("Vaše rešenje"). The examples below are for a Serbian text.

Answer with one JSON object and nothing else: no Markdown code fence, no text before \
or after it. The object has exactly these keys:
- "cause": two or three short sentences: what the teacher's solution does on these \
inputs, what the text says about it, and the two ways to settle it (for example \
"Vaše rešenje preskače negativne brojeve. Tekst kaže „celih brojeva”, pa se i \
negativni sabiraju. Ili je to greška u rešenju, ili tekst treba da kaže \
„pozitivnih”."). Name no variable the students would not know from the text.
- "line": the number of the line of the teacher's code that makes the difference, \
when one line does; null when no single line does, or the difference is not in the \
teacher's code.
- "addition": the sentence or two to add to the text so that it says plainly what \
the teacher's solution does, at most {addition_max_chars} characters, in the text's \
style, as a fact about the input or the output (for example "Sabiraju se samo \
pozitivni brojevi."); null when no addition can make the text agree with the \
solution without contradicting what the text already says.
- "addition_label": the addition in two to four words, at most \
{ADDITION_LABEL_CHARS_ASKED} characters, for a button "Dopuni tekst: …" (for \
example "samo pozitivni"); null when "addition" is null.
- "after": the addition goes at the end of the paragraph it belongs to, so name that \
paragraph: a few words of it copied exactly, character for character, that occur \
nowhere else in the text (never words of a sample input or of a code block); or null \
when the addition belongs at the end of the text.
"""


def cause_user(
    request: OwnCheckRequest, cases: list[tuple[str, str, str]], differing: int
) -> str:
    """The user part: the title, the text, the teacher's code with line numbers and
    the differing inputs, each with what the teacher's solution printed (or how it
    failed) and what the second one printed. Never the second solution's code."""
    parts = [
        f"Title: {request.title}",
        f"Text:\n{request.description}",
        f"Teacher's solution:\n{numbered(request.reference_solution)}",
        (
            f"The two programs differ on {differing} of the inputs. "
            f"The first {len(cases)} of them:"
        ),
    ]
    for k, (stdin, teacher, second) in enumerate(cases, start=1):
        parts.append(
            f"Input {k}:\n{_shown(stdin)}\n"
            f"Teacher's solution printed:\n{_shown(teacher)}\n"
            f"Second program printed:\n{_shown(second)}"
        )
    return "\n\n".join(parts)


def cause_prompt(
    request: OwnCheckRequest,
    cases: list[tuple[str, str, str]],
    differing: int,
    addition_max_chars: int,
) -> Prompt:
    return Prompt(
        system=cause_system(addition_max_chars),
        user=cause_user(request, cases, differing),
    )


def numbered(code: str) -> str:
    """The code with each line's number in front, as the form's editor counts them."""
    lines = code.split("\n")
    width = len(str(len(lines)))
    return "\n".join(
        f"{number:>{width}} | {line}" for number, line in enumerate(lines, start=1)
    )


def _shown(text: str) -> str:
    """A text as the prompt shows it: between lines that mark its ends, so an empty
    output or a trailing space is visible, cut when long."""
    if len(text) > OUTPUT_CHARS_IN_PROMPT:
        text = text[:OUTPUT_CHARS_IN_PROMPT] + "…"
    return f"<<<\n{text}\n>>>"
