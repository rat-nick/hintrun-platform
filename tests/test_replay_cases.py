"""The synthetic cases the hint replay reads (scripts/replay_cases)."""

import json
from typing import Any

import pytest
from conftest import REPO_CONFIG

from hintrun.results import JudgeResult
from hintrun.testcases import cases_by_name

PYTHON_CRASH = REPO_CONFIG.parent / "scripts" / "replay_cases" / "python_crash.jsonl"


def load_cases() -> list[dict[str, Any]]:
    lines = PYTHON_CRASH.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_the_held_out_python_crash_cases_load() -> None:
    cases = load_cases()
    assert [case["case"] for case in cases] == list(range(101, 111))
    for case in cases:
        assert case["language"] == case["assignment"]["reference_language"] == "python"
        results = [JudgeResult(**r) for r in case["results"]]
        tests = cases_by_name(case["assignment"]["test_file"])
        assert {r.name for r in results} == set(tests)
        assert any(r.outcome == "error" and not r.hidden for r in results)


@pytest.mark.parametrize("case", load_cases(), ids=lambda case: str(case["case"]))
def test_each_held_out_crash_has_the_traceback_its_label_names(
    case: dict[str, Any],
) -> None:
    label = case["picked_because"].removeprefix("synthetic: ")
    error_type = label.replace(":", " ").split()[0]
    crashes = [r for r in case["results"] if r["outcome"] == "error"]
    for crash in crashes:
        assert crash["stderr_tail"].strip().splitlines()[-1].startswith(error_type)


def test_one_held_out_case_has_a_wrong_output_next_to_the_crash() -> None:
    outcomes = {r["outcome"] for r in load_cases()[-1]["results"] if not r["hidden"]}
    assert {"error", "failed"} <= outcomes


FLASK = PYTHON_CRASH.parent / "flask.jsonl"


def test_the_flask_replay_cases_cover_the_web_concepts_with_real_results() -> None:
    # FR-78 (ticket 061): at least 10 cases, wrong answers and crashes, each with a
    # visible web case that failed, as the worker stored them.
    lines = FLASK.read_text(encoding="utf-8").splitlines()
    cases = [json.loads(line) for line in lines]
    assert len(cases) >= 10
    labels = " ".join(case["picked_because"] for case in cases)
    for concept in ("header", "query parameter", "form data", "validation", "auth"):
        assert concept in labels
    outcomes: set[str] = set()
    for case in cases:
        assert case["language"] == "flask"
        results = [JudgeResult(**r) for r in case["results"]]
        tests = cases_by_name(case["assignment"]["test_file"])
        assert {r.name for r in results} == set(tests)
        visible = {r.outcome for r in results if not r.hidden} - {"passed"}
        assert visible, case["case"]
        outcomes |= visible
    assert {"failed", "error"} <= outcomes
