"""The "clarity" action (FR-117, ticket 178): the places where the assignment's text
allows two readings, each with a short addition that settles it.

One LLM call (`clarity_prompt`) on the title and text; nothing runs in the sandbox. The
result is `{"entries": [...], "dropped": {...}, "anchors_dropped": k}`. Each entry is
`{"title", "why", "field", "addition", "after", "insert_at"}`: `field` is the field
the addition goes into ("tekst", the only one a hand-written assignment has), `after`
the words of the text the model placed it by, and `insert_at` where it goes: a
character offset into the request's description, the end of the paragraph holding
`after`. Both are None when the addition goes at the end of the text. An empty list is
a valid result: the text has nothing to clarify. Applying an entry is the page's (180).
"""

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from hintrun.assignment_ai.answer import exactly_storable, one_line, parsed_json
from hintrun.assignment_ai.clarity_prompt import (
    ClarityRequest,
    ProposedEntries,
    ProposedEntry,
    clarity_prompt,
)
from hintrun.assignment_ai.tools import ActionTools, UnknownLanguageError

# The field an addition goes into: a hand-written assignment has one text.
TEXT_FIELD = "tekst"

# Shown as one bold line and one or two sentences; a longer one is cut, not dropped.
TITLE_MAX_CHARS = 120
WHY_MAX_CHARS = 400

# A line starting with one of these opens or closes a fenced code block.
_FENCES = ("```", "~~~")


class UnreadableAnswerError(Exception):
    """The LLM's answer is not the JSON object the prompt asked for."""


def run_clarity_action(raw: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
    """The action registered as "clarity" (`actions.ACTIONS`)."""
    request = ClarityRequest.model_validate(raw)
    settings = tools.settings
    label = None
    if request.language is not None:
        profile = settings.languages.get(request.language)
        if profile is None:
            raise UnknownLanguageError()
        label = profile.label
    config = settings.assignment_ai
    prompt = clarity_prompt(
        request,
        label,
        config.clarity_max_entries,
        config.clarity_addition_max_chars,
    )
    answer = tools.llm.generate(prompt)
    return pick_entries(
        answer.text,
        request.description,
        max_entries=config.clarity_max_entries,
        addition_max_chars=config.clarity_addition_max_chars,
    )


def pick_entries(
    text: str, description: str, *, max_entries: int, addition_max_chars: int
) -> dict[str, Any]:
    """The run's result from the LLM's answer, in the answer's order. Entries dropped,
    by why: `invalid` (not a title, why and addition, a blank one, or text the database
    would change), `too_long` (an addition over addition_max_chars), `duplicate` (an
    earlier entry's addition, or one the text already holds) and `over_count` (past
    max_entries). `anchors_dropped` counts entries kept at the end of the text because
    the text does not hold their `after` exactly once outside a fenced block
    (`paragraph_end`). Raises UnreadableAnswerError."""
    answer = _parsed(text)
    dropped = {"invalid": 0, "too_long": 0, "duplicate": 0, "over_count": 0}
    anchors_dropped = 0
    seen = {_compared(description)}
    entries: list[dict[str, Any]] = []
    for item in answer.entries:
        proposed = _proposed(item)
        if proposed is None:
            dropped["invalid"] += 1
            continue
        addition = proposed.addition.replace("\r\n", "\n").strip()
        if len(addition) > addition_max_chars:
            dropped["too_long"] += 1
            continue
        compared = _compared(addition)
        if any(compared in earlier for earlier in seen):
            dropped["duplicate"] += 1
            continue
        if len(entries) == max_entries:
            dropped["over_count"] += 1
            continue
        seen.add(compared)
        insert_at = paragraph_end(proposed.after, description)
        if proposed.after is not None and proposed.after.strip() and insert_at is None:
            anchors_dropped += 1
        entries.append(
            {
                "title": one_line(proposed.title, TITLE_MAX_CHARS),
                "why": one_line(proposed.why, WHY_MAX_CHARS),
                "field": TEXT_FIELD,
                "addition": addition,
                "after": None if insert_at is None else (proposed.after or "").strip(),
                "insert_at": insert_at,
            }
        )
    return {"entries": entries, "dropped": dropped, "anchors_dropped": anchors_dropped}


def _parsed(text: str) -> ProposedEntries:
    try:
        return ProposedEntries.model_validate(parsed_json(text))
    except (ValueError, ValidationError):
        raise UnreadableAnswerError() from None


def _proposed(item: Any) -> ProposedEntry | None:
    """The item as an entry, or None when it is not one the page can show."""
    try:
        proposed = ProposedEntry.model_validate(item)
    except ValidationError:
        return None
    texts = [proposed.title, proposed.why, proposed.addition]
    if not all(text.strip() for text in texts):
        return None
    if not all(exactly_storable(text) for text in [*texts, proposed.after or ""]):
        return None
    return proposed


def _compared(text: str) -> str:
    """Text as two additions are compared: whitespace and case do not matter."""
    return " ".join(text.split()).casefold()


@dataclass(frozen=True)
class _Line:
    start: int
    # Where the line's text ends: before its line break and any trailing whitespace.
    text_end: int
    blank: bool
    # A fence's own ``` or ~~~ line, or a line between two of them.
    fenced: bool


def _lines(description: str) -> list[_Line]:
    lines = []
    start = 0
    in_fence = False
    for raw in description.split("\n"):
        is_marker = raw.lstrip().startswith(_FENCES)
        fenced = in_fence or is_marker
        if is_marker:
            in_fence = not in_fence
        text = raw.rstrip()
        lines.append(
            _Line(
                start=start,
                text_end=start + len(text),
                blank=not text,
                fenced=fenced,
            )
        )
        start += len(raw) + 1
    return lines


def paragraph_end(after: str | None, description: str) -> int | None:
    """Where the addition goes, as a character offset into the description: the end of
    the paragraph that holds `after`, never right after the quoted words, so words that
    stop mid-sentence ("Korak 1.", a sentence that wraps to the next line) cannot split
    one. A paragraph is a run of lines with text, outside a fenced code block, ended by
    a blank line, a fence or the end of the text. None (the addition goes at the end of
    the text) when the text does not hold `after` exactly once, or holds it in a fenced
    block (a sample input is no place for an addition)."""
    if after is None:
        return None
    words = after.strip()
    if not words or description.count(words) != 1:
        return None
    start = description.index(words)
    end = start + len(words)
    lines = _lines(description)
    touched = [
        k for k, line in enumerate(lines) if line.start < end and start <= line.text_end
    ]
    if any(lines[k].fenced for k in touched):
        return None
    last = touched[-1]
    while last + 1 < len(lines):
        following = lines[last + 1]
        if following.blank or following.fenced:
            break
        last += 1
    return lines[last].text_end
