from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

COST_PRECISION = Decimal(
    "1e-7"
)  # 7 decimal places, because DB schema is decimal(10, 7)


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    # Sampling temperature for this call only; None keeps the provider's own
    # (llm.temperature). The value itself always comes from config (FR-117's second
    # solution: assignment_ai.own_check_temperature).
    temperature: float | None = None


class LLMResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    model: str = Field(min_length=1)
    latency_ms: int = Field(ge=0)


class LLMError(Exception):
    """Base class for all LLM-related errors. Maps to `provider_error` in the DB."""


class LLMTimeoutError(LLMError):
    """Raised when an LLM request times out. Maps to `timeout` in the DB."""


class LLMProvider(Protocol):
    def generate(self, prompt: Prompt) -> LLMResult: ...


def compute_cost(
    result: LLMResult,
    *,
    input_price_per_1m_tokens: Decimal,
    output_price_per_1m_tokens: Decimal,
) -> Decimal:
    """Compute the cost of a result, in the currency of the model."""

    input_cost = (
        Decimal(result.input_tokens) / Decimal(1_000_000)
    ) * input_price_per_1m_tokens
    output_cost = (
        Decimal(result.output_tokens) / Decimal(1_000_000)
    ) * output_price_per_1m_tokens

    cost = input_cost + output_cost
    cost = cost.quantize(COST_PRECISION)
    return cost
