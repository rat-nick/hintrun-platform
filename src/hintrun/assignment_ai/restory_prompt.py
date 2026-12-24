"""The "restory" action's request, prompt and answer (FR-119, ticket 188, D69).

The LLM reads the assignment's title and its text, split into numbered paragraphs, and
answers which leading paragraphs are the story (possibly none) and a new story opening.
It never sees a solution, a test or anything about a student. What it may call story
is bounded by the server (`restory_action.story_ceiling`), and the rest of the text is
taken from the request, never from the answer.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hintrun.assignment_ai.story_language import Language
from hintrun.llm import Prompt
from hintrun.testcases import TestKind

# Stored with each run (assignment_ai_runs.prompt_version): which prompt text ran.
# v2 (ticket 193): the text's language named in the user part, the refusal says what
# in the opening broke which rule.
RESTORY_PROMPT_VERSION = "restory-v2"


class RestoryRequest(BaseModel):
    """What the page copies from the assignment into a "restory" run's request (190):
    nothing else, so no solution, test or student data can reach the prompt."""

    model_config = ConfigDict(extra="forbid")

    title: str
    description: str = Field(min_length=1)
    # How the assignment is tested: the prompt says what a task paragraph looks like.
    kind: TestKind
    # What the teacher typed as a theme ("sport", "svemir"); None or blank: no theme.
    theme: str | None = None

    @field_validator("description")
    @classmethod
    def _has_text(cls, description: str) -> str:
        if not description.strip():
            raise ValueError("the text is blank")
        return description


class ProposedStory(BaseModel):
    """The LLM's answer. Extra keys are ignored."""

    model_config = ConfigDict(extra="ignore")

    # The numbers (from 1) of the paragraphs the model reads as story.
    story: list[Any]
    opening: Any


_STDIN_SETTING = """\
The students write a program that reads its input from standard input and prints its \
answer; hidden tests check it."""

_HTTP_SETTING = """\
The students write a small web application; hidden tests send it HTTP requests."""


def restory_system(kind: TestKind, max_sentences: int, opening_max_chars: int) -> str:
    """The system part of the prompt: the method, the rules and the answer's shape."""
    setting = _STDIN_SETTING if kind == "stdin" else _HTTP_SETTING
    return f"""\
You write the story opening of a programming assignment for a gymnasium class \
(students aged 15 to 18). {setting}

The teacher's text is given in numbered paragraphs. It may open with a story (a short \
scene that makes the task concrete), then states the task: what the program must do, \
its input, its output, its limits and examples. You change only the story. The task \
stays exactly as the teacher wrote it: the server copies every paragraph from the \
first one that is not story on, and you never write any of it.

Do two things:
1. Decide which leading paragraphs are story: paragraph 1, then 2 and so on, up to the \
first paragraph that states the task or any part of it. A paragraph that says what to \
compute, read or print, or names any value the task uses, is task, not story. Only the \
paragraphs the text marks as possible story may be story; when in doubt, it is task. \
The text may have no story at all: then the list is empty and your opening goes \
before paragraph 1.
2. Write a new story opening that leads into the first task paragraph:
- at most {max_sentences} sentences and {opening_max_chars} characters, one paragraph;
- a scene from everyday life of students that age; when a theme is given, set it in \
that theme; the theme only colours the story, never the task;
- no real brands, products, companies, games, clubs or people (no famous names; \
invent ordinary first names when you need people);
- no hint of the solution: no method, algorithm, formula, data structure or trick, \
nothing about how to compute the answer;
- no digits and no numbers written as words, no code, no example values, no \
single-letter names, no list or quote marks, no commands to the reader (napiši, \
ispiši, učitaj, izračunaj, odredi, pronađi, prebroj, vrati, definiši; write, print, \
read, compute, find, determine, count, return, define) and none of the task's \
phrases: koliko, \
dat je / data je / dati su / date su, how many, given, ulaz, ulazni, izlaz, izlazni, \
ograničenja, input, output, constraints. The server refuses an opening that holds \
any word of these two lists in any meaning, also where it states no task ("koliko je \
lepo" is refused too), so leave them out entirely. A character may write or count in \
the past ("Marko je napisao pismo"): that is story;
- no abbreviations ending in a full stop;
- never restate or change the task; the task paragraphs follow your opening as they are.

Write the opening in the language of the text, never in the language of these \
instructions when the text's is another: English for an English text; for a Serbian \
text, Serbian in the text's script (Latin or Cyrillic) and its ekavian forms. The \
message names the text's language when the server could tell it; an opening in \
another language is refused.

Answer with one JSON object and nothing else: no Markdown code fence, no text before or \
after it. The object has exactly two keys:
- "story": the list of the story paragraphs' numbers, in order from 1 (for example \
[1, 2]), or [] when the text has no story.
- "opening": the new opening, as one paragraph of text.
"""


# Said last before any refusal, closest to where the model starts writing: the replays
# of ticket 193 got English openings for a Serbian text from the general rule alone.
_LANGUAGE_LINES: dict[Language, str] = {
    "sr-Latn": (
        "The text is in Serbian, Latin script. Write the opening in Serbian, in Latin "
        "script, with ekavian forms (for example mleko, lepo, deca), not in English."
    ),
    "sr-Cyrl": (
        "The text is in Serbian, Cyrillic script. Write the opening in Serbian, in "
        "Cyrillic script, with ekavian forms, not in Latin script and not in English."
    ),
    "en": "The text is in English. Write the opening in English.",
}


def restory_user(
    request: RestoryRequest,
    paragraphs: list[str],
    ceiling: int,
    theme: str | None,
    refused_because: str | None,
    *,
    language: Language | None,
) -> str:
    """The user part: the title, the theme, the numbered paragraphs and how many of
    them may be story, the text's language when it is known; after a refused answer,
    why it was refused."""
    numbered = "\n\n".join(
        f"[{number}] {text}" for number, text in enumerate(paragraphs, start=1)
    )
    if ceiling == 0:
        may_be_story = (
            "No paragraph may be story: each one states part of the task. Answer "
            'with "story": [] and an opening that goes before paragraph 1.'
        )
    else:
        may_be_story = (
            f"Only paragraphs 1 to {ceiling} may be story. From paragraph "
            f"{ceiling + 1} on the text is locked: it holds code, a number or "
            "words that state the task."
        )
    parts = [
        f"Title: {request.title}",
        f"Theme: {theme}" if theme else "Theme: none (choose a fitting everyday one)",
        may_be_story,
        f"Text:\n{numbered}",
    ]
    if language is not None:
        parts.append(_LANGUAGE_LINES[language])
    if refused_because:
        parts.append(
            f"Your previous answer was refused: {refused_because} Answer again, "
            "following every rule."
        )
    return "\n\n".join(parts)


def restory_prompt(
    request: RestoryRequest,
    paragraphs: list[str],
    ceiling: int,
    theme: str | None,
    refused_because: str | None,
    *,
    language: Language | None,
    max_sentences: int,
    opening_max_chars: int,
    temperature: float,
) -> Prompt:
    return Prompt(
        system=restory_system(request.kind, max_sentences, opening_max_chars),
        user=restory_user(
            request, paragraphs, ceiling, theme, refused_because, language=language
        ),
        temperature=temperature,
    )
