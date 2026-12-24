import os

from openai import OpenAI
from openai.types.chat.completion_create_params import ResponseFormat

from hintrun.config import LLMConfig, Settings, draft_llm_config
from hintrun.llm import LLMProvider
from hintrun.openai_provider import (
    DRAFT_RESPONSE_FORMAT,
    HINT_RESPONSE_FORMAT,
    OpenAIProvider,
)

API_KEY_ENV_VAR = {"openai": "OPENAI_API_KEY"}


def build_provider(llm_config: LLMConfig) -> LLMProvider | None:
    """Return the configured provider for hints, or None when hints are switched off.

    An empty `llm.provider` is the "no hints" setting: students still get test results
    (NFR-4). A new vendor is one more branch here, and nothing else in the pipeline
    changes (FR-18).
    """
    return _build(llm_config, HINT_RESPONSE_FORMAT)


def build_draft_provider(settings: Settings) -> LLMProvider | None:
    """The provider drafts use (FR-90): llm's, with drafts.model when set, answering in
    JSON mode (the agent checks the shape itself). None when llm.provider is empty."""
    return _build(draft_llm_config(settings), DRAFT_RESPONSE_FORMAT)


def _build(
    llm_config: LLMConfig, response_format: ResponseFormat | None
) -> LLMProvider | None:
    if not llm_config.provider:
        return None
    if llm_config.provider == "openai":
        return _build_openai(llm_config, response_format)
    raise ValueError(f"Unknown LLM provider: {llm_config.provider!r}")


def _build_openai(
    llm_config: LLMConfig, response_format: ResponseFormat | None
) -> OpenAIProvider:
    api_key = os.environ.get(API_KEY_ENV_VAR[llm_config.provider])
    if not api_key:
        # Fail at worker start, not on the first student's hint.
        raise RuntimeError(
            f"{API_KEY_ENV_VAR[llm_config.provider]} environment variable is not set"
        )
    client = OpenAI(
        api_key=api_key,
        timeout=llm_config.timeout_s,
        # The pipeline owns retries (hints.max_attempts, D35). With the SDK's own
        # default of 2 retries, one hint could take 3x llm.timeout_s per attempt, and
        # one draft step would outlast drafts.lease_s.
        max_retries=0,
    )
    return OpenAIProvider(
        client, llm_config.model, llm_config.temperature, response_format
    )
