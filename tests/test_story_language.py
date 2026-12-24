"""Which language a text is in, for the story opening (FR-119, ticket 193).

`restory_action.language_of` is `story_language.text_language` with the Serbian task
words as a sign of Serbian, the way the action calls it.
"""

import pytest

from hintrun.assignment_ai.restory_action import language_of, paragraphs, prose_language


@pytest.mark.parametrize(
    ("text", "language"),
    [
        # Assignment 69's paragraphs (production, 2026-12-24).
        (
            (
                "Na standardnom ulazu se zadaje n, a zatim n linija. Za svaki upit, "
                "ispisati ime i prezime Studenta koji je najbliži tom proseku."
            ),
            "sr-Latn",
        ),
        ("Ucitati studente u niz. Sta je prosek?", "sr-Latn"),
        ("Ана и Марко воде дневник одељења.", "sr-Cyrl"),
        ("Написати програм који исписује збир.", "sr-Cyrl"),
        (
            "Mia and Luka are on a school trip and they talk about the grades.",
            "en",
        ),
        ("Write a program that reads a line and prints the longest word.", "en"),
        # One opening each from the failed runs: English, "find" and "keep track".
        (
            "Luka wants to find the student whose grades keep track of the season.",
            "en",
        ),
        # Short Serbian tasks with few common words: its letters and task words count.
        ("Ispiši ulaz plus 1. Ulaz: broj n. Izlaz: rezultat.", "sr-Latn"),
        ("Ucitati n brojeva i ispisati najveci.", "sr-Latn"),
        ("Mila trči. Luka čeka.", "sr-Latn"),
    ],
)
def test_the_language_is_told_by_script_and_common_words(
    text: str, language: str
) -> None:
    assert language_of(text) == language


@pytest.mark.parametrize(
    "text",
    ["", "12 345", "Mila trci. Luka ceka.", "N = 5", "a i on to"],
    ids=["empty", "digits", "no_common_word", "formula", "words_of_both"],
)
def test_a_text_that_does_not_show_its_language_has_none(text: str) -> None:
    assert language_of(text) is None


def test_a_fenced_block_inside_a_paragraph_drops_only_its_own_lines() -> None:
    """No blank line around the fence: the paragraph's other lines are still prose."""
    text = (
        "Napisati program koji ucitava n i ispisuje zbir.\n```\nthe and of is\n```\n"
        "Na ulazu je broj n."
    )

    assert prose_language(paragraphs(text), 0) == "sr-Latn"


def test_code_pasted_without_a_fence_is_no_prose() -> None:
    """Its keywords (for, in, is, not, and, or) would otherwise make the text English."""
    text = "Ispisati brojeve.\nfor x in range(n): if x is not None and x or y: print(x)"

    assert prose_language(paragraphs(text), 0) == "sr-Latn"
