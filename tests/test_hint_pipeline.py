import json
from decimal import Decimal

import pytest

from hintrun.config import HintsConfig, LLMConfig
from hintrun.fake_llm import FakeLLM
from hintrun.hint_pipeline import (
    HintErrorReason,
    HintFailure,
    HintOutcome,
    HintSuccess,
    generate_hint,
    in_reference_arm,
)
from hintrun.leak_check import LeakReason, LeakRules
from hintrun.llm import LLMError, LLMResult, LLMTimeoutError, Prompt

MAX_ATTEMPTS = 3
MAX_HINT_LENGTH = 200
ALLOWED_TESTS = ["test_empty_list", "test_negative_numbers"]

# 1M input tokens at price 1 plus 0.5M output tokens at price 2 is exactly 2 per call, so
# every expected cost below can be checked on paper (D33).
TOKENS_IN = 1_000_000
TOKENS_OUT = 500_000
COST_PER_CALL = Decimal(2)


@pytest.fixture
def hints_config() -> HintsConfig:
    return HintsConfig(
        max_attempts=MAX_ATTEMPTS,
        leak_max_code_line_length=80,
        leak_similarity_threshold=0.8,
        max_hint_length=MAX_HINT_LENGTH,
        max_prompt_code_chars=20000,
        max_failing_tests=3,
        max_output_chars=500,
        max_web_details_chars=14000,
        reference_solution_share=0.5,
        pending_timeout_s=60,
        daily_limit_per_student=20,
        teacher_hint_max_chars=1000,
    )


@pytest.fixture
def llm_config() -> LLMConfig:
    return LLMConfig(
        provider="fake",
        model="config-model",
        timeout_s=10,
        temperature=0.2,
        # Not USD, so a hard-coded currency in the pipeline cannot pass by accident.
        cost_currency="EUR",
        monthly_cost_cap=Decimal(100),
        budget_timezone="Europe/Belgrade",
        input_price_per_1m_tokens=Decimal(1),
        output_price_per_1m_tokens=Decimal(2),
    )


def make_result(text: str) -> LLMResult:
    return LLMResult(
        text=text,
        input_tokens=TOKENS_IN,
        output_tokens=TOKENS_OUT,
        model="fake-model",
        latency_ms=100,
    )


def hint_json(
    hint: str = "Check what your function returns for an empty list.",
    related_test_case: str = "test_empty_list",
) -> str:
    return json.dumps({"hint": hint, "related_test_case": related_test_case})


def run(
    provider: FakeLLM,
    hints_config: HintsConfig,
    llm_config: LLMConfig,
    reference_solution: str | None = None,
    prompt_reference: str | None = None,
    student_code: str = "",
    leak_rules: LeakRules = "python",
) -> HintOutcome:
    return generate_hint(
        provider,
        Prompt(system="system", user="user"),
        allowed_test_names=ALLOWED_TESTS,
        reference_solution=reference_solution,
        prompt_reference=prompt_reference,
        student_code=student_code,
        hints_config=hints_config,
        llm_config=llm_config,
        prompt_version="fam-v7",
        leak_rules=leak_rules,
    )


def test_valid_response_gives_hint_success(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    provider = FakeLLM([make_result(hint_json())])

    outcome = run(provider, hints_config, llm_config)

    assert isinstance(outcome, HintSuccess)
    assert outcome.text == "Check what your function returns for an empty list."
    assert outcome.target_test == "test_empty_list"
    assert outcome.leak_check_passed is True
    assert outcome.leak_check_reason is None
    assert outcome.attempts == 1
    assert outcome.cost == COST_PER_CALL
    assert outcome.input_tokens == TOKENS_IN
    assert outcome.output_tokens == TOKENS_OUT
    assert outcome.latency_ms == 100
    # The version the caller names: the language profile's prompt (FR-56).
    assert outcome.prompt_version == "fam-v7"
    assert outcome.currency == "EUR"
    assert outcome.used_reference_solution is False
    assert len(provider.prompts) == 1


def test_malformed_json_is_retried_and_both_calls_are_billed(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    provider = FakeLLM([make_result("this is not json"), make_result(hint_json())])

    outcome = run(provider, hints_config, llm_config)

    assert isinstance(outcome, HintSuccess)
    assert outcome.attempts == 2
    assert outcome.cost == 2 * COST_PER_CALL
    assert outcome.input_tokens == 2 * TOKENS_IN
    assert outcome.latency_ms == 200


def test_timeout_is_not_retried(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    # One scripted entry: a second call would raise AssertionError and fail the test.
    provider = FakeLLM([LLMTimeoutError("slow")])

    outcome = run(provider, hints_config, llm_config)

    assert isinstance(outcome, HintFailure)
    assert outcome.error_reason == HintErrorReason.TIMEOUT
    assert outcome.attempts == 1
    # No result came back, so there are no token counts to bill.
    assert outcome.cost == 0


def test_provider_error_is_retried_until_attempts_run_out(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    provider = FakeLLM([LLMError("boom")] * MAX_ATTEMPTS)

    outcome = run(provider, hints_config, llm_config)

    assert isinstance(outcome, HintFailure)
    assert outcome.error_reason == HintErrorReason.PROVIDER_ERROR
    assert outcome.attempts == MAX_ATTEMPTS


def test_provider_error_then_valid_response_succeeds(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    provider = FakeLLM([LLMError("boom"), make_result(hint_json())])

    outcome = run(provider, hints_config, llm_config)

    assert isinstance(outcome, HintSuccess)
    assert outcome.attempts == 2
    # Only the call that returned tokens is billed.
    assert outcome.cost == COST_PER_CALL


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(hint_json(hint=""), id="empty-hint"),
        pytest.param(hint_json(hint="   \n "), id="whitespace-only-hint"),
        pytest.param(hint_json(related_test_case=""), id="empty-test-name"),
        pytest.param(hint_json(related_test_case="test_unknown"), id="unknown-test"),
        pytest.param(hint_json(hint="x" * (MAX_HINT_LENGTH + 1)), id="too-long"),
        pytest.param(
            json.dumps({"hint": "ok", "related_test_case": "test_empty_list", "x": 1}),
            id="extra-key",
        ),
        pytest.param(json.dumps({"hint": "ok"}), id="missing-key"),
        pytest.param(
            json.dumps({"hint": 5, "related_test_case": "test_empty_list"}),
            id="hint-not-a-string",
        ),
        pytest.param(json.dumps(["hint"]), id="not-an-object"),
        pytest.param("", id="empty-response"),
    ],
)
def test_invalid_output_is_retried_then_fails(
    text: str, hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    provider = FakeLLM([make_result(text)] * MAX_ATTEMPTS)

    outcome = run(provider, hints_config, llm_config)

    assert isinstance(outcome, HintFailure)
    assert outcome.error_reason == HintErrorReason.INVALID_OUTPUT
    assert outcome.attempts == MAX_ATTEMPTS
    assert outcome.cost == MAX_ATTEMPTS * COST_PER_CALL


def test_hint_at_max_length_is_accepted(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    provider = FakeLLM([make_result(hint_json(hint="x" * MAX_HINT_LENGTH))])

    outcome = run(provider, hints_config, llm_config)

    assert isinstance(outcome, HintSuccess)


def test_surrounding_whitespace_is_stripped_from_the_hint(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    provider = FakeLLM([make_result(hint_json(hint="  Look at line 3.\n"))])

    outcome = run(provider, hints_config, llm_config)

    assert isinstance(outcome, HintSuccess)
    assert outcome.text == "Look at line 3."


def test_hint_with_code_fence_is_stored_as_rejected_and_not_retried(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    fenced = "Try this:\n```python\nreturn 0\n```"
    # One scripted entry: a leak failure must not trigger another call.
    provider = FakeLLM([make_result(hint_json(hint=fenced))])

    outcome = run(provider, hints_config, llm_config)

    assert isinstance(outcome, HintSuccess)
    assert outcome.leak_check_passed is False
    assert outcome.leak_check_reason == LeakReason.CODE_BLOCK
    assert outcome.attempts == 1


def test_hint_copying_the_reference_solution_is_rejected(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    reference = "def total(values):\n    return sum(values) + offset_for(values)\n"
    leaked = "Use this line: return sum(values) + offset_for(values)"
    provider = FakeLLM([make_result(hint_json(hint=leaked))])

    outcome = run(
        provider,
        hints_config,
        llm_config,
        reference_solution=reference,
        prompt_reference=reference,
    )

    assert isinstance(outcome, HintSuccess)
    assert outcome.used_reference_solution is True
    assert outcome.leak_check_passed is False
    assert outcome.leak_check_reason == LeakReason.REFERENCE_SIMILARITY


def test_reference_is_checked_even_when_the_prompt_did_not_include_it(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    # FR-21 bug (ticket 027): the "without" arm used to pass reference=None, so the
    # similarity rule never ran. Both arms of 7.3 must face the same check.
    reference = "def total(values):\n    return sum(values) + offset_for(values)\n"
    leaked = "Use this line: return sum(values) + offset_for(values)"
    provider = FakeLLM([make_result(hint_json(hint=leaked))])

    outcome = run(
        provider,
        hints_config,
        llm_config,
        reference_solution=reference,
        prompt_reference=None,
    )

    assert isinstance(outcome, HintSuccess)
    assert outcome.used_reference_solution is False
    assert outcome.leak_check_passed is False
    assert outcome.leak_check_reason == LeakReason.REFERENCE_SIMILARITY


def test_a_failed_hint_records_the_arm_too(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    provider = FakeLLM([LLMTimeoutError("slow")])

    outcome = run(
        provider,
        hints_config,
        llm_config,
        reference_solution="print(1)",
        prompt_reference="print(1)",
    )

    assert isinstance(outcome, HintFailure)
    assert outcome.used_reference_solution is True


def test_a_prompt_reference_other_than_the_assignments_is_a_bug(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    # The leak check must compare against the text the model was shown.
    with pytest.raises(ValueError, match="prompt_reference"):
        run(FakeLLM([]), hints_config, llm_config, prompt_reference="print(1)")


def test_a_hint_quoting_the_students_own_line_passes_the_reference_check(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    # The pipeline hands the student's code to the leak check (ticket 027 review).
    reference = "n = int(input())\nprint(n * (n + 1) // 2)\n"
    hint = "Tvoj red n = int(input()) je u redu, pogledaj ispis"
    provider = FakeLLM([make_result(hint_json(hint=hint))])

    outcome = run(
        provider,
        hints_config,
        llm_config,
        reference_solution=reference,
        student_code="n = int(input())\nprint(n * n)\n",
    )

    assert isinstance(outcome, HintSuccess)
    assert outcome.leak_check_passed is True


# --- the arm of experiment 7.3 (FR-50) ---

IDS = range(1, 1001)
# Submissions 1 to 20 at share 0.5, as the arm function placed them when 7.3 started.
PINNED_ARMS = "w-ww--wwwwwww---ww--"


def test_the_language_leak_rules_reach_the_leak_check(
    hints_config: HintsConfig, llm_config: LLMConfig
) -> None:
    # FR-56: an instruction with operands has none of Python's code characters, so
    # only NASM's rules see it as code.
    hint = "Na kraju programa dodaj xor eax, eax pre nego što se program vrati iz CMAIN, pa probaj."
    assert len(hint) > hints_config.leak_max_code_line_length
    python = run(FakeLLM([make_result(hint_json(hint=hint))]), hints_config, llm_config)
    nasm = run(
        FakeLLM([make_result(hint_json(hint=hint))]),
        hints_config,
        llm_config,
        leak_rules="nasm",
    )

    assert isinstance(python, HintSuccess)
    assert python.leak_check_passed is True
    assert isinstance(nasm, HintSuccess)
    assert nasm.leak_check_reason == LeakReason.LONG_CODE_LINE


def test_share_half_puts_about_half_of_the_submissions_in_the_reference_arm() -> None:
    with_reference = sum(in_reference_arm(i, 0.5) for i in IDS)

    # Deterministic, so the bound is exact for these ids; it is loose on purpose so
    # the test states the intent (about half), not the hash's exact count.
    assert 450 <= with_reference <= 550


def test_share_zero_puts_no_submission_in_the_reference_arm() -> None:
    assert not any(in_reference_arm(i, 0.0) for i in IDS)


def test_share_one_puts_every_submission_in_the_reference_arm() -> None:
    assert all(in_reference_arm(i, 1.0) for i in IDS)


def test_the_arm_follows_the_share() -> None:
    with_reference = sum(in_reference_arm(i, 0.2) for i in range(1, 5001))

    assert 900 <= with_reference <= 1100


def test_the_arm_of_a_submission_is_pinned() -> None:
    # The arms are recorded per hint from the deploy on. If this fails, the arm
    # function changed and re-runs of old submissions would land in another arm.
    arms = "".join("w" if in_reference_arm(i, 0.5) else "-" for i in range(1, 21))

    assert arms == PINNED_ARMS
