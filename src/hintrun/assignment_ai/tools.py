"""What an assignment AI run's action is given (FR-115, ticket 174): an LLM that asks
the budget first and records every call's tokens and cost into the run, the sandbox,
and a way to write progress.

The action never gets a connection or anything about the teacher. Each of these renews
the run's lease, and raises AiRunLost once the run no longer owns its row.
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from hintrun.assignment_ai.budget import AiRunBudget
from hintrun.assignment_ai.queue import AiRunLost, RunRecorder
from hintrun.config import LLMConfig, Settings
from hintrun.drafts.tools import DraftSandbox, parse_cases
from hintrun.limits import limit_problems
from hintrun.llm import LLMError, LLMProvider, LLMResult, Prompt, compute_cost
from hintrun.results import NUL, JudgeResult
from hintrun.sandbox import SandboxError
from hintrun.testcases import TestKind


class AiRunLLM:
    """An LLMProvider that asks the budget first and adds every call's tokens and cost
    (at `llm`'s prices: the drafts' model, draft_llm_config) to the run."""

    def __init__(
        self,
        provider: LLMProvider,
        recorder: RunRecorder,
        budget: AiRunBudget,
        llm: LLMConfig,
    ) -> None:
        self._provider = provider
        self._recorder = recorder
        self._budget = budget
        self._llm = llm

    def generate(self, prompt: Prompt) -> LLMResult:
        """The provider's answer. Raises AiRunBudgetSpent without calling it when a
        budget is spent; a provider failure renews the lease, then is raised as it
        came (the provider bills nothing for it)."""
        self._budget.check()
        try:
            result = self._provider.generate(prompt)
        except LLMError:
            self._recorder.add_call(None, 0, 0, Decimal(0))
            raise
        cost = compute_cost(
            result,
            input_price_per_1m_tokens=self._llm.input_price_per_1m_tokens,
            output_price_per_1m_tokens=self._llm.output_price_per_1m_tokens,
        )
        self._recorder.add_call(
            result.model, result.input_tokens, result.output_tokens, cost
        )
        return result


class AiRunSandboxMismatch(AiRunLost):
    """The sandbox image was built from another runner.py: the worker is stopping, and
    the job hands the run back uncharged, as it does a submission (NFR-13)."""


class UnknownLanguageError(Exception):
    """The action asked to run code in a language with no profile (any more)."""


class RunRefusedError(Exception):
    """Nothing ran: the code, the test file or the limits are what a teacher's save
    would refuse. `problems` holds one line or code each (never logged); the action
    may catch it and tell the teacher."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("run refused")
        self.problems = problems


class AiRunSandbox:
    """Runs code against a test file in the sandbox, judged as a submission is: the
    worker's own path (`worker.draft_sandbox`), so generated code can do no more than a
    student's. `sandbox_for` gives that path for a language."""

    def __init__(
        self,
        settings: Settings,
        sandbox_for: Callable[[str], DraftSandbox],
        recorder: RunRecorder,
    ) -> None:
        self._settings = settings
        self._sandbox_for = sandbox_for
        self._recorder = recorder

    def run(
        self,
        *,
        language: str,
        code: str,
        cases_yaml: str,
        time_limit_ms: int,
        memory_limit_mb: int,
    ) -> list[JudgeResult]:
        """One verdict per case, in the file's order. Raises UnknownLanguageError for a
        language without a profile, RunRefusedError for code, a test file or limits a
        save would refuse (checked here, as the drafts' tools do: the submission path
        assumes them checked), SandboxError when the sandbox itself failed (the run goes
        again after its lease) and AiRunSandboxMismatch when its image is another
        runner's."""
        profile = self._settings.languages.get(language)
        if profile is None:
            raise UnknownLanguageError()
        problems = self._problems(
            profile.test_kind, code, cases_yaml, time_limit_ms, memory_limit_mb
        )
        if problems:
            raise RunRefusedError(problems)
        sandbox = self._sandbox_for(language)
        try:
            judged = sandbox.run(
                code=code,
                cases_yaml=cases_yaml,
                time_limit_ms=time_limit_ms,
                memory_limit_mb=memory_limit_mb,
            )
        except SandboxError:
            if sandbox.image_differs():
                raise AiRunSandboxMismatch() from None
            raise
        self._recorder.renew()
        return judged

    def _problems(
        self,
        test_kind: TestKind,
        code: str,
        cases_yaml: str,
        time_limit_ms: int,
        memory_limit_mb: int,
    ) -> list[str]:
        problems = limit_problems(
            self._settings.sandbox, time_limit_ms, memory_limit_mb
        )
        if len(code) > self._settings.submissions.max_code_chars:
            problems.append("code_too_long")
        if NUL in code or NUL in cases_yaml:
            problems.append("nul")
        if not _encodable(code) or not _encodable(cases_yaml):
            # A lone surrogate: the sandbox request could not even be encoded. Refused,
            # not replaced, so what runs is exactly what the action gave.
            problems.append("lone_surrogate")
        if problems:
            return problems
        # Retried once on a slow SQL check, as the drafts' tools on this host do: a
        # host busy with sandboxes is no proof against the file.
        parsed = parse_cases(cases_yaml, test_kind, retry_slow_sql=True)
        return parsed if isinstance(parsed, list) else []


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


@dataclass(frozen=True)
class ActionTools:
    """Everything an action gets besides its request."""

    llm: LLMProvider
    sandbox: AiRunSandbox
    # Replaces the run's progress (a JSON object) for the form's page.
    progress: Callable[[dict[str, Any]], None]
    # The limits an action applies (submissions.max_code_chars, the sandbox defaults).
    settings: Settings
