"""The draft prompts' example programs in the real sandbox images (ticket 114).

Each language's notes show a reference solution of the example task; it must build and
pass that task's cases in its own image, so the conventions the prompt teaches are
ones the sandbox accepts. Needs Docker and `make sandbox-image`. Run with
`pytest -m malicious`.
"""

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from hintrun.config import SandboxConfig, load_settings
from hintrun.drafts.prompts import EXAMPLE_CASES_YAML, LANGUAGE_NOTES, LanguageNotes
from hintrun.runner import CaseInput, RunRequest
from hintrun.sandbox import OWNER_LABEL_KEY, run_submission
from hintrun.testcases import parse_stdin_test_file
from hintrun.worker import judge

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"
LANGUAGES = load_settings(REPO_CONFIG).languages
# The example's hidden cases leave their output to the reference; here it is known.
HIDDEN_OUTPUTS = {"all negative": "-2\n", "one number": "0\n", "larger list": "92\n"}

pytestmark = pytest.mark.malicious


@pytest.fixture
def settings(sandbox_owner_label: str) -> SandboxConfig:
    return load_settings(REPO_CONFIG).sandbox.model_copy(
        update={"owner_label": sandbox_owner_label}
    )


@pytest.fixture(autouse=True)
def no_container_left_behind(settings: SandboxConfig) -> Iterator[None]:
    yield
    owner = f"label={OWNER_LABEL_KEY}={settings.owner_label}"
    listed = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", owner],
        capture_output=True,
        text=True,
        check=True,
    )
    assert listed.stdout.strip() == "", "run_submission left a container behind"


# Flask's example app runs its example test file in test_draft_tools.py
# (test_the_graph_agent_fills_and_verifies_a_flask_draft_in_the_real_sandbox).
STDIN_NOTES = {
    name: notes
    for name, notes in LANGUAGE_NOTES.items()
    if isinstance(notes, LanguageNotes)
}


@pytest.mark.parametrize("language", sorted(STDIN_NOTES))
def test_the_example_program_builds_and_passes_the_example_cases(
    settings: SandboxConfig, language: str
) -> None:
    profile = LANGUAGES[language]
    cases = parse_stdin_test_file(EXAMPLE_CASES_YAML).cases
    request = RunRequest(
        code=STDIN_NOTES[language].example,
        # The draft prompt's default limits for a new assignment.
        time_limit_ms=1000,
        memory_limit_mb=64,
        output_limit_kb=settings.output_limit_kb,
        cases=[CaseInput(name=case.name, input=case.input) for case in cases],
        program=profile.program(),
    )

    results = run_submission(settings, profile.image, request)

    outcomes = {
        case.name: judge(
            result.name,
            result,
            HIDDEN_OUTPUTS.get(case.name, case.expected_output),
            memory_limit_mb=64,
        ).outcome
        for result, case in zip(results, cases, strict=True)
    }
    assert outcomes == {case.name: "passed" for case in cases}
