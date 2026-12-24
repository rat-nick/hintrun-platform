"""The e2e worker's canned LLM must pass the real hint pipeline, or every hint in a
browser test would be rejected as invalid output."""

from conftest import REPO_CONFIG
from e2e.fake_llm_worker import CANNED_HINT, CannedLLM

from hintrun.config import load_settings
from hintrun.hint_choice import NO_CHOICE
from hintrun.hint_pipeline import HintSuccess, generate_hint
from hintrun.prompt_builder import FailingTest, build_prompt, load_templates


def test_the_canned_answer_is_a_valid_hint_about_a_shown_test() -> None:
    settings = load_settings(REPO_CONFIG)
    python = settings.languages["python"]
    failing = [
        FailingTest(name="primer 2", output="7\n", stderr=None),
        FailingTest(name="primer 3", output="", stderr=None),
    ]
    prompt = build_prompt(
        load_templates(python.hint_prompt),
        assignment="Saberi dva broja.",
        code="print(input())\n",
        failing_tests=failing,
        reference_solution=None,
        max_code_chars=settings.hints.max_prompt_code_chars,
        max_failing_tests=settings.hints.max_failing_tests,
        time_limit_ms=2000,
        memory_limit_mb=64,
        database=None,
        max_web_details_chars=settings.hints.max_web_details_chars,
        choice=NO_CHOICE,
    )

    outcome = generate_hint(
        CannedLLM(),
        prompt,
        allowed_test_names=[test.name for test in failing],
        reference_solution=None,
        prompt_reference=None,
        student_code="print(input())\n",
        hints_config=settings.hints,
        llm_config=settings.llm,
        prompt_version=python.hint_prompt,
        leak_rules=python.hint_leak_rules,
    )

    assert isinstance(outcome, HintSuccess)
    assert outcome.target_test == "primer 2"
    assert outcome.text == CANNED_HINT
    assert outcome.leak_check_passed
