"""The text check of scripts/record_promo.py (ticket 108): a hint that misses the bug, or
that gives the fix away, must stop the recording."""

import importlib.util
from types import ModuleType

import pytest
from conftest import REPO_CONFIG


def load_script() -> ModuleType:
    path = REPO_CONFIG.parent / "scripts" / "record_promo.py"
    spec = importlib.util.spec_from_file_location("record_promo", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "hint",
    [
        "Proveri šta je tip promenljive a. Šta vraća max kada poredi tekstualne vrednosti?",
        "Ulaz je string, a ne broj. Šta je max?",
        "Podatke treba pretvoriti pre poređenja.",
    ],
)
def test_a_hint_about_text_versus_numbers_is_accepted(hint: str) -> None:
    assert load_script().hint_problem(hint) is None


def test_a_hint_about_something_else_is_refused() -> None:
    problem = load_script().hint_problem(
        "Proveri indentaciju i imena promenljivih, šta je pogrešno?"
    )

    assert problem is not None and "text versus numbers" in problem


def test_a_hint_without_diacritics_is_refused() -> None:
    problem = load_script().hint_problem(
        "Sta vrsi max kada prosledis tekstualne vrednosti?"
    )

    assert problem is not None and "Serbian letters" in problem


@pytest.mark.parametrize("given_away", ["int(input())", "int( input( ) )"])
def test_a_hint_with_the_fix_in_it_is_refused(given_away: str) -> None:
    problem = load_script().hint_problem(f"Napiši a = {given_away} za broj, šta ćeš.")

    assert problem is not None and "int(input())" in problem


def test_words_that_only_contain_int_or_str_do_not_count() -> None:
    problem = load_script().hint_problem(
        "Proveri interpunkciju i instrukciju, šta fali?"
    )

    assert problem is not None and "text versus numbers" in problem
