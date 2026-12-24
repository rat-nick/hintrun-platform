"""Build synthetic cases for the hint replay (tickets 032 and 050).

The results are real: every program runs in its language's sandbox image against its
assignment's tests, through the worker's own run_submission and judge. The reference
solution of each assignment must pass every test, and each buggy program must fail at
least one, or the script stops.

The output has the shape of scripts/hint_replay_export.sql, with no production hint
(`shown_hint` null) and the bug in `picked_because`.
"""

import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hintrun.config import Settings, load_settings
from hintrun.results import JudgeResult
from hintrun.runner import RunRequest
from hintrun.sandbox import run_submission
from hintrun.testcases import parse_test_file
from hintrun.worker import case_inputs, judge_all

TIME_LIMIT_MS = 1000
MEMORY_LIMIT_MB = 64


@dataclass(frozen=True)
class Assignment:
    description: str
    test_file: str
    reference: str
    # A web app imports Flask and hashes passwords in every case (ticket 061).
    time_limit_ms: int = TIME_LIMIT_MS


@dataclass(frozen=True)
class Bug:
    assignment: str
    what: str  # the bug, for the replay's report only; the model never sees it
    code: str
    # The test the student chose (FR-87), as hint_replay.py reads it: {"test": NAME}
    # or {"hidden": True}. None: no choice, the model picks.
    choice: dict[str, Any] | None = None


def run(
    settings: Settings, language: str, assignment: Assignment, code: str
) -> list[JudgeResult]:
    profile = settings.languages[language]
    test_file = parse_test_file(assignment.test_file)
    request = RunRequest(
        code=code,
        time_limit_ms=assignment.time_limit_ms,
        memory_limit_mb=MEMORY_LIMIT_MB,
        output_limit_kb=settings.sandbox.output_limit_kb,
        # Stdin inputs or web requests (ticket 061), as the worker sends them.
        cases=case_inputs(test_file, settings.sandbox.output_limit_kb),
        program=profile.program(),
    )
    results = run_submission(settings.sandbox, profile.image, request)
    return judge_all(
        test_file,
        results,
        memory_limit_mb=MEMORY_LIMIT_MB,
        min_memory_limit_mb=profile.min_memory_limit_mb,
        crash_notes=profile.crash_notes,
    )


def as_case(
    number: int,
    language: str,
    assignment: Assignment,
    bug: Bug,
    results: list[JudgeResult],
    mask_comments: Callable[[str], str],
) -> dict[str, Any]:
    case: dict[str, Any] = {
        "case": number,
        "picked_because": f"synthetic: {bug.what}",
        "language": language,
        "assignment": {
            "description": assignment.description,
            "reference_solution": assignment.reference,
            "reference_language": language,
            "test_file": assignment.test_file,
            "time_limit_ms": assignment.time_limit_ms,
            "memory_limit_mb": MEMORY_LIMIT_MB,
        },
        "code": mask_comments(bug.code),
        "results": [
            {
                "name": r.name,
                "hidden": r.hidden,
                "outcome": r.outcome,
                "output": r.output,
                "stderr_tail": mask_comments(r.stderr_tail or ""),
                "duration_ms": r.duration_ms,
                "peak_memory_kb": r.peak_memory_kb,
            }
            for r in results
        ],
        "shown_hint": None,
        "rating": None,
        "next_outcome_on_target": None,
    }
    if bug.choice is not None:
        case["hint_choice"] = bug.choice
    return case


def write_cases(
    out: Path,
    language: str,
    assignments: Mapping[str, Assignment],
    bugs: Sequence[Bug],
    *,
    mask_comments: Callable[[str], str],
    first_number: int,
) -> None:
    settings = load_settings()
    for name, assignment in assignments.items():
        failing = [
            r
            for r in run(settings, language, assignment, assignment.reference)
            if r.outcome != "passed"
        ]
        if failing:
            sys.exit(f"the {name} reference fails: {failing}")
    lines = []
    for number, bug in enumerate(bugs, start=first_number):
        assignment = assignments[bug.assignment]
        results = run(settings, language, assignment, bug.code)
        outcomes = [r.outcome for r in results]
        print(f"{number:3} {bug.assignment:9} {outcomes} {bug.what}", file=sys.stderr)
        if all(outcome == "passed" for outcome in outcomes):
            sys.exit(f"case {number} passes every test: not a bug")
        case = as_case(number, language, assignment, bug, results, mask_comments)
        lines.append(json.dumps(case, ensure_ascii=False))
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {len(lines)} cases to {out}", file=sys.stderr)
