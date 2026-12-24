"""Reading an LLM's answer, the same way for every assignment AI action (FR-115)."""

import json
from typing import Any

from hintrun.results import NUL


def parsed_json(text: str) -> Any:
    """The answer's JSON value, read with the standard library: it keeps an escaped lone
    surrogate (pydantic's JSON reader refuses the whole answer for one), so the action
    can drop just the item that holds it (`exactly_storable`). Raises ValueError."""
    return json.loads(without_fence(text))


def without_fence(text: str) -> str:
    """The answer without a Markdown code fence around it: the prompts forbid one, and a
    model that adds one anyway still meant the JSON inside."""
    stripped = text.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        first_line_end = stripped.find("\n")
        if first_line_end != -1:
            return stripped[first_line_end + 1 : -3]
    return stripped


def one_line(text: str, max_chars: int) -> str:
    """The text on one line, its whitespace collapsed, cut with "…" past max_chars."""
    cleaned = " ".join(text.split())
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def exactly_storable(text: str) -> bool:
    """Whether the database stores the text as it is: no NUL and no lone surrogate.
    `queue.storable_json` would replace either, so the teacher would see another text
    than the model wrote."""
    if NUL in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True
