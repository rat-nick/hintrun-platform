"""The real worker, with a canned LLM instead of a provider: `python fake_llm_worker.py`.

Browser tests run the worker as its own process, as production does, but must make no
network calls. Only build_provider and build_draft_provider are replaced; everything
else is the worker's main().
"""

import json
import re
from unittest.mock import patch

import hintrun.worker
from hintrun.drafts.stub import stub_draft
from hintrun.hint_output import HintOutput
from hintrun.llm import LLMResult, Prompt

CANNED_HINT = "Pogledaj kako tvoj program čita ulaz i šta ispisuje na kraju."
# The heading the prompt templates put above the allowed names, one per line.
NAMES_HEADING = "Failing test names:\n"


def first_failing_test_name(prompt: Prompt) -> str:
    """The first name the model is allowed to answer with (prompt_builder.build_prompt)."""
    _, found, after = prompt.user.partition(NAMES_HEADING)
    name = after.split("\n", 1)[0].strip()
    if not found or not name:
        # Not an LLMError: a changed template is a bug to see, not a provider failure.
        raise RuntimeError(f"no {NAMES_HEADING.strip()!r} list in the prompt")
    return name


class CannedLLM:
    """Answers like a well-behaved model: valid HintOutput JSON about a shown test."""

    def generate(self, prompt: Prompt) -> LLMResult:
        output = HintOutput(
            related_test_case=first_failing_test_name(prompt), hint=CANNED_HINT
        )
        return LLMResult(
            text=output.model_dump_json(),
            input_tokens=100,
            output_tokens=20,
            model="e2e-canned",
            latency_ms=1,
        )


TESTS_PROMPT_START = "You propose test inputs"


def canned_test_inputs(prompt: Prompt) -> str:
    """The "tests" action's answer (FR-116): as many inputs as the prompt asks for, the
    last one not a number, so a solution that reads an int crashes on it and one
    proposal fails."""
    found = re.search(r"Propose exactly (\d+) new inputs", prompt.system)
    if found is None:
        raise RuntimeError("no count in the tests prompt")
    count = int(found.group(1))
    inputs = [str(number) for number in range(10, 10 + count - 1)] + ["abc"]
    return json.dumps(
        {
            "tests": [
                {"name": f"ulaz {k}", "why": f"proba {k}", "input": value}
                for k, value in enumerate(inputs, start=1)
            ]
        }
    )


CLARITY_PROMPT_START = "You check the text of a programming assignment"
SOLUTION_PROMPT_START = "You solve a programming assignment"
CAUSE_PROMPT_START = "You help a teacher of a gymnasium programming class"
# A title with this word gets a second solution that disagrees with the teacher's.
DISAGREE_MARK = "NESLAGANJE"

CANNED_CLARITY = {
    "entries": [
        {
            "title": "Nije rečeno koliki mogu biti brojevi",
            "why": "Bez granica ne znamo koliko velike testove da pravimo.",
            "addition": "Važi 0 ≤ n ≤ 1000.",
            "after": None,
        },
        {
            "title": "Nije jasno gde su brojevi",
            "why": "Učenik koji učita ceo red odjednom proći će primer.",
            "addition": "Svaki broj je u posebnom redu.",
            "after": "Ulaz: broj n.",
        },
    ]
}
RESTORY_PROMPT_START = "You write the story opening"
SOLVE_PROMPT_START = "You write the reference solution"
# The story opening of ticket 190's "Pretvori u priču": no digit, no task word.
CANNED_OPENING = "Ana svakog jutra ide na trening i voli da broji korake. Jednog dana poželi da joj računar pomogne u tome."
CANNED_SOLUTION = "print(int(input()) + 1)"
CANNED_CAUSE = {
    "cause": "Vaše rešenje dodaje 1, a tekst kaže da se dodaje 2.",
    "line": 1,
    "addition": "Rezultat je ulaz uvećan za 2.",
    "addition_label": "uvećan za 2",
    "after": None,
}


def canned_second_solution(prompt: Prompt) -> str:
    """The "own_check" action's second solution (FR-117): the same program as the
    teacher's e2e solution, or one that adds 2 when the title asks for a disagreement."""
    step = 2 if DISAGREE_MARK in prompt.user else 1
    return json.dumps({"readings": [], "code": f"print(int(input()) + {step})"})


class CannedDraftLLM:
    """Answers every draft prompt (FR-90) with the stub's example draft as JSON, which
    the stub agent ignores and a real agent can read as a `Draft`. The assignment form's
    "tests" action (FR-116) goes through the same provider and gets its inputs."""

    def generate(self, prompt: Prompt) -> LLMResult:
        if prompt.system.startswith(TESTS_PROMPT_START):
            return LLMResult(
                text=canned_test_inputs(prompt),
                input_tokens=200,
                output_tokens=80,
                model="e2e-canned",
                latency_ms=1,
            )
        canned = self.canned_check(prompt)
        if canned is not None:
            return LLMResult(
                text=canned,
                input_tokens=200,
                output_tokens=80,
                model="e2e-canned",
                latency_ms=1,
            )
        return LLMResult(
            text=stub_draft("sr").model_dump_json(),
            input_tokens=100,
            output_tokens=60,
            model="e2e-canned",
            latency_ms=1,
        )

    @staticmethod
    def canned_check(prompt: Prompt) -> str | None:
        """The answers of the form's two checks (FR-117, ticket 180), by prompt."""
        if prompt.system.startswith(CLARITY_PROMPT_START):
            return json.dumps(CANNED_CLARITY)
        if prompt.system.startswith(SOLUTION_PROMPT_START):
            return canned_second_solution(prompt)
        if prompt.system.startswith(CAUSE_PROMPT_START):
            return json.dumps(CANNED_CAUSE)
        if prompt.system.startswith(RESTORY_PROMPT_START):
            return json.dumps({"story": [], "opening": CANNED_OPENING})
        if prompt.system.startswith(SOLVE_PROMPT_START):
            return json.dumps({"code": CANNED_SOLUTION})
        return None


def main() -> None:
    with (
        patch.object(hintrun.worker, "build_provider", return_value=CannedLLM()),
        patch.object(
            hintrun.worker, "build_draft_provider", return_value=CannedDraftLLM()
        ),
    ):
        hintrun.worker.main()


if __name__ == "__main__":
    main()
