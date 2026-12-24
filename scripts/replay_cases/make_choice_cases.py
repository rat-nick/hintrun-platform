"""Copies of replay cases with a test the student chose (FR-87, ticket 081).

    uv run python scripts/replay_cases/make_choice_cases.py IN.jsonl OUT.jsonl

A case gets a choice only when it has at least two to choose from (each visible failing
test, and "hidden tests" once when a hidden test failed), and never the first failing
test, which the model tends to pick on its own: so a hint on the chosen test shows that
the prompt followed the choice. Cases alternate between the last choice and the second,
so both visible and hidden choices occur. `hint_choice` is what scripts/hint_replay.py
reads; `picked_because` says what was chosen.
"""

import json
import sys
from pathlib import Path
from typing import Any

HIDDEN = "hidden tests"


def choices(case: dict[str, Any]) -> list[str]:
    failing = [r for r in case["results"] if r["outcome"] != "passed"]
    visible = [r["name"] for r in failing if not r["hidden"]]
    hidden = [HIDDEN] if any(r["hidden"] for r in failing) else []
    return visible + hidden


def with_choice(case: dict[str, Any], index: int) -> dict[str, Any] | None:
    options = choices(case)
    if len(options) < 2:
        return None
    picked = options[-1] if index % 2 == 0 else options[1]
    hint_choice = {"hidden": True} if picked == HIDDEN else {"test": picked}
    return {
        **case,
        "picked_because": f"{case['picked_because']}; chosen: {picked}",
        "hint_choice": hint_choice,
    }


def main() -> None:
    source, target = Path(sys.argv[1]), Path(sys.argv[2])
    cases = [
        json.loads(line)
        for line in source.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    copies = [with_choice(case, index) for index, case in enumerate(cases)]
    kept = [case for case in copies if case is not None]
    target.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in kept),
        encoding="utf-8",
    )
    print(f"{len(kept)} of {len(cases)} cases have a choice: {target}", file=sys.stderr)


if __name__ == "__main__":
    main()
