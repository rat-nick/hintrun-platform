"""Which language a text is written in, for the story opening (FR-119, ticket 193).

The assignments are Serbian (Latin or Cyrillic script) or English. The script is the
one most letters are written in; a Latin text is Serbian or English by which language's
signs it holds more of: common short words, and for Serbian its own letters and task
words. A text that holds neither, or as many of each, has no language here, and nothing
is decided from it.
"""

import re
import unicodedata
from typing import Literal

Language = Literal["sr-Latn", "sr-Cyrl", "en"]

# How the prompt and a refusal name each language.
LANGUAGE_NAMES: dict[Language, str] = {
    "sr-Latn": "Serbian in Latin script",
    "sr-Cyrl": "Serbian in Cyrillic script",
    "en": "English",
}

# Common short words of each language, none of them a word of the other: "a", "i",
# "on", "to", "one", "do" and "sam" are both Serbian and English and are left out.
# Serbian also without diacritics ("sta", "jos"), as some texts are typed.
_SERBIAN_WORDS = frozenset(
    {
        "je",
        "su",
        "se",
        "na",
        "da",
        "u",
        "od",
        "za",
        "sa",
        "iz",
        "po",
        "kod",
        "ili",
        "ne",
        "kao",
        "ali",
        "jer",
        "dok",
        "kada",
        "kad",
        "gde",
        "posle",
        "pre",
        "nakon",
        "zatim",
        "oko",
        "bez",
        "samo",
        "ima",
        "nije",
        "nisu",
        "bio",
        "bila",
        "bilo",
        "bili",
        "biti",
        "smo",
        "ste",
        "ga",
        "mu",
        "joj",
        "ih",
        "im",
        "koji",
        "koja",
        "koje",
        "svaki",
        "svaka",
        "svako",
        "sve",
        "svi",
        "ovaj",
        "ova",
        "ovo",
        "taj",
        "jedan",
        "jedna",
        "jedno",
        "još",
        "jos",
        "već",
        "vec",
        "što",
        "sto",
        "šta",
        "sta",
        "će",
        "ce",
        "može",
        "moze",
        "treba",
    }
)
_ENGLISH_WORDS = frozenset(
    {
        "the",
        "and",
        "of",
        "is",
        "are",
        "was",
        "were",
        "in",
        "for",
        "that",
        "with",
        "it",
        "as",
        "an",
        "by",
        "be",
        "at",
        "from",
        "this",
        "they",
        "their",
        "has",
        "have",
        "he",
        "she",
        "his",
        "her",
        "we",
        "you",
        "but",
        "not",
        "or",
        "which",
        "who",
        "will",
        "can",
        "into",
        "after",
        "before",
        "when",
        "there",
        "each",
        "every",
        "all",
        "what",
    }
)
_WORD = re.compile(r"\w+")
# Letters of Serbian Latin that English never writes.
_SERBIAN_LETTERS = frozenset("čćšžđ")


def _script_counts(text: str) -> tuple[int, int]:
    """How many of the text's letters are Latin and how many Cyrillic."""
    latin = cyrillic = 0
    for char in text:
        if not char.isalpha():
            continue
        name = unicodedata.name(char, "")
        if name.startswith("LATIN"):
            latin += 1
        elif name.startswith("CYRILLIC"):
            cyrillic += 1
    return latin, cyrillic


def text_language(text: str, *, serbian_signs: re.Pattern[str]) -> Language | None:
    """The text's language, or None when the text does not show it. Besides the common
    words, a word with č, ć, š, ž or đ and each match of `serbian_signs` (the Serbian
    task words, `restory_action`) count for Serbian: a short task ("Ucitati n brojeva
    i ispisati najveci.") holds few common words."""
    latin, cyrillic = _script_counts(text)
    if cyrillic > latin:
        return "sr-Cyrl"
    if latin == 0:
        return None
    words = _WORD.findall(text.lower())
    serbian = sum(
        1 for word in words if word in _SERBIAN_WORDS or _SERBIAN_LETTERS & set(word)
    )
    serbian += len(serbian_signs.findall(text))
    english = sum(1 for word in words if word in _ENGLISH_WORDS)
    if serbian > english:
        return "sr-Latn"
    if english > serbian:
        return "en"
    return None
