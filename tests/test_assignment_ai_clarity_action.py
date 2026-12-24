"""The "clarity" action (FR-117, ticket 178): places where the text allows two
readings, each with a suggested addition, from one LLM call on the title and text.

Most tests call the action with the fake provider; one goes through the worker and the
database.
"""

import json
from collections.abc import Iterator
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
from hintrun.assignment_ai.clarity_action import (
    TEXT_FIELD,
    TITLE_MAX_CHARS,
    UnreadableAnswerError,
    run_clarity_action,
)
from hintrun.assignment_ai.clarity_prompt import CLARITY_PROMPT_VERSION
from hintrun.assignment_ai.queue import queue_ai_run
from hintrun.assignment_ai.tools import ActionTools, AiRunSandbox, UnknownLanguageError
from hintrun.config import Settings, load_settings
from hintrun.fake_llm import FakeLLM
from hintrun.llm import LLMResult

# The board's text (AssignmentForm, step "clarity").
DESCRIPTION = (
    "Napiši program koji učitava listu celih brojeva i ispisuje njihov zbir.\n\n"
    "Ulaz: u prvom redu je broj n, koliko brojeva sledi. U svakom od sledećih n redova "
    "je po jedan ceo broj.\n\n"
    "Izlaz: jedan red sa zbirom tih n brojeva. Ako je n jednako 0, zbir je 0."
)
SENTENCE = "U svakom od sledećih n redova je po jedan ceo broj."


@pytest.fixture
def settings() -> Settings:
    return load_settings(REPO_CONFIG)


def request(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "Zbir brojeva",
        "description": DESCRIPTION,
        "kind": "stdin",
        "language": "python",
    }
    return base | changes


def entry(
    title: str = "Nije rečeno koliki mogu biti n i brojevi",
    addition: str = "Važi 0 ≤ n ≤ 1000.",
    **extra: Any,
) -> dict[str, Any]:
    return {"title": title, "why": "Učenik ne zna da li mora da pazi.", **extra} | {
        "addition": addition
    }


def answer(*items: Any) -> LLMResult:
    return answer_text(json.dumps({"entries": list(items)}))


def answer_text(text: str) -> LLMResult:
    return LLMResult(
        text=text, input_tokens=400, output_tokens=150, model="fake", latency_ms=1
    )


class NoSandbox:
    """The clarity action runs nothing."""

    def run(self, **_: Any) -> None:
        raise AssertionError("the clarity action must not use the sandbox")


def call(
    settings: Settings, llm_answer: LLMResult, **changes: Any
) -> tuple[dict[str, Any], FakeLLM]:
    llm = FakeLLM([llm_answer])
    tools = ActionTools(
        llm=llm,
        sandbox=cast(AiRunSandbox, NoSandbox()),
        progress=lambda progress: None,
        settings=settings,
    )
    return run_clarity_action(request(**changes), tools), llm


def entries(result: dict[str, Any]) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], result["entries"])


# --- the prompt -----------------------------------------------------------------------


def test_the_action_is_registered_as_clarity_with_its_prompt_version() -> None:
    assert ACTIONS["clarity"].run is run_clarity_action
    assert ACTIONS["clarity"].prompt_version == CLARITY_PROMPT_VERSION == "clarity-v1"


def test_the_prompt_has_the_title_text_and_language_and_names_the_usual_places(
    settings: Settings,
) -> None:
    _, llm = call(settings, answer(), language="cpp")

    [prompt] = llm.prompts
    assert prompt.user == f"Title: Zbir brojeva\n\nText:\n{DESCRIPTION}"
    assert "writing C++" in prompt.system
    for place in (
        "limits",
        "input layout",
        "rounding",
        "empty input",
        "ties",
        "output format",
    ):
        assert f"- {place}:" in prompt.system
    assert "at most 6 objects" in prompt.system
    assert "at most 400 characters" in prompt.system
    assert "never rewrite the text" in prompt.system
    assert "the list is empty" in prompt.system
    assert "English for an English text" in prompt.system


def test_a_web_assignment_gets_the_http_places_whatever_its_language(
    settings: Settings,
) -> None:
    # At step 1 a web assignment may still have the default reference language.
    _, llm = call(settings, answer(), kind="http", language="python")

    system = llm.prompts[0].system
    assert "writing Python" in system
    assert "HTTP requests" in system
    assert "- requests:" in system
    assert "standard input" not in system


def test_without_a_language_the_prompt_names_none(settings: Settings) -> None:
    _, llm = call(settings, answer(), language=None)

    system = llm.prompts[0].system
    assert "writing" not in system.split(".")[0]
    assert "standard input" in system


@pytest.mark.parametrize(
    "extra",
    [
        {"reference_solution": "print(1)"},
        {"tests": []},
        {"student_id": 7},
        {"kind": "python"},
    ],
    ids=["solution", "tests", "student", "unknown_kind"],
)
def test_a_request_with_anything_but_title_text_kind_and_language_is_refused(
    settings: Settings, extra: dict[str, Any]
) -> None:
    llm = FakeLLM([])
    tools = ActionTools(
        llm=llm,
        sandbox=cast(AiRunSandbox, NoSandbox()),
        progress=lambda progress: None,
        settings=settings,
    )

    with pytest.raises(ValidationError):
        run_clarity_action(request(**extra), tools)
    assert llm.prompts == []


def test_an_unknown_language_is_refused_before_any_call(settings: Settings) -> None:
    llm = FakeLLM([])
    tools = ActionTools(
        llm=llm,
        sandbox=cast(AiRunSandbox, NoSandbox()),
        progress=lambda progress: None,
        settings=settings,
    )

    with pytest.raises(UnknownLanguageError):
        run_clarity_action(request(language="cobol"), tools)
    assert llm.prompts == []


# --- the entries ----------------------------------------------------------------------


def test_an_entry_has_title_why_field_addition_and_where_it_goes(
    settings: Settings,
) -> None:
    result, _ = call(
        settings,
        answer(
            entry(addition="Važi 0 ≤ n ≤ 1000.", after=None),
            entry(
                title="Nije jasno da li brojevi mogu biti u istom redu",
                addition="Svaki broj je u posebnom redu, bez drugih znakova.",
                after="po jedan ceo broj",
            ),
        ),
    )

    paragraph_end = DESCRIPTION.index(SENTENCE) + len(SENTENCE)
    assert entries(result) == [
        {
            "title": "Nije rečeno koliki mogu biti n i brojevi",
            "why": "Učenik ne zna da li mora da pazi.",
            "field": TEXT_FIELD,
            "addition": "Važi 0 ≤ n ≤ 1000.",
            "after": None,
            "insert_at": None,
        },
        {
            "title": "Nije jasno da li brojevi mogu biti u istom redu",
            "why": "Učenik ne zna da li mora da pazi.",
            "field": "tekst",
            "addition": "Svaki broj je u posebnom redu, bez drugih znakova.",
            "after": "po jedan ceo broj",
            "insert_at": paragraph_end,
        },
    ]
    assert result["anchors_dropped"] == 0


@pytest.mark.parametrize(
    ("description", "after", "paragraph_ends_with"),
    [
        (
            "Ispiši „Da.“ ako je broj paran, inače „Ne.“ Sve u jednom redu.\n\nKraj.",
            "Ispiši „Da.",
            "Sve u jednom redu.",
        ),
        (
            "Učitaj n, pa n celih\nbrojeva, svaki u svom redu.\n\nIzlaz: zbir.",
            "Učitaj n, pa n celih",
            "svaki u svom redu.",
        ),
        ("Primer ulaza:\n1 2 3\n\nIzlaz: zbir.", "1 2 3", "1 2 3"),
        (
            "Korak 1. Učitaj n.\nKorak 2. Ispiši zbir.\n\nKraj.",
            "Korak 1.",
            "Ispiši zbir.",
        ),
        ("Rezultat ispiši na 2.5 decimala.", "Rezultat ispiši na 2.", "decimala."),
        ("Ulaz: 5 7 u jednom redu.\nKraj.", "Ulaz:", "Kraj."),
        ("Učitaj n.  \n\nKraj.", "  Učitaj n. ", "Učitaj n."),
        ("Učitaj n.\r\nIspiši n.\r\n\r\nKraj.", "Učitaj n.", "Ispiši n."),
        ("Primer:\n```\n1 2 3\n```\nKraj.", "Primer:", "Primer:"),
    ],
    ids=[
        "quotes",
        "wrapped_sentence",
        "sample_line",
        "korak",
        "mid_number",
        "mid_line_colon",
        "padded",
        "crlf",
        "fence_ends_paragraph",
    ],
)
def test_an_addition_goes_at_the_end_of_the_paragraph_never_mid_sentence(
    settings: Settings, description: str, after: str, paragraph_ends_with: str
) -> None:
    result, _ = call(settings, answer(entry(after=after)), description=description)

    [kept] = entries(result)
    insert_at = kept["insert_at"]
    assert description[:insert_at].endswith(paragraph_ends_with)
    rest = description[insert_at:]
    assert rest == "" or rest.lstrip(" ").startswith(("\n", "\r"))
    assert kept["after"] == after.strip()
    assert result["anchors_dropped"] == 0


@pytest.mark.parametrize(
    ("description", "after"),
    [
        (DESCRIPTION, "Ova rečenica nije u tekstu."),
        (DESCRIPTION + " " + SENTENCE, SENTENCE),
        ("Primer:\n```\n1 2 3\n```\n\nKraj.", "1 2 3"),
        ("Primer:\n~~~\n1 2 3\n~~~", "1 2 3"),
        ("Primer:\n```\n1 2 3", "1 2 3"),
        ("Primer:\n```python\nprint(1)\n```", "```python"),
    ],
    ids=["absent", "twice", "fence", "tilde_fence", "unclosed_fence", "fence_line"],
)
def test_words_not_in_the_text_once_or_in_a_code_block_go_at_the_end(
    settings: Settings, description: str, after: str
) -> None:
    result, _ = call(
        settings,
        answer(entry(after=after)),
        description=description,
    )

    [kept] = entries(result)
    assert (kept["after"], kept["insert_at"]) == (None, None)
    assert kept["addition"] == "Važi 0 ≤ n ≤ 1000."
    assert result["anchors_dropped"] == 1


def test_an_empty_list_is_a_valid_result(settings: Settings) -> None:
    result, _ = call(settings, answer())

    assert result == {
        "entries": [],
        "dropped": {"invalid": 0, "too_long": 0, "duplicate": 0, "over_count": 0},
        "anchors_dropped": 0,
    }


def test_at_most_six_entries_are_kept(settings: Settings) -> None:
    items = [entry(title=f"Mesto {k}", addition=f"Dopuna broj {k}.") for k in range(8)]

    result, _ = call(settings, answer(*items))

    assert [kept["title"] for kept in entries(result)] == [
        f"Mesto {k}" for k in range(6)
    ]
    assert result["dropped"]["over_count"] == 2


def test_an_addition_over_400_characters_is_dropped(settings: Settings) -> None:
    at_limit = "A" * 399 + "."
    over = "B" * 400 + "."

    result, _ = call(
        settings, answer(entry(addition=over), entry(addition=f"  {at_limit}\n"))
    )

    assert [kept["addition"] for kept in entries(result)] == [at_limit]
    assert result["dropped"]["too_long"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"title": "Bez dopune", "why": "zato"},
        {"title": "Broj", "why": "zato", "addition": 5},
        entry(title="   "),
        entry(addition=" \n "),
        entry(addition="Ispiši\x00 zbir."),
        entry(addition="Ispiši \ud800 zbir."),
        entry(after="Učitaj\x00 n."),
        "samo tekst",
    ],
    ids=[
        "no_addition",
        "not_text",
        "blank_title",
        "blank_addition",
        "nul",
        "surrogate",
        "nul_after",
        "not_object",
    ],
)
def test_an_invalid_item_costs_that_entry_not_the_run(
    settings: Settings, bad: Any
) -> None:
    result, _ = call(settings, answer(bad, entry(addition="Važi n ≤ 1000.")))

    assert [kept["addition"] for kept in entries(result)] == ["Važi n ≤ 1000."]
    assert result["dropped"]["invalid"] == 1


def test_a_repeated_addition_or_one_the_text_holds_is_dropped(
    settings: Settings,
) -> None:
    result, _ = call(
        settings,
        answer(
            entry(addition="Važi 0 ≤ n ≤ 1000."),
            entry(addition="važi 0 ≤ n  ≤ 1000."),
            entry(addition="Ako je n jednako 0, zbir je 0."),
        ),
    )

    assert len(entries(result)) == 1
    assert result["dropped"]["duplicate"] == 2


def test_a_long_title_or_why_is_cut_to_one_line(settings: Settings) -> None:
    long_title = "Naslov\nu dva reda " + "x" * 200
    result, _ = call(settings, answer(entry(title=long_title)))

    [kept] = entries(result)
    assert "\n" not in kept["title"]
    assert len(kept["title"]) == TITLE_MAX_CHARS
    assert kept["title"].endswith("…")


def test_an_answer_in_a_code_fence_is_read(settings: Settings) -> None:
    fenced = "```json\n" + json.dumps({"entries": [entry()]}) + "\n```"

    result, _ = call(settings, answer_text(fenced))

    assert len(entries(result)) == 1


@pytest.mark.parametrize("text", ["Nema nejasnih mesta.", '{"entries": "none"}', "[]"])
def test_an_unreadable_answer_fails_the_run(settings: Settings, text: str) -> None:
    with pytest.raises(UnreadableAnswerError):
        call(settings, answer_text(text))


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


def test_a_queued_clarity_run_stores_its_entries_cost_and_prompt_version(
    conn: psycopg.Connection, settings: Settings
) -> None:
    run_id = queue_ai_run(
        conn,
        new_assignment_without_check(conn),
        teacher_of(conn),
        "clarity",
        request(),
        settings=settings,
    )
    conn.commit()
    llm = FakeLLM([answer(entry(after=SENTENCE))])

    run_round(conn, settings, llm)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.prompt_version) == ("done", CLARITY_PROMPT_VERSION)
    assert stored.result is not None
    assert [(e["field"], e["after"]) for e in stored.result["entries"]] == [
        ("tekst", SENTENCE)
    ]
    assert stored.result["entries"][0]["insert_at"] == DESCRIPTION.index(
        SENTENCE
    ) + len(SENTENCE)
    assert (stored.input_tokens, stored.output_tokens) == (400, 150)
    assert stored.cost > 0
