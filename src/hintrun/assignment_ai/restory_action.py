"""The "restory" action (FR-119, ticket 188): a new story opening for the assignment's
text, the task itself locked.

The text is split into paragraphs (`paragraphs`: blank lines end one, except inside a
fenced code block). The story is the run of leading paragraphs before the first one
that states the task. The model says which leading paragraphs are story and writes a
new opening; the server decides what it may call story (`story_ceiling`: never a
paragraph that holds code, a digit or a task word, never the last one) and builds the
new text itself: the opening, a blank line, then the request's own text from the first
locked paragraph on, so the task stays byte-identical whatever the model wrote.

One LLM call; an answer that is unreadable, marks more than the leading paragraphs it
may, or brings an opening that breaks a rule (among them: written in another language
than the text, `story_language`) is asked for again once, told which rule and what in
the answer broke it, and the second refusal ends the run with its class name
(`UnreadableAnswerError`, `LockedChangedError`, `OpeningRejectedError`). Nothing runs in
the sandbox.

Result: `{"opening", "replaced", "locked_at", "text", "attempts"}`: `replaced` is how
many leading paragraphs the opening replaces (0: it goes before the text), `locked_at`
the character offset into the request's description where the locked part starts (the
old story is everything before it), `text` the full new text, `attempts` the LLM calls
it took (1 or 2). Applying it is the page's (190).
"""

import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from hintrun.assignment_ai.answer import exactly_storable, one_line, parsed_json
from hintrun.assignment_ai.restory_prompt import (
    ProposedStory,
    RestoryRequest,
    restory_prompt,
)
from hintrun.assignment_ai.story_language import LANGUAGE_NAMES, Language, text_language
from hintrun.assignment_ai.tools import ActionTools

# How many times the model is asked: once, then once more after a refused answer.
MAX_ASKS = 2

# A line starting with one of these opens or closes a fenced code block.
_FENCES = ("```", "~~~")

# What states a task, in Serbian Latin: imperatives (each also with -te), the forms a
# task statement uses, and the words of its input, output and limits. Only these, not
# every form of a verb or noun: "Marko je napisao pismo" or "programerka" is story. A
# paragraph holding one is never story, and neither is an opening (the next "Promeni
# priču" would lock it). Each is matched in Latin, without diacritics and in Cyrillic
# (`_spellings`). "ulazi" and "izlazi" are left out: in a story they are the verb
# (Marko ulazi u školu).
_SERBIAN_IMPERATIVES = (
    "napiši",
    "ispiši",
    "učitaj",
    "izračunaj",
    "odredi",
    "nađi",
    "pronađi",
    "prebroj",
    "vrati",
    # Ticket 193: a real assignment opens "Definisati strukturu Student.", which the model
    # took for story every time and replaced.
    "definiši",
)
_SERBIAN_TASK_FORMS = (
    "definisati",
    "napisati",
    "ispisati",
    "učitati",
    "izračunati",
    "odrediti",
    "prebrojati",
    "ispisuje",
    "učitava",
    "izračunava",
    "koliko",
    "dat je",
    "data je",
    "dato je",
    "dati su",
    "date su",
    "ulaz",
    "ulaza",
    "ulazu",
    "ulazom",
    "ulazima",
    "izlaz",
    "izlaza",
    "izlazu",
    "izlazom",
    "izlazima",
)
# Matched with any ending: ulazni, izlaznom, ograničenja.
_SERBIAN_STEMS = ("ulazn", "izlazn", "ograničenj")
# "nađi" without diacritics is "nadi", which is also "u nadi da" (hoping), as a story
# says (ticket 193's replay): after "u" it is not the imperative. "Nadi najveci." stays
# a task.
_HOPING = "nadi"
_NOT_HOPING = r"(?<!\bu\s)nadi"
_ENGLISH_TASK_WORDS = (
    "define",
    "write",
    "print",
    "read",
    "compute",
    "find",
    "determine",
    "count",
    "return",
    "given",
    "how many",
    "input",
    "inputs",
    "output",
    "outputs",
    "constraint",
    "constraints",
)
# A single letter is a variable (n, N, x), except the one-letter words of Serbian and
# English: a, e, i, k, o, s, u.
_VARIABLE = "[b-df-hjl-np-rtv-z]"

_CYRILLIC = dict(
    zip(
        "abcčćdđefghijklmnoprsštuvzž",
        "абцчћдђефгхијклмнопрсштувзж",
        strict=True,
    )
)
_CYRILLIC_DIGRAPHS = {"lj": "љ", "nj": "њ", "dž": "џ"}
_WITHOUT_DIACRITICS = {"č": "c", "ć": "c", "š": "s", "ž": "z", "đ": "dj"}


def _cyrillic(latin: str) -> str:
    for digraph, letter in _CYRILLIC_DIGRAPHS.items():
        latin = latin.replace(digraph, letter)
    return "".join(_CYRILLIC.get(char, char) for char in latin)


def _spellings(latin: str) -> set[str]:
    """The word as a Serbian text may write it: Latin, Latin without diacritics (đ as
    dj or d) and Cyrillic."""
    plain = "".join(_WITHOUT_DIACRITICS.get(char, char) for char in latin)
    return {latin, plain, plain.replace("dj", "d"), _cyrillic(latin)}


def _alternatives(words: set[str]) -> str:
    # Longest first, so "ulazima" is tried before "ulaz"; a space is any whitespace.
    ordered = sorted(words, key=len, reverse=True)
    return "|".join(re.escape(word).replace(r"\ ", r"\s+") for word in ordered)


def _serbian_task_word_pattern() -> str:
    words: set[str] = set()
    for imperative in _SERBIAN_IMPERATIVES:
        words |= _spellings(imperative) | _spellings(imperative + "te")
    for form in _SERBIAN_TASK_FORMS:
        words |= _spellings(form)
    words.discard(_HOPING)
    stems: set[str] = set()
    for stem in _SERBIAN_STEMS:
        stems |= _spellings(stem)
    return f"(?:{_alternatives(words)})|{_NOT_HOPING}|(?:{_alternatives(stems)})\\w*"


def _task_word_pattern() -> str:
    english = _alternatives(set(_ENGLISH_TASK_WORDS))
    return f"(?:{english})|{_serbian_task_word_pattern()}|{_VARIABLE}"


_TASK_WORD = re.compile(
    # Not after an apostrophe: the "t" of "don't" is no variable.
    r"(?<![\w'’])(?:" + _task_word_pattern() + r")(?!\w)",  # noqa: RUF001 - quotes
    re.IGNORECASE,
)
# The Serbian task words alone: a sign of a Serbian text for `text_language`.
_SERBIAN_TASK_WORD = re.compile(
    r"(?<![\w'’])(?:" + _serbian_task_word_pattern() + r")(?!\w)",  # noqa: RUF001
    re.IGNORECASE,
)
_DIGIT = re.compile(r"\d")
# A paragraph that starts a Markdown list item, a block quote or an indented block: its
# following paragraphs may belong to it, so neither it nor they are story.
# A heading ("## Zadatak") starts the task's part of the text, so it stops the story too.
_MARKDOWN_BLOCK = re.compile(
    r" {0,3}(?:[-*+]|\d+[.)])(?:\s|$)| {0,3}>| {0,3}#{1,6}(?:\s|$)|    |\t"
)
# The end of a sentence: its mark(s), any closing quote or bracket, then a space or the
# end of the text. "3.5" is not one.
_SENTENCE_END = re.compile(r"[.!?…]+[\"'»”’“‟›)\]]*(?=\s|$)")  # noqa: RUF001 - quotes

# Why an answer was refused, told to the model when it is asked again: the rule, and
# for an opening what in it broke the rule, so the second answer can avoid exactly that.
_UNREADABLE = 'It was not the JSON object asked for, with "story" and "opening".'
_NOT_LEADING = "Its story list was not the leading paragraphs 1, 2, ... in order."
_PAST_CEILING = "It marked a locked paragraph as story."
_BLANK_OPENING = "Its opening was blank or held characters that cannot be stored."
_BLOCK_OPENING = (
    "Its opening started like a list item, a quote or a heading; start it with a "
    "plain sentence."
)
# An inline code span, removed before the text's language is read from its prose.
_CODE_SPAN = re.compile(r"`[^`]*`")
# A sign of a line of code (`_looks_like_code`).
_CODE_LINE = re.compile(r"[;{}=]|\w\(")


class UnreadableAnswerError(Exception):
    """The LLM's answer, twice, is not the JSON object the prompt asked for."""


class LockedChangedError(Exception):
    """The LLM marked, twice, a paragraph as story that the server keeps locked, or
    paragraphs that are not the leading ones."""


class OpeningRejectedError(Exception):
    """The LLM's opening, twice, broke a rule the server checks: blank, written in
    another language than the text, too many sentences or characters, or holding a
    digit, code or a task word."""


class _Refused(Exception):
    """One answer refused; `error` is what the run fails with if it is the last."""

    def __init__(self, error: type[Exception], because: str) -> None:
        super().__init__(because)
        self.error = error
        self.because = because


@dataclass(frozen=True)
class Paragraph:
    # Character offsets into the description: its first line's start, its last line's
    # end (before the line break).
    start: int
    end: int
    text: str
    # Holds a fence line or a line inside a fenced block.
    fenced: bool


def paragraphs(description: str) -> list[Paragraph]:
    """The description's paragraphs, in order. A blank line (only whitespace) outside a
    fenced code block ends one; a fenced block, blank lines and all, stays in one."""
    found: list[Paragraph] = []
    start: int | None = None
    end = 0
    fenced = False
    in_fence = False
    offset = 0
    for line in description.split("\n"):
        is_marker = line.lstrip().startswith(_FENCES)
        if not line.strip() and not in_fence:
            if start is not None:
                found.append(Paragraph(start, end, description[start:end], fenced))
                start = None
        else:
            if start is None:
                start, fenced = offset, False
            end = offset + len(line.rstrip("\r"))
            fenced = fenced or in_fence or is_marker
        if is_marker:
            in_fence = not in_fence
        offset += len(line) + 1
    if start is not None:
        found.append(Paragraph(start, end, description[start:end], fenced))
    return found


def holds_task(text: str) -> bool:
    """Whether the text holds code, a digit or a task word, so it is never story."""
    return task_marker(text) is not None


def task_marker(text: str) -> str | None:
    """What in the text makes it hold a task, said for the model ("the digit "1""), or
    None when nothing does."""
    if "`" in text or "~~~" in text:
        return "code (a backtick or ~~~)"
    if any(line.startswith(("    ", "\t")) for line in text.split("\n")):
        return "an indented line, which reads as code"
    digit = _DIGIT.search(text)
    if digit:
        return f'the digit "{digit.group()}"'
    word = _TASK_WORD.search(text)
    if word is None:
        return None
    found = word.group()
    if len(found) == 1:
        return f'the single letter "{found}", which reads as a variable name'
    return f'"{found}", a word that states a task'


def prose_language(found: list[Paragraph], ceiling: int) -> Language | None:
    """The language the opening must match: that of the prose of the paragraphs that
    stay (from the ceiling on). Never the story's that may be replaced, so an old story
    in another language does not decide it; when the paragraphs that stay show no
    language, there is none (no language line, no check)."""
    prose = [_prose_lines(paragraph.text) for paragraph in found[ceiling:]]
    return language_of("\n\n".join(prose))


def language_of(text: str) -> Language | None:
    """`text_language` with the Serbian task words as a sign of Serbian, so a short
    task ("Ucitati n brojeva i ispisati najveci.") shows its language too."""
    return text_language(text, serbian_signs=_SERBIAN_TASK_WORD)


def _prose_lines(text: str) -> str:
    """The paragraph without code: no fenced block (from a fence marker to its closing
    one), no indented line, no line that looks like code (`_looks_like_code`), and no
    inline code span."""
    kept: list[str] = []
    in_fence = False
    for line in text.split("\n"):
        if line.lstrip().startswith(_FENCES):
            in_fence = not in_fence
            continue
        if in_fence or line.startswith(("    ", "\t")) or _looks_like_code(line):
            continue
        kept.append(line)
    return _CODE_SPAN.sub(" ", "\n".join(kept))


def _looks_like_code(line: str) -> bool:
    """A line of code pasted without a fence: it holds ; { } or =, or a name directly
    followed by "(" (a call: print(x), range(n)). Prose seldom does ("niz ocena (1 do
    5)" has a space before the bracket); a prose line dropped by mistake only makes the
    language less likely to be told, never wrong."""
    return _CODE_LINE.search(line) is not None


def starts_block(text: str) -> bool:
    """Whether the text starts a Markdown list item, block quote, heading or indented
    block."""
    return _MARKDOWN_BLOCK.match(text) is not None


def story_ceiling(found: list[Paragraph]) -> int:
    """How many leading paragraphs may be story: those before the first one that is
    fenced, starts a Markdown block or holds code, a digit or a task word, and never
    every paragraph (the task needs one)."""
    ceiling = 0
    for paragraph in found[:-1]:
        text = paragraph.text
        if paragraph.fenced or starts_block(text) or holds_task(text):
            break
        ceiling += 1
    return ceiling


def sentence_count(text: str) -> int:
    """The sentences of the text: pieces between sentence ends that hold any text."""
    return sum(1 for piece in _SENTENCE_END.split(text) if piece.strip())


def run_restory_action(raw: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
    """The action registered as "restory" (`actions.ACTIONS`)."""
    request = RestoryRequest.model_validate(raw)
    config = tools.settings.assignment_ai
    theme = _theme(request.theme, config.restory_theme_max_chars)
    found = paragraphs(request.description)
    ceiling = story_ceiling(found)
    language = prose_language(found, ceiling)
    texts = [paragraph.text for paragraph in found]
    because: str | None = None
    error: type[Exception] = UnreadableAnswerError
    for attempt in range(1, MAX_ASKS + 1):
        prompt = restory_prompt(
            request,
            texts,
            ceiling,
            theme,
            because,
            language=language,
            max_sentences=config.restory_max_sentences,
            opening_max_chars=config.restory_opening_max_chars,
            temperature=config.restory_temperature,
        )
        answer = tools.llm.generate(prompt)
        try:
            replaced, opening = checked_answer(
                answer.text,
                ceiling,
                language=language,
                max_sentences=config.restory_max_sentences,
                opening_max_chars=config.restory_opening_max_chars,
            )
        except _Refused as e:
            because, error = e.because, e.error
            continue
        return restoried(request.description, found, replaced, opening, attempt)
    # The message is the model's last refusal, for a reader of the exception; the run
    # stores only the class name.
    raise error(because)


def checked_answer(
    text: str,
    ceiling: int,
    *,
    language: Language | None,
    max_sentences: int,
    opening_max_chars: int,
) -> tuple[int, str]:
    """How many leading paragraphs the answer replaces, and its opening on one line.
    `language` is the text's (`prose_language`): an opening in another one is refused;
    None checks no language. Raises _Refused with the error the run fails with if this
    was the last ask."""
    answer = _parsed(text)
    replaced = _replaced(answer.story, ceiling)
    opening = _opening(answer.opening, language, max_sentences, opening_max_chars)
    return replaced, opening


def restoried(
    description: str,
    found: list[Paragraph],
    replaced: int,
    opening: str,
    attempts: int,
) -> dict[str, Any]:
    """The result: the opening, then the description's own text from the first locked
    paragraph on, byte for byte."""
    locked_at = found[replaced].start
    separator = "\r\n\r\n" if "\r\n" in description else "\n\n"
    return {
        "opening": opening,
        "replaced": replaced,
        "locked_at": locked_at,
        "text": opening + separator + description[locked_at:],
        "attempts": attempts,
    }


def _theme(theme: str | None, max_chars: int) -> str | None:
    if theme is None or not theme.strip():
        return None
    return one_line(theme, max_chars)


def _parsed(text: str) -> ProposedStory:
    try:
        return ProposedStory.model_validate(parsed_json(text))
    except (ValueError, ValidationError):
        raise _Refused(UnreadableAnswerError, _UNREADABLE) from None


def _replaced(story: list[Any], ceiling: int) -> int:
    # bool is an int to Python; true is no paragraph number.
    if any(type(number) is not int for number in story):
        raise _Refused(LockedChangedError, _NOT_LEADING)
    if story != list(range(1, len(story) + 1)):
        raise _Refused(LockedChangedError, _NOT_LEADING)
    if len(story) > ceiling:
        raise _Refused(LockedChangedError, _PAST_CEILING)
    return len(story)


def _opening(
    opening: Any, language: Language | None, max_sentences: int, max_chars: int
) -> str:
    if not isinstance(opening, str) or not exactly_storable(opening):
        raise _Refused(OpeningRejectedError, _BLANK_OPENING)
    text = " ".join(opening.split())
    if not text:
        raise _Refused(OpeningRejectedError, _BLANK_OPENING)
    # Every rule the opening breaks, so the second ask can fix them all at once.
    broken = [
        problem
        for problem in (
            _language_problem(text, language),
            _task_problem(text),
            _BLOCK_OPENING if starts_block(text) else None,
            _length_problem(text, max_sentences, max_chars),
        )
        if problem is not None
    ]
    if broken:
        raise _Refused(OpeningRejectedError, " ".join(broken))
    return text


def _language_problem(text: str, language: Language | None) -> str | None:
    """An opening that shows another language than the text's. One that shows none
    (too short to tell) is let through: the teacher reads it before accepting."""
    if language is None:
        return None
    written_in = language_of(text)
    if written_in is None or written_in == language:
        return None
    return (
        f"Its opening was in {LANGUAGE_NAMES[written_in]}, but the text is in "
        f"{LANGUAGE_NAMES[language]}: write the opening in "
        f"{LANGUAGE_NAMES[language]}."
    )


def _task_problem(text: str) -> str | None:
    marker = task_marker(text)
    if marker is None:
        return None
    return (
        f"Its opening held {marker}; the server refuses that in an opening whatever "
        "it means there. Write the opening again without it and without any other "
        "word from the rules' lists."
    )


def _length_problem(text: str, max_sentences: int, max_chars: int) -> str | None:
    sentences = sentence_count(text)
    if sentences <= max_sentences and len(text) <= max_chars:
        return None
    return (
        f"Its opening had {sentences} sentences and {len(text)} characters; "
        f"at most {max_sentences} sentences and {max_chars} characters."
    )
