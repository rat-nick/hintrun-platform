import hashlib
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum, auto

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hintrun.config import HintsConfig, LLMConfig
from hintrun.leak_check import LeakReason, LeakRules, check_hint
from hintrun.llm import LLMError, LLMProvider, LLMTimeoutError, Prompt, compute_cost


class HintOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    hint: str = Field(min_length=1)
    related_test_case: str = Field(min_length=1)


class HintErrorReason(StrEnum):
    # Values must match the hints.error_reason CHECK constraint.
    INVALID_OUTPUT = auto()
    PROVIDER_ERROR = auto()
    TIMEOUT = auto()


@dataclass(frozen=True)
class _HintAccounting:
    """What every attempt costs, success or not: failed calls are billed too (D33)."""

    attempts: int
    latency_ms: int
    input_tokens: int
    output_tokens: int
    cost: Decimal
    currency: str
    model: str
    prompt_version: str
    used_reference_solution: bool


@dataclass(frozen=True)
class HintSuccess(_HintAccounting):
    """A parsed hint. One that failed the leak check is still a success here: it is
    stored with leak_check_passed=False and never shown."""

    text: str
    target_test: str
    leak_check_passed: bool
    leak_check_reason: LeakReason | None


@dataclass(frozen=True)
class HintFailure(_HintAccounting):
    error_reason: HintErrorReason


# Mirrors hints_error_xor_content: a row has either content or an error reason.
HintOutcome = HintSuccess | HintFailure


def in_reference_arm(submission_id: int, share: float) -> bool:
    """Whether this submission's prompt includes the reference solution (FR-50, 7.3).

    Derived from the id alone, so a retry or a re-run gets the same arm and nothing has
    to be stored. sha256, not hash(): the arm must not change between processes or
    Python versions. Changing this function reshuffles the arms of past submissions.
    """
    digest = hashlib.sha256(str(submission_id).encode()).digest()
    # 53 bits, the precision of a float, so the division is exact and stays below 1.
    # Dividing 64 bits by 2**64 can round up to 1.0, and share 1 would not be "always".
    position = (int.from_bytes(digest[:8], "big") >> 11) / 2**53  # uniform in [0, 1)
    return position < share


def generate_hint(
    provider: LLMProvider,
    prompt: Prompt,
    *,
    allowed_test_names: list[str],
    reference_solution: str | None,
    prompt_reference: str | None,
    student_code: str,
    hints_config: HintsConfig,
    llm_config: LLMConfig,
    prompt_version: str,
    leak_rules: LeakRules,
) -> HintOutcome:
    """Generate a hint from the prompt using the provider.

    reference_solution is the assignment's, for the leak check (FR-21) in both arms.
    prompt_reference is what the prompt was built with: the same text in the "with"
    arm, None in the "without" arm (FR-50). The hint records which. prompt_version and
    leak_rules come from the submission's language profile (FR-56).
    """
    if prompt_reference is not None and prompt_reference != reference_solution:
        # Otherwise the leak check could miss the very text the model was shown.
        raise ValueError("prompt_reference must be the assignment's reference solution")
    attempts = 0
    latency_ms = 0
    input_tokens = 0
    output_tokens = 0
    cost = Decimal(0)
    currency = llm_config.cost_currency
    model = llm_config.model
    used_reference_solution = prompt_reference is not None

    last_error: HintErrorReason | None = None

    while attempts < hints_config.max_attempts:
        attempts += 1
        try:
            result = provider.generate(prompt)
            cost += compute_cost(
                result,
                input_price_per_1m_tokens=llm_config.input_price_per_1m_tokens,
                output_price_per_1m_tokens=llm_config.output_price_per_1m_tokens,
            )
            model = result.model
            latency_ms += result.latency_ms
            input_tokens += result.input_tokens
            output_tokens += result.output_tokens

            try:
                hint_output = HintOutput.model_validate_json(result.text)
            except ValidationError:
                last_error = HintErrorReason.INVALID_OUTPUT
                continue  # Invalid output, try again.

            if hint_output.related_test_case not in allowed_test_names:
                last_error = HintErrorReason.INVALID_OUTPUT
                continue  # The model returned a test case that was not in the allowed list, try again.

            if len(hint_output.hint) > hints_config.max_hint_length:
                last_error = HintErrorReason.INVALID_OUTPUT
                continue  # The model returned a hint that is too long, try again.

            check_outcome = check_hint(
                hint_output.hint,
                max_code_line_length=hints_config.leak_max_code_line_length,
                reference=reference_solution,
                similarity_threshold=hints_config.leak_similarity_threshold,
                student_code=student_code,
                rules=leak_rules,
            )

            passed, reason = check_outcome is None, check_outcome

            hint_success = HintSuccess(
                text=hint_output.hint,
                target_test=hint_output.related_test_case,
                leak_check_passed=passed,
                leak_check_reason=reason,
                attempts=attempts,
                latency_ms=latency_ms,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost=cost,
                currency=currency,
                model=model,
                prompt_version=prompt_version,
                used_reference_solution=used_reference_solution,
            )

            return hint_success

        except LLMTimeoutError:
            last_error = HintErrorReason.TIMEOUT
            break  # LLM timeout, do not try again: the model may be overloaded and will not respond in time.

        except LLMError:
            last_error = HintErrorReason.PROVIDER_ERROR
            continue  # LLM error, try again.

    # If we reach here, it means all attempts were exhausted without success.
    return HintFailure(
        attempts=attempts,
        latency_ms=latency_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost=cost,
        currency=currency,
        model=model,
        prompt_version=prompt_version,
        used_reference_solution=used_reference_solution,
        error_reason=last_error or HintErrorReason.INVALID_OUTPUT,
    )
