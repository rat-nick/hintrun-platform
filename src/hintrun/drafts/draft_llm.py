"""The LLM a draft's agent gets (FR-90, ticket 098): the configured provider, behind
the draft's budget and the step log.

Every call is one provider call (the provider never retries, providers.py), so one
step never lasts longer than drafts.timeout_s: what drafts.lease_s is checked against.
"""

import datetime
import time
from collections.abc import Callable
from decimal import Decimal

from hintrun.config import LLMConfig
from hintrun.drafts.budget import DraftBudget
from hintrun.drafts.steps import DraftStep, StepLog
from hintrun.llm import LLMError, LLMProvider, LLMResult, Prompt, compute_cost

STEP_NAME = "generate"


class DraftLLM:
    """An LLMProvider that asks the budget first and records every call as a step,
    with model, tokens and cost (at `llm`'s prices, drafts.model's when set) and the
    model's answer (ticket 113)."""

    def __init__(
        self,
        provider: LLMProvider,
        steps: StepLog,
        budget: DraftBudget,
        llm: LLMConfig,
        on_answer: Callable[[str], None],
    ) -> None:
        self._provider = provider
        self._steps = steps
        self._budget = budget
        self._llm = llm
        # Shown every answer once its step is recorded: the tools learn from it which
        # code is a reference solution (`bans.ReferenceBans`, ticket 125).
        self._on_answer = on_answer

    def generate(self, prompt: Prompt) -> LLMResult:
        """The provider's answer. Raises DraftBudgetExceeded without calling it when
        the budget is spent; a provider failure is recorded, then raised as it came."""
        self._budget.take_llm_call()
        started_at = datetime.datetime.now(datetime.UTC)
        started = time.monotonic()
        try:
            result = self._provider.generate(prompt)
        except LLMError as e:
            # Recorded with no tokens and no answer: the provider gave neither. The
            # class name only, as everywhere: a message may quote the prompt.
            self._record(
                started_at, started, self._llm.model, 0, 0, Decimal(0), None, e
            )
            raise
        cost = compute_cost(
            result,
            input_price_per_1m_tokens=self._llm.input_price_per_1m_tokens,
            output_price_per_1m_tokens=self._llm.output_price_per_1m_tokens,
        )
        self._record(
            started_at,
            started,
            result.model,
            result.input_tokens,
            result.output_tokens,
            cost,
            result.text,
            None,
        )
        self._on_answer(result.text)
        return result

    def _record(
        self,
        started_at: datetime.datetime,
        started: float,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cost: Decimal,
        answer: str | None,
        error: LLMError | None,
    ) -> None:
        self._steps.record(
            DraftStep(
                kind="llm",
                name=STEP_NAME,
                started_at=started_at,
                duration_ms=int((time.monotonic() - started) * 1000),
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost=cost,
                summary=None if error is None else type(error).__name__,
                answer=answer,
            )
        )
