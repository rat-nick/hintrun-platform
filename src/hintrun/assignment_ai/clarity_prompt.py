"""The "clarity" action's request, prompt and answer (FR-117, ticket 178, D69).

The LLM reads the assignment's title and text as the students read them, and names the
places where two students could read the text two ways, each with a short addition
that settles it. It never sees a solution, a test or anything about a student, and it
never rewrites the text: the teacher adds an addition, edits it first or ignores it
(180).
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hintrun.llm import Prompt
from hintrun.testcases import TestKind

# Stored with each run (assignment_ai_runs.prompt_version): which prompt text ran.
CLARITY_PROMPT_VERSION = "clarity-v1"

# What the prompt asks a title to stay under: the page shows it as one bold line. The
# action cuts a longer one at TITLE_MAX_CHARS.
TITLE_CHARS_ASKED = 80


class ClarityRequest(BaseModel):
    """What the page copies from the assignment into a "clarity" run's request (180):
    nothing else, so no solution, test or student data can reach the prompt."""

    model_config = ConfigDict(extra="forbid")

    title: str
    description: str = Field(min_length=1)
    # How the assignment is tested: it picks the setting and the usual places. Its own,
    # not its language's: at step 1 a web assignment may still have the default
    # reference language.
    kind: TestKind
    # The language's profile, for the prompt's "writing <label>" only; None leaves the
    # language out.
    language: str | None


class ProposedEntry(BaseModel):
    """One place of the LLM's answer. Extra keys are ignored."""

    model_config = ConfigDict(extra="ignore")

    title: str
    why: str
    addition: str
    # Words of the paragraph the addition goes at the end of; None: the text's end.
    after: str | None = None


class ProposedEntries(BaseModel):
    """The LLM's answer. Its items are read one by one (`ProposedEntry`), so one bad
    item costs that entry, not the run."""

    model_config = ConfigDict(extra="ignore")

    entries: list[Any]


# The usual places two readings hide, by how the assignment is tested (FR-117 names the
# stdin ones: limits, input layout, rounding, empty input, ties, output format).
_STDIN_SETTING = """\
A student's program reads its input from standard input and prints its answer to \
standard output; a test gives it one input and compares what it prints with the \
expected output, line by line."""

_STDIN_PLACES = """\
- limits: how small and how large each count and value can be (can n be 0? can the \
numbers be negative? how large can a sum or a product get: in C and C++ it may not fit \
an int);
- input layout: several values on one line or one per line, what separates them, \
whether a count comes first, whether lines may hold extra spaces;
- rounding: how many decimal places, rounded or cut, and whether 2 prints as 2 or 2.00;
- empty input: no values at all, n = 0, an empty line or an empty word, and what the \
program prints then;
- ties: several values equally large or equally good, and which of them (the first, \
the last, all of them) the program prints;
- output format: the exact words, separators and order, upper or lower case, one line \
or several, any text around the answer."""

_HTTP_SETTING = """\
A student's program is a small web application; a test sends it HTTP requests and \
checks the status, the page's text and what it stores."""

_HTTP_PLACES = """\
- limits: how long a field may be, which values it accepts, how many items a page \
lists;
- requests: each page's address and method, the names of the form's fields;
- rounding: how many decimal places a number on the page shows;
- empty input: an empty or missing field, an empty list, and what the page answers \
then (which status, which message);
- ties: several items equally ranked, and in which order the page lists them;
- output format: the exact text a test looks for, the status of each answer, where a \
form sends the browser after it is sent."""


def clarity_system(
    kind: TestKind, label: str | None, max_entries: int, addition_max_chars: int
) -> str:
    """The system part of the prompt: the method, the rules and the answer's shape."""
    if kind == "stdin":
        setting, places = _STDIN_SETTING, _STDIN_PLACES
    else:
        setting, places = _HTTP_SETTING, _HTTP_PLACES
    writing = f", writing {label}" if label else ""
    return f"""\
You check the text of a programming assignment for a gymnasium class (students aged \
15 to 18{writing}). The students read only this text. {setting} Most tests are hidden \
from the students.

Find the places where two careful students could read the text two ways and so write \
programs that behave differently, where a hidden test would pass one and fail the \
other although both followed the text. For each place, propose a short addition that \
settles it. You never rewrite the text: the teacher adds your sentence as it is, edits \
it first or ignores it, and the rest of the text stays as it is.

Go through these usual places, in this order:
{places}

For each place, look for the words of the text that settle it. A place the text \
settles, even in other words, has nothing to report; neither has a place that does not \
apply (rounding when every value is a whole number). A count or value with no range \
given is always unsettled: tests may use 0, negative or large values. Report a place \
only when you can name an input a test could give on which two fair readings of the \
text print different outputs. Do not report style, spelling, grammar, difficulty, a \
missing example (the students see the first visible test as the example), a missing \
explanation of how to solve the task, or a doubt the text answers. When in doubt, \
leave it out: the teacher reads every entry. A clear text has nothing to report, and \
then the list is empty. Report at most {max_entries} places, the one most likely to \
fail a correct student first.

Write "title", "why" and "addition" in the language of the assignment's text: English \
for an English text; for a Serbian text, Serbian in the text's script and its ekavian \
forms. The examples below are for a Serbian text.

Answer with one JSON object and nothing else: no Markdown code fence, no text before \
or after it. The object has exactly two keys:

- "checks": an object with one key per usual place, named as in the list above. Its \
value is the text's words that settle the place, copied, or "does not apply", or null \
when the text leaves it open.
- "entries": a list of at most {max_entries} objects, one per place left open that \
passes the test above (or none), each with exactly these keys:
  - "title": what is unclear, at most {TITLE_CHARS_ASKED} characters (for example \
"Nije rečeno koliki mogu biti n i brojevi").
  - "why": one or two short sentences: the two readings, and what a student who picks \
the other one gets.
  - "addition": the sentence or two to add to the text, at most {addition_max_chars} \
characters, in the text's style. Pick the reading the text most likely means (its \
example, the usual school convention, the simplest program) and state it plainly, as a \
fact about the input or the output (for example "Svaki broj je u posebnom redu."). \
Never repeat or rephrase what the text already says.
  - "after": the addition goes at the end of the paragraph it belongs to, so name \
that paragraph: a few words of it copied exactly, character for character, that \
occur nowhere else in the text (never words of a sample input or of a code block); \
or null when the addition belongs at the end of the text.
"""


def clarity_user(request: ClarityRequest) -> str:
    """The user part: the assignment's title and text, nothing else."""
    return f"Title: {request.title}\n\nText:\n{request.description}"


def clarity_prompt(
    request: ClarityRequest,
    label: str | None,
    max_entries: int,
    addition_max_chars: int,
) -> Prompt:
    return Prompt(
        system=clarity_system(request.kind, label, max_entries, addition_max_chars),
        user=clarity_user(request),
    )
