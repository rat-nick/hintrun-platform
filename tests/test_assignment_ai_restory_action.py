"""The "restory" action (FR-119, ticket 188): a new story opening, the task locked by the
server, from one LLM call (two after a refused answer) on the title and text.

Most tests call the action with the fake provider; the last ones go through the worker
and the database.
"""

import json
import random
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, cast

import psycopg
import pytest
from pydantic import ValidationError
from sandbox_helpers import REPO_CONFIG
from test_assignment_ai_runs import (
    new_assignment_without_check,
    run_of,
    run_round,
    teacher_of,
)

from hintrun.assignment_ai import job
from hintrun.assignment_ai.actions import ACTIONS
from hintrun.assignment_ai.queue import queue_ai_run
from hintrun.assignment_ai.restory_action import (
    LockedChangedError,
    OpeningRejectedError,
    UnreadableAnswerError,
    holds_task,
    paragraphs,
    run_restory_action,
    sentence_count,
    story_ceiling,
)
from hintrun.assignment_ai.restory_prompt import RESTORY_PROMPT_VERSION
from hintrun.assignment_ai.tools import ActionTools, AiRunSandbox
from hintrun.config import Settings, load_settings
from hintrun.fake_llm import FakeLLM
from hintrun.llm import LLMResult

STORY = "Ana i Marko pripremaju školsku priredbu. Gosti stižu iz cele zemlje."
STORY_TWO = "Spisak gostiju je dugačak i niko ne može da ga pročita."
TASK = "Napiši program koji učitava imena gostiju i ispisuje ih po abecedi."
INPUT = "Ulaz: u prvom redu je broj n, zatim n imena, svako u svom redu."
OUTPUT = "Izlaz: imena po abecedi, svako u svom redu."
DESCRIPTION = f"{STORY}\n\n{STORY_TWO}\n\n{TASK}\n\n{INPUT}\n\n{OUTPUT}"
LOCKED = f"{TASK}\n\n{INPUT}\n\n{OUTPUT}"
OPENING = (
    "Mila i Luka spremaju turnir u odbojci. Prijave stižu sa svih strana. "
    "Treba ih srediti pre subote."
)


@pytest.fixture
def settings() -> Settings:
    return load_settings(REPO_CONFIG)


def request(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "Spisak gostiju",
        "description": DESCRIPTION,
        "kind": "stdin",
        "theme": None,
    }
    return base | changes


def answer(story: Any, opening: Any = OPENING, **extra: Any) -> LLMResult:
    return answer_text(json.dumps({"story": story, "opening": opening, **extra}))


def answer_text(text: str) -> LLMResult:
    return LLMResult(
        text=text, input_tokens=500, output_tokens=120, model="fake", latency_ms=1
    )


class NoSandbox:
    """The restory action runs nothing."""

    def run(self, **_: Any) -> None:
        raise AssertionError("the restory action must not use the sandbox")


def tools_with(settings: Settings, llm: FakeLLM) -> ActionTools:
    return ActionTools(
        llm=llm,
        sandbox=cast(AiRunSandbox, NoSandbox()),
        progress=lambda progress: None,
        settings=settings,
    )


def call(
    settings: Settings, *answers: LLMResult, **changes: Any
) -> tuple[dict[str, Any], FakeLLM]:
    llm = FakeLLM(list(answers))
    return run_restory_action(request(**changes), tools_with(settings, llm)), llm


def refused(
    settings: Settings, *answers: LLMResult, **changes: Any
) -> tuple[type[BaseException], FakeLLM]:
    llm = FakeLLM(list(answers))
    with pytest.raises(Exception) as raised:
        run_restory_action(request(**changes), tools_with(settings, llm))
    return raised.type, llm


# --- the request and the prompt -------------------------------------------------------


def test_the_action_is_registered_as_restory_with_its_prompt_version() -> None:
    assert ACTIONS["restory"].run is run_restory_action
    assert ACTIONS["restory"].prompt_version == RESTORY_PROMPT_VERSION == "restory-v2"


def test_the_prompt_numbers_the_paragraphs_and_says_which_may_be_story(
    settings: Settings,
) -> None:
    _, llm = call(settings, answer([1, 2]))

    [prompt] = llm.prompts
    assert prompt.user == (
        "Title: Spisak gostiju\n\n"
        "Theme: none (choose a fitting everyday one)\n\n"
        "Only paragraphs 1 to 2 may be story. From paragraph 3 on the text is "
        "locked: it holds code, a number or words that state the task.\n\n"
        f"Text:\n[1] {STORY}\n\n[2] {STORY_TWO}\n\n[3] {TASK}\n\n[4] {INPUT}\n\n"
        f"[5] {OUTPUT}\n\n"
        "The text is in Serbian, Latin script. Write the opening in Serbian, in Latin "
        "script, with ekavian forms (for example mleko, lepo, deca), not in English."
    )
    assert prompt.temperature == settings.assignment_ai.restory_temperature == 0.9


def test_the_prompt_states_the_rules_of_the_opening(settings: Settings) -> None:
    _, llm = call(settings, answer([1, 2]))

    system = llm.prompts[0].system
    assert "at most 4 sentences and 600 characters" in system
    assert "no real brands, products, companies, games, clubs or people" in system
    assert "no hint of the solution" in system
    assert "the theme only colours the story, never the task" in system
    assert "The task stays exactly as the teacher wrote it" in system
    assert "standard input" in system


def test_a_web_assignment_gets_the_web_setting(settings: Settings) -> None:
    _, llm = call(settings, answer([1, 2]), kind="http")

    system = llm.prompts[0].system
    assert "HTTP requests" in system
    assert "standard input" not in system


def test_a_theme_goes_into_the_prompt_on_one_line_and_cut(settings: Settings) -> None:
    long_theme = "svemir\n i " + "zvezde " * 40

    _, llm = call(settings, answer([1, 2]), theme=long_theme)

    theme_line = llm.prompts[0].user.split("\n\n")[1]
    assert theme_line.startswith("Theme: svemir i zvezde zvezde")
    assert len(theme_line) == len("Theme: ") + 120
    assert theme_line.endswith("…")


def test_a_blank_theme_is_no_theme(settings: Settings) -> None:
    _, llm = call(settings, answer([1, 2]), theme="  \n ")

    assert "Theme: none" in llm.prompts[0].user


def test_a_theme_changes_only_the_opening(settings: Settings) -> None:
    result, _ = call(settings, answer([1, 2]), theme="sport")

    assert result["text"] == f"{OPENING}\n\n{LOCKED}"


@pytest.mark.parametrize(
    "changes",
    [
        {"reference_solution": "print(1)"},
        {"student_id": 7},
        {"description": "  \n\n "},
        {"kind": "python"},
    ],
    ids=["solution", "student", "blank_text", "bad_kind"],
)
def test_a_request_with_anything_but_title_text_kind_and_theme_is_refused(
    settings: Settings, changes: dict[str, Any]
) -> None:
    llm = FakeLLM([])

    with pytest.raises(ValidationError):
        run_restory_action(request(**changes), tools_with(settings, llm))

    assert llm.prompts == []


def test_the_prompt_holds_only_the_title_theme_and_text(settings: Settings) -> None:
    """No student data can reach it: the request has no other field, and the prompt
    holds nothing the request does not."""
    _, llm = call(settings, answer([1, 2]), theme="sport")

    user = llm.prompts[0].user
    for paragraph in (STORY, STORY_TWO, TASK, INPUT, OUTPUT):
        user = user.replace(paragraph, "")
    assert "Spisak gostiju" in user
    assert "sport" in user


# --- the result -----------------------------------------------------------------------


def test_the_opening_replaces_the_story_and_the_rest_is_the_requests_own(
    settings: Settings,
) -> None:
    result, llm = call(settings, answer([1, 2]))

    assert len(llm.prompts) == 1
    assert result == {
        "opening": OPENING,
        "replaced": 2,
        "locked_at": DESCRIPTION.index(TASK),
        "text": f"{OPENING}\n\n{LOCKED}",
        "attempts": 1,
    }


def test_a_text_without_a_story_gets_the_opening_before_it(settings: Settings) -> None:
    result, llm = call(settings, answer([]), description=LOCKED)

    assert "No paragraph may be story" in llm.prompts[0].user
    assert (result["replaced"], result["locked_at"]) == (0, 0)
    assert result["text"] == f"{OPENING}\n\n{LOCKED}"


def test_fewer_story_paragraphs_than_allowed_keeps_the_others(
    settings: Settings,
) -> None:
    result, _ = call(settings, answer([1]))

    assert result["replaced"] == 1
    assert result["text"] == f"{OPENING}\n\n{STORY_TWO}\n\n{LOCKED}"


def test_the_models_own_copy_of_the_task_is_never_used(settings: Settings) -> None:
    changed = LOCKED.replace("abecedi", "dužini")

    result, _ = call(settings, answer([1, 2], text=f"{OPENING}\n\n{changed}"))

    assert result["text"].endswith(LOCKED)
    assert "dužini" not in result["text"]


def test_windows_line_breaks_are_kept_and_the_opening_follows_them(
    settings: Settings,
) -> None:
    description = DESCRIPTION.replace("\n", "\r\n") + "  \r\n"

    result, _ = call(settings, answer([1, 2]), description=description)

    locked = description[description.index(TASK) :]
    assert result["text"] == f"{OPENING}\r\n\r\n{locked}"


def test_the_opening_is_one_paragraph(settings: Settings) -> None:
    result, _ = call(settings, answer([1, 2], "  Mila trči.\n\nLuka   čeka.  "))

    assert result["opening"] == "Mila trči. Luka čeka."


# --- the lock: refused answers --------------------------------------------------------


def test_a_refused_answer_is_asked_again_once_with_why(settings: Settings) -> None:
    result, llm = call(settings, answer([1, 2, 3]), answer([1, 2]))

    assert result["attempts"] == 2
    assert result["text"] == f"{OPENING}\n\n{LOCKED}"
    first, second = llm.prompts
    assert "refused" not in first.user
    assert second.user.startswith(first.user)
    assert second.user.endswith(
        "Your previous answer was refused: It marked a locked paragraph as story. "
        "Answer again, following every rule."
    )


@pytest.mark.parametrize(
    "story",
    [[2], [1, 3], [2, 1], [1, 1], [0, 1], [True], ["1"], [1.0]],
    ids=["not_first", "gap", "reversed", "repeated", "zero", "bool", "text", "float"],
)
def test_story_that_is_not_the_leading_paragraphs_fails_locked_changed(
    settings: Settings, story: list[Any]
) -> None:
    error, llm = refused(settings, answer(story), answer(story))

    assert error is LockedChangedError
    assert len(llm.prompts) == 2
    assert "not the leading paragraphs" in llm.prompts[1].user


LOCKED_PARAGRAPHS = {
    "fence": "Ovako izgleda:\n```\nana\n\nmarko\n```",
    "indented": "Ovako:\n    ana\n    marko",
    "backticks": "Koristi `sorted` samo jednom.",
    "number": "Gostiju ima 12 i svi stižu zajedno.",
    "letter_N": "Svaki gost ima ime duže od N slova.",
    "letter_n": "Tu je niz od n reči.",
    "ulaz": "Ulaz čine imena gostiju.",
    "izlaz": "Na izlazu je spisak.",
    "ogranicenja": "Ograničenja su blaga.",
    "ogranicenja_ascii": "Ogranicenja su blaga.",
    "ulaz_cyrillic": "Улаз чине имена гостију.",
    "ulazni": "Ulazni podaci sadrže imena.",
    "izlaznom": "U izlaznom fajlu je najduža reč.",
    "ulazne": "Ulazne vrednosti su pozitivne.",
    "ulaznih_cyrillic": "Опис улазних података.",
    "napisi": "Napiši program za goste.",
    "napisite_ascii": "Napisite program za goste.",
    "napisi_cyrillic": "Напиши програм за госте.",
    "ucitaj_ispisi": "Učitaj imena i ispiši najduže.",
    "izracunaj": "Izračunaj prosek.",
    "odredi": "Odredi najdužu reč.",
    "pronadji": "Pronađi najduže ime.",
    "nadji_ascii": "Nadji najduze ime.",
    "prebroj": "Prebroj goste.",
    "vrati": "Vrati najduže ime.",
    "koliko": "Koliko gostiju stiže?",
    "koliko_cyrillic": "Колико гостију стиже?",
    "dat_je": "Dat je spisak imena.",
    "date_su": "Date su   reči sa spiska.",
    "napisati": "Potrebno je napisati spisak.",
    "ispisuje": "Spisak ispisuje najduže ime.",
    "input": "The input holds the guests' names.",
    "output": "Output the names.",
    "constraints": "Constraints are mild.",
    "print": "Print the longest word.",
    "find": "Find the longest name.",
    "how_many": "How many guests arrive?",
    "given": "Given the guests' names, pick the longest.",
}


@pytest.mark.parametrize(
    "locked_paragraph",
    list(LOCKED_PARAGRAPHS.values()),
    ids=list(LOCKED_PARAGRAPHS),
)
def test_story_that_marks_a_locked_paragraph_fails_locked_changed(
    settings: Settings, locked_paragraph: str
) -> None:
    """The second paragraph holds code, a number or a task word: only the first may be
    story, whatever the model says."""
    description = f"{STORY}\n\n{locked_paragraph}\n\n{TASK}"

    error, llm = refused(
        settings, answer([1, 2]), answer([1, 2]), description=description
    )

    assert error is LockedChangedError
    assert "Only paragraphs 1 to 1 may be story" in llm.prompts[0].user


def test_marking_every_paragraph_as_story_fails_locked_changed(
    settings: Settings,
) -> None:
    """The task needs a paragraph: a text with no task word still keeps its last one."""
    description = f"{STORY}\n\n{STORY_TWO}"

    error, _ = refused(
        settings, answer([1, 2]), answer([1, 2]), description=description
    )

    assert error is LockedChangedError


@pytest.mark.parametrize(
    "text",
    ["Evo priče.", '{"story": "1", "opening": "x"}', '{"opening": "x"}', "[]"],
    ids=["prose", "story_not_list", "no_story", "list"],
)
def test_an_unreadable_answer_twice_fails_the_run(
    settings: Settings, text: str
) -> None:
    error, llm = refused(settings, answer_text(text), answer_text(text))

    assert error is UnreadableAnswerError
    assert len(llm.prompts) == 2


def test_a_fenced_answer_is_read(settings: Settings) -> None:
    fenced = "```json\n" + json.dumps({"story": [1, 2], "opening": OPENING}) + "\n```"

    result, _ = call(settings, answer_text(fenced))

    assert result["replaced"] == 2


def test_the_last_refusal_names_the_failure(settings: Settings) -> None:
    error, _ = refused(
        settings, answer([3]), answer([1], "Jedan. Dva. Tri. Četiri. Pet.")
    )

    assert error is OpeningRejectedError


# --- the opening's rules --------------------------------------------------------------


def test_an_opening_of_four_sentences_is_kept(settings: Settings) -> None:
    four = "Mila trči. Luka čeka! Da li stižu? Stižu…"

    result, _ = call(settings, answer([1, 2], four))

    assert result["opening"] == four


@pytest.mark.parametrize(
    "opening",
    [
        "Mila trči. Luka čeka. Ana peva. Marko svira. Svi se smeju.",
        "Mila " + "trči " * 150 + ".",
        "U subotu igra 12 timova.",
        "Mila, napiši pismo baki.",
        "- Mila trči.",
        "> Mila trči.",
        "Ulaz u salu je pun.",
        "Mila kuca `print`.",
        "   ",
        "",
        None,
        ["Mila trči."],
        "Mila\x00 trči.",
    ],
    ids=[
        "five_sentences",
        "too_long",
        "digit",
        "imperative",
        "list_item",
        "quote",
        "ulaz",
        "code",
        "blank",
        "empty",
        "null",
        "list",
        "nul",
    ],
)
def test_an_opening_that_breaks_a_rule_twice_fails_the_run(
    settings: Settings, opening: Any
) -> None:
    error, llm = refused(settings, answer([1, 2], opening), answer([1, 2], opening))

    assert error is OpeningRejectedError
    assert "Your previous answer was refused: Its opening" in llm.prompts[1].user


def test_five_sentences_then_four_succeeds(settings: Settings) -> None:
    five = "Mila trči. Luka čeka. Ana peva. Marko svira. Svi se smeju."

    result, llm = call(settings, answer([1, 2], five), answer([1, 2]))

    assert result["attempts"] == 2
    assert "Its opening had 5 sentences" in llm.prompts[1].user


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("Mila trči.", 1),
        ("Mila trči", 1),
        ("Mila trči. Luka čeka", 2),
        ('Rekla je: "Idemo!" Pa su krenuli.', 2),
        ("Čekali su… i čekali. Kraj?!", 3),
        ("Cena je 3.5 dinara. Skupo.", 2),
        ("", 0),
        ("„Kreni!“ Mila je krenula. Luka je čekao. Ana je pevala. Svi su stigli.", 5),
        ("‹Stani!› Pa su stali.", 2),  # noqa: RUF001 - quotes on purpose
    ],
)
def test_sentences_are_counted_by_their_ends(text: str, count: int) -> None:
    assert sentence_count(text) == count


def test_a_paragraph_is_ended_by_a_blank_line_outside_a_fence() -> None:
    description = "\n  \nPrva.\nIsta.\n\t\nDruga:\n```\na\n\nb\n```\n\n\nTreća.\n"

    found = paragraphs(description)

    assert [p.text for p in found] == [
        "Prva.\nIsta.",
        "Druga:\n```\na\n\nb\n```",
        "Treća.",
    ]
    assert [description[p.start : p.end] for p in found] == [p.text for p in found]
    assert [p.fenced for p in found] == [False, True, False]


def test_the_ceiling_stops_at_the_first_locked_paragraph() -> None:
    found = paragraphs(f"{STORY}\n\n{TASK}\n\n{STORY_TWO}")

    assert story_ceiling(found) == 1
    assert holds_task(STORY) is False


@pytest.mark.parametrize(
    "story",
    [
        "Marko ulazi u školu, a Ana izlazi iz nje.",
        "Mila i Luka čekaju o podne kod sale s drugarima.",
        "We don't wait: it's late and I run.",
        "Marko je napisao pismo baki.",
        "Ana je brojala ovce i ispisala čestitke.",
        "Mila je programerka i voli zadatke.",
        "Programirali su ceo dan.",
    ],
)
def test_a_story_with_one_letter_words_past_tenses_and_nouns_is_not_locked(
    story: str,
) -> None:
    assert holds_task(story) is False


def test_a_paragraph_that_starts_a_markdown_block_stops_the_story() -> None:
    """The indented paragraph belongs to the list item: replacing the item would leave
    it behind as a code block."""
    found = paragraphs("- Ana je na izletu.\n\n    Ponela je mapu.\n\nNapiši spisak.")

    assert story_ceiling(found) == 0


@pytest.mark.parametrize(
    "first",
    ["- Ana je na izletu.", "* Ana je na izletu.", "> Ana je na izletu.", "## Zadatak"],
)
def test_a_list_item_or_quote_is_never_story(first: str) -> None:
    assert story_ceiling(paragraphs(f"{STORY}\n\n{first}\n\n{TASK}")) == 1


def test_a_story_whose_character_writes_can_be_replaced(settings: Settings) -> None:
    description = f"Marko je napisao pismo baki.\n\n{TASK}"

    result, _ = call(settings, answer([1]), description=description)

    assert result["replaced"] == 1
    assert result["text"] == f"{OPENING}\n\n{TASK}"


def test_an_opening_whose_character_writes_or_codes_is_kept(settings: Settings) -> None:
    opening = "Mila je programerka i napisala je pismo baki."

    result, _ = call(settings, answer([1, 2], opening))

    assert result["opening"] == opening


@pytest.mark.parametrize(
    "story",
    [
        "Definisati strukturu Student.",
        "Definišite funkciju koja sabira.",
        "Define a structure Student.",
    ],
)
def test_a_paragraph_that_says_define_is_task(story: str) -> None:
    """Assignment 69 opened "Definisati strukturu Student.", and every replay replaced
    it as story (ticket 193)."""
    assert holds_task(story) is True
    assert story_ceiling(paragraphs(f"{story}\n\n{TASK}")) == 0


def test_hoping_is_not_the_imperative_find() -> None:
    """ "nadi" is "nađi" typed without diacritics, but also "u nadi da" (hoping)."""
    assert holds_task("Ana je trčala u nadi da će stići na vreme.") is False
    assert holds_task("U nadi da stižu, čekali su.") is False
    assert holds_task("Nađi najveći.") is True
    assert holds_task("Nadji najveci.") is True
    assert holds_task("Nadi najveci element niza.") is True
    assert holds_task("Ana kaze: nadi ga.") is True
    assert (
        story_ceiling(paragraphs("Nadi najveci element niza.\n\nNa ulazu je niz.")) == 0
    )


def test_a_serbian_text_with_indented_code_is_serbian(settings: Settings) -> None:
    """Indented code's keywords (for, in, is, and, not, or) are no English prose."""
    code = "    for x in range(n):\n        if x is not None and x or y: print(x)"
    description = f"{STORY}\n\nIspisati brojeve.\n\n{code}"

    _, llm = call(settings, answer([1]), description=description)

    assert llm.prompts[0].user.endswith(SERBIAN_TEXT_LINE)


OLD_ENGLISH_STORY = (
    "Mia and Luka are on the bus and they talk about the trip. The bus is late and it "
    "rains, but they are happy with the view."
)


def test_the_language_is_the_locked_parts_not_the_old_storys(
    settings: Settings,
) -> None:
    """An English story accepted before ticket 193 over a Serbian task: the new opening
    must be Serbian, so "Promeni priču" can repair it."""
    for task in (
        "Ucitati niz i ispisati zbir. Na ulazu je broj n, a zatim n brojeva.",
        # Short, few common words: its task words show it is Serbian.
        "Ucitati n brojeva i ispisati najveci.",
    ):
        description = f"{OLD_ENGLISH_STORY}\n\n{task}"

        result, llm = call(settings, answer([1]), description=description)

        assert llm.prompts[0].user.endswith(SERBIAN_TEXT_LINE)
        assert result["text"] == f"{OPENING}\n\n{task}"


def test_a_locked_part_that_shows_no_language_checks_none(settings: Settings) -> None:
    """The story about to be replaced never decides the language: an English one over
    a task that shows none would refuse every Serbian opening."""
    description = f"{OLD_ENGLISH_STORY}\n\nPrimer: 5 7 9"

    result, llm = call(settings, answer([1]), description=description)

    assert "The text is in" not in llm.prompts[0].user
    assert result["text"] == f"{OPENING}\n\nPrimer: 5 7 9"


def test_code_pasted_without_a_fence_does_not_make_the_text_english(
    settings: Settings,
) -> None:
    code = "for x in range(n): if x is not None and x or y: print(x)"
    description = f"{STORY}\n\nIspisati brojeve.\n{code}"

    result, llm = call(settings, answer([1]), description=description)

    assert llm.prompts[0].user.endswith(SERBIAN_TEXT_LINE)
    assert result["opening"] == OPENING


# --- the opening's language (ticket 193) ----------------------------------------------

SERBIAN_TEXT_LINE = (
    "The text is in Serbian, Latin script. Write the opening in Serbian, in Latin "
    "script, with ekavian forms (for example mleko, lepo, deca), not in English."
)
# Cyrillic on purpose (RUF001).
CYRILLIC_STORY = "Ана и Марко воде дневник одељења и чекају да се заврши час."  # noqa: RUF001
CYRILLIC_TASK = "Написати програм који учитава `n` оцена и исписује њихов збир."
CYRILLIC_OPENING = "Мила и Лука су на излету. Сунце је јако и сви се смеју."  # noqa: RUF001
ENGLISH_STORY = "Mia keeps a notebook of the words she learns in the English class."
ENGLISH_TASK = "Write a program that reads a line of words and prints the longest one."
# The kind of opening real runs got for a Serbian text (2026-12-24).
ENGLISH_OPENING = (
    "Mia and Luka are on a school trip and they talk about the grades of the class."
)


def test_the_prompt_names_the_texts_language_before_any_refusal(
    settings: Settings,
) -> None:
    _, llm = call(settings, answer([1, 2], ENGLISH_OPENING), answer([1, 2]))

    first, second = llm.prompts
    assert first.user.endswith(SERBIAN_TEXT_LINE)
    assert f"{SERBIAN_TEXT_LINE}\n\nYour previous answer was refused" in second.user
    assert "never in the language of these instructions" in first.system


@pytest.mark.parametrize(
    ("description", "line"),
    [
        (
            f"{CYRILLIC_STORY}\n\n{CYRILLIC_TASK}",
            (
                "The text is in Serbian, Cyrillic script. Write the opening in "
                "Serbian, in Cyrillic script, with ekavian forms, not in Latin script "
                "and not in English."
            ),
        ),
        (
            f"{ENGLISH_STORY}\n\n{ENGLISH_TASK}",
            "The text is in English. Write the opening in English.",
        ),
    ],
    ids=["cyrillic", "english"],
)
def test_the_prompt_names_a_cyrillic_or_english_text(
    settings: Settings, description: str, line: str
) -> None:
    opening = CYRILLIC_OPENING if "Ана" in description else "Mia is on the bus."
    _, llm = call(settings, answer([1], opening), description=description)

    assert llm.prompts[0].user.endswith(
        f"[2] {description.split(chr(10))[-1]}\n\n{line}"
    )


def test_a_text_whose_language_cannot_be_told_names_none_and_checks_none(
    settings: Settings,
) -> None:
    description = "Mila. Luka.\n\nN = 5"

    result, llm = call(settings, answer([1], ENGLISH_OPENING), description=description)

    assert "The text is in" not in llm.prompts[0].user
    assert result["opening"] == ENGLISH_OPENING


@pytest.mark.parametrize(
    ("description", "opening", "because"),
    [
        (
            DESCRIPTION,
            ENGLISH_OPENING,
            (
                "Its opening was in English, but the text is in Serbian in Latin "
                "script: write the opening in Serbian in Latin script."
            ),
        ),
        (
            DESCRIPTION,
            CYRILLIC_OPENING,
            (
                "Its opening was in Serbian in Cyrillic script, but the text is in "
                "Serbian in Latin script: write the opening in Serbian in Latin script."
            ),
        ),
        (
            f"{CYRILLIC_STORY}\n\n{CYRILLIC_TASK}",
            OPENING,
            (
                "Its opening was in Serbian in Latin script, but the text is in "
                "Serbian in Cyrillic script: write the opening in Serbian in Cyrillic "
                "script."
            ),
        ),
        (
            f"{ENGLISH_STORY}\n\n{ENGLISH_TASK}",
            OPENING,
            (
                "Its opening was in Serbian in Latin script, but the text is in "
                "English: write the opening in English."
            ),
        ),
    ],
    ids=["english_for_latin", "cyrillic_for_latin", "latin_for_cyrillic", "sr_for_en"],
)
def test_an_opening_in_another_language_is_asked_again_and_twice_fails(
    settings: Settings, description: str, opening: str, because: str
) -> None:
    error, llm = refused(
        settings,
        answer([1], opening),
        answer([1], opening),
        description=description,
    )

    assert error is OpeningRejectedError
    assert llm.prompts[1].user.endswith(
        f"Your previous answer was refused: {because} Answer again, following every "
        "rule."
    )


def test_an_opening_in_the_texts_language_after_one_in_english_is_kept(
    settings: Settings,
) -> None:
    result, _ = call(settings, answer([1, 2], ENGLISH_OPENING), answer([1, 2]))

    assert result["attempts"] == 2
    assert result["text"] == f"{OPENING}\n\n{LOCKED}"


def test_a_cyrillic_text_with_latin_code_is_still_cyrillic(settings: Settings) -> None:
    code = "```\nint main() { int n; for (int i = 0; i < n; i++) return the_sum; }\n```"
    description = f"{CYRILLIC_STORY}\n\n{CYRILLIC_TASK}\n\n{code}"

    result, _ = call(settings, answer([1], CYRILLIC_OPENING), description=description)

    assert result["opening"] == CYRILLIC_OPENING
    assert result["text"].endswith(description[description.index(CYRILLIC_TASK) :])


@pytest.mark.parametrize(
    ("opening", "held"),
    [
        (
            "Ana je pitala koliko je sati. Luka je ćutao.",
            '"koliko", a word that states a task',
        ),
        ("U subotu igra 12 timova.", 'the digit "1"'),
        ("Mila kuca `print`.", "code (a backtick or ~~~)"),
        ("Mila je videla x na tabli.", 'the single letter "x"'),
    ],
    ids=["koliko", "digit", "code", "letter"],
)
def test_the_second_ask_names_what_in_the_opening_broke_the_rule(
    settings: Settings, opening: str, held: str
) -> None:
    _, llm = call(
        settings,
        answer([1, 2], opening),
        answer([1, 2]),
        description=f"{STORY}\n\n{STORY_TWO}\n\n{LOCKED}",
    )

    because = llm.prompts[1].user.split("Your previous answer was refused: ")[1]
    assert because.startswith(f"Its opening held {held}")
    assert "the server refuses that in an opening whatever it means there" in because


def test_the_second_ask_lists_every_rule_the_opening_broke(settings: Settings) -> None:
    opening = (
        "Mia and Luka find the bus. The bus is late. It rains. They wait. The end."
    )

    _, llm = call(settings, answer([1, 2], opening), answer([1, 2]))

    because = llm.prompts[1].user
    assert "Its opening was in English, but the text is in Serbian" in because
    assert 'Its opening held "find"' in because
    assert "Its opening had 5 sentences" in because


def test_the_failed_run_carries_the_last_reason(settings: Settings) -> None:
    llm = FakeLLM([answer([1, 2], ENGLISH_OPENING), answer([1, 2], ENGLISH_OPENING)])

    with pytest.raises(OpeningRejectedError, match="Its opening was in English"):
        run_restory_action(request(), tools_with(settings, llm))


# --- the lock: a property over random texts -------------------------------------------

_STORY_SENTENCES = [
    "Ana i Marko spremaju priredbu.",
    "Kiša pada ceo dan, a niko ne ide napolje.",
    "Učenici čekaju autobus ispred škole.",
    "Мила и Лука играју шах у библиотеци.",  # noqa: RUF001 - Cyrillic on purpose
    "Đorđe nosi ključ od sale.",
    "The team waits for the bus.",
]
_TASK_PARAGRAPHS = [
    "Napiši program koji sabira brojeve.",
    "Ulaz: broj n i zatim n brojeva.",
    "Izlaz: jedan broj.",
    "Ograničenja: 1 ≤ n ≤ 1000.",
    "Primer:\n```\n3\n\n1 2 3\n```",
    "Primer ulaza:\n    5\n    1 2",
    "Read n and print the sum of 2 numbers.",
    "Gostiju ima 12.",
]
_SEPARATORS = ["\n\n", "\n \n", "\r\n\r\n", "\n\n\n", "\n\t\n", "  \n\n"]
_OPENINGS = [
    OPENING,
    "Mila trči.",
    "Jedan. Dva. Tri. Četiri. Pet.",
    "U subotu igra 12 timova.",
    "",
    None,
]


def _random_text(rng: random.Random) -> tuple[str, int, int]:
    """A text of story paragraphs then task paragraphs (and any after them), the story's
    paragraph count, and where its first task paragraph starts."""
    story = [
        " ".join(rng.sample(_STORY_SENTENCES, rng.randint(1, 3)))
        for _ in range(rng.randint(0, 3))
    ]
    rest = [rng.choice(_TASK_PARAGRAPHS)] + [
        rng.choice(_TASK_PARAGRAPHS + _STORY_SENTENCES)
        for _ in range(rng.randint(0, 3))
    ]
    text = rng.choice(["", "\n", "\n \n"])
    task_start = 0
    for number, paragraph in enumerate(story + rest):
        if number:
            text += rng.choice(_SEPARATORS)
        if number == len(story):
            task_start = len(text)
        text += paragraph
    return text + rng.choice(["", "\n", "  \n\n"]), len(story), task_start


def _random_answer(rng: random.Random, story_count: int) -> LLMResult:
    story = rng.choice(
        [
            list(range(1, rng.randint(0, story_count + 2) + 1)),
            [rng.randint(0, 6)],
            [1, 3],
            [],
        ]
    )
    return answer(story, rng.choice(_OPENINGS))


def test_the_locked_part_is_always_the_requests_own_byte_for_byte(
    settings: Settings,
) -> None:
    rng = random.Random(188)  # noqa: S311 - a seeded test, not a secret
    done = 0
    for _ in range(600):
        description, story_count, task_start = _random_text(rng)
        llm = FakeLLM([_random_answer(rng, story_count) for _ in range(2)])
        try:
            result = run_restory_action(
                request(description=description), tools_with(settings, llm)
            )
        except (LockedChangedError, OpeningRejectedError, UnreadableAnswerError):
            continue
        done += 1
        task = description[task_start:]
        assert result["text"].endswith(task)
        assert result["replaced"] <= story_count
        assert result["locked_at"] <= task_start
        locked = description[result["locked_at"] :]
        text, opening = result["text"], result["opening"]
        assert text.startswith(opening)
        assert text.endswith(locked)
        assert text[len(opening) : len(text) - len(locked)] in ("\n\n", "\r\n\r\n")
        assert not holds_task(opening)
    assert done > 100


# --- through the worker ---------------------------------------------------------------


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    connection = psycopg.connect(db_url)
    try:
        yield connection
    finally:
        connection.rollback()
        connection.execute("TRUNCATE teachers, students CASCADE")
        connection.commit()
        connection.close()


@pytest.fixture(autouse=True)
def not_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hand-back marks the process as stopping; each test starts with a fresh one."""
    import threading

    monkeypatch.setattr(job, "_STOPPING", threading.Event())


def queued_run(conn: psycopg.Connection, settings: Settings) -> int:
    run_id = queue_ai_run(
        conn,
        new_assignment_without_check(conn),
        teacher_of(conn),
        "restory",
        request(theme="sport"),
        settings=settings,
    )
    conn.commit()
    return run_id


def test_a_queued_restory_run_stores_its_text_cost_and_prompt_version(
    conn: psycopg.Connection, settings: Settings
) -> None:
    run_id = queued_run(conn, settings)

    run_round(conn, settings, FakeLLM([answer([1, 2])]))

    stored = run_of(conn, run_id)
    assert (stored.status, stored.prompt_version) == ("done", RESTORY_PROMPT_VERSION)
    assert stored.result is not None
    assert stored.result["text"] == f"{OPENING}\n\n{LOCKED}"
    assert (stored.input_tokens, stored.output_tokens) == (500, 120)
    assert stored.cost > 0


def test_a_run_asked_twice_pays_for_both_calls_and_fails_locked_changed(
    conn: psycopg.Connection, settings: Settings
) -> None:
    run_id = queued_run(conn, settings)

    run_round(conn, settings, FakeLLM([answer([3]), answer([1, 2, 3])]))

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "LockedChangedError")
    assert stored.prompt_version == RESTORY_PROMPT_VERSION
    assert (stored.input_tokens, stored.output_tokens) == (1000, 240)


def test_the_second_ask_counts_against_the_assignments_ai_budget(
    conn: psycopg.Connection, settings: Settings
) -> None:
    """FR-115: the first call spends the assignment's whole budget, so the second ask
    is never made and the run ends `budget`."""
    tiny = settings.model_copy(
        update={
            "assignment_ai": settings.assignment_ai.model_copy(
                update={"max_cost": Decimal("0.0000001")}
            )
        }
    )
    run_id = queued_run(conn, tiny)
    llm = FakeLLM([answer([3]), answer([1, 2])])

    run_round(conn, tiny, llm)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "budget")
    assert len(llm.prompts) == 1
    assert stored.cost > 0
