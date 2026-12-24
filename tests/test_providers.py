from pathlib import Path

import pytest

from hintrun.config import LLMConfig, draft_llm_config, load_settings
from hintrun.openai_provider import OpenAIProvider
from hintrun.providers import API_KEY_ENV_VAR, build_draft_provider, build_provider

OPENAI_KEY_VAR = API_KEY_ENV_VAR["openai"]

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"


def llm_config(provider: str) -> LLMConfig:
    return load_settings(REPO_CONFIG).llm.model_copy(update={"provider": provider})


def test_empty_provider_means_hints_off() -> None:
    assert build_provider(llm_config("")) is None


def test_unknown_provider_is_refused() -> None:
    with pytest.raises(ValueError):
        build_provider(llm_config("nonsense"))


def test_openai_without_a_key_fails_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OPENAI_KEY_VAR, raising=False)

    with pytest.raises(RuntimeError, match=OPENAI_KEY_VAR):
        build_provider(llm_config("openai"))


def test_openai_client_uses_the_configured_timeout_and_never_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(OPENAI_KEY_VAR, "test-key")
    config = llm_config("openai")

    provider = build_provider(config)

    assert isinstance(provider, OpenAIProvider)
    # Private attribute on purpose: this is the only way to pin the client settings
    # without a network call.
    client = provider._client
    assert client.max_retries == 0
    assert client.timeout == config.timeout_s
    assert provider._temperature == config.temperature


def test_drafts_use_the_hint_model_unless_they_name_their_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(OPENAI_KEY_VAR, "test-key")
    settings = load_settings(REPO_CONFIG)
    own_model = settings.drafts.model_copy(
        update={
            "model": "gpt-4.1",
            "input_price_per_1m_tokens": 2,
            "output_price_per_1m_tokens": 8,
        }
    )

    same = build_draft_provider(settings)
    own = build_draft_provider(settings.model_copy(update={"drafts": own_model}))

    assert isinstance(same, OpenAIProvider) and isinstance(own, OpenAIProvider)
    assert same._model == settings.llm.model
    assert own._model == "gpt-4.1"
    # JSON mode, not the hint schema (step 6: a free-text answer broke its JSON); no
    # retries, as for hints.
    assert same._response_format == {"type": "json_object"}
    assert same._client.max_retries == 0


def test_without_a_provider_drafts_have_none_either() -> None:
    settings = load_settings(REPO_CONFIG)

    off = settings.model_copy(update={"llm": llm_config("")})

    assert build_draft_provider(off) is None


@pytest.mark.parametrize("own_model", ["", "gpt-4.1"])
def test_drafts_have_their_own_timeout_and_hints_keep_theirs(
    own_model: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(OPENAI_KEY_VAR, "test-key")
    settings = load_settings(REPO_CONFIG)
    drafts = settings.drafts.model_copy(update={"timeout_s": 45, "model": own_model})
    settings = settings.model_copy(update={"drafts": drafts})

    assert draft_llm_config(settings).timeout_s == 45
    hint_provider = build_provider(settings.llm)
    draft_provider = build_draft_provider(settings)
    assert isinstance(hint_provider, OpenAIProvider)
    assert isinstance(draft_provider, OpenAIProvider)
    assert hint_provider._client.timeout == settings.llm.timeout_s != 45
    assert draft_provider._client.timeout == 45
