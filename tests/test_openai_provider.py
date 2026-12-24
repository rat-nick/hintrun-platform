"""The OpenAI adapter, run against the real SDK with a fake HTTP transport (no network)."""

import json
from collections.abc import Callable

import httpx2
import pytest
from openai import OpenAI
from openai.types.chat.completion_create_params import ResponseFormat

from hintrun.hint_pipeline import HintOutput
from hintrun.llm import LLMError, LLMTimeoutError, Prompt
from hintrun.openai_provider import HINT_RESPONSE_FORMAT, HINT_SCHEMA, OpenAIProvider

PROMPT = Prompt(system="SYSTEM_TEXT", user="USER_TEXT")
ANSWER = json.dumps({"hint": "Proveri petlju.", "related_test_case": "small"})


def completion(
    *, content: str | None = ANSWER, usage: dict[str, int] | None = None
) -> dict[str, object]:
    body: dict[str, object] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-4o-mini-2024-07-18",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content, "refusal": None},
            }
        ],
    }
    if usage is None:
        usage = {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}
    body["usage"] = usage
    return body


def provider_with(
    handler: Callable[[httpx2.Request], httpx2.Response],
    temperature: float | None = 0.2,
    response_format: ResponseFormat | None = HINT_RESPONSE_FORMAT,
) -> OpenAIProvider:
    client = OpenAI(
        api_key="test-key",
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        max_retries=0,
    )
    return OpenAIProvider(client, "gpt-4o-mini", temperature, response_format)


def answer_with(body: dict[str, object], status: int = 200) -> OpenAIProvider:
    return provider_with(lambda request: httpx2.Response(status, json=body))


def test_success_maps_text_tokens_and_model() -> None:
    result = answer_with(completion()).generate(PROMPT)

    assert result.text == ANSWER
    assert result.input_tokens == 1000
    assert result.output_tokens == 100
    assert result.model == "gpt-4o-mini-2024-07-18"
    assert result.latency_ms >= 0


def test_request_carries_prompt_model_and_schema_and_no_student_identifier() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json=completion())

    provider_with(handler).generate(PROMPT)

    (body,) = seen
    assert body["model"] == "gpt-4o-mini"
    assert body["messages"] == [
        {"role": "system", "content": "SYSTEM_TEXT"},
        {"role": "user", "content": "USER_TEXT"},
    ]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "hint", "strict": True, "schema": HINT_SCHEMA},
    }
    assert "user" not in body and "safety_identifier" not in body


def test_without_a_response_format_the_answer_is_free_text() -> None:
    # The draft provider (FR-90): the agent asks for its own JSON.
    seen: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json=completion(content="OK"))

    result = provider_with(handler, response_format=None).generate(PROMPT)

    assert result.text == "OK"
    assert "response_format" not in seen[0]


def sent_body(temperature: float | None, prompt: Prompt = PROMPT) -> dict[str, object]:
    seen: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json=completion())

    provider_with(handler, temperature).generate(prompt)
    return seen[0]


def test_the_configured_temperature_is_sent_with_the_request() -> None:
    assert sent_body(0.2)["temperature"] == 0.2


def test_temperature_zero_is_sent_not_left_out() -> None:
    assert sent_body(0.0)["temperature"] == 0.0


def test_no_temperature_is_left_out_of_the_request() -> None:
    assert "temperature" not in sent_body(None)


@pytest.mark.parametrize("configured", [0.2, None])
def test_a_prompts_own_temperature_is_sent_instead_of_the_configured_one(
    configured: float | None,
) -> None:
    # FR-117: the second solution asks for its own, higher temperature.
    prompt = Prompt(system=PROMPT.system, user=PROMPT.user, temperature=0.8)

    assert sent_body(configured, prompt)["temperature"] == 0.8


def test_schema_properties_match_hint_output() -> None:
    properties = HINT_SCHEMA["properties"]
    assert isinstance(properties, dict)
    assert set(properties) == set(HintOutput.model_fields)
    assert set(HINT_SCHEMA["required"]) == set(HintOutput.model_fields)  # type: ignore[call-overload]


def test_timeout_maps_to_llm_timeout_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(LLMTimeoutError):
        provider_with(handler).generate(PROMPT)


@pytest.mark.parametrize("status", [401, 429, 500])
def test_http_errors_map_to_llm_error_but_not_timeout(status: int) -> None:
    provider = answer_with({"error": {"message": "STUDENT_CODE_LEAK"}}, status)

    with pytest.raises(LLMError) as raised:
        provider.generate(PROMPT)

    assert not isinstance(raised.value, LLMTimeoutError)
    # The SDK message can quote the request, so only the class name is kept.
    assert "STUDENT_CODE_LEAK" not in str(raised.value)
    assert raised.value.__cause__ is None


def test_connection_failure_maps_to_llm_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    with pytest.raises(LLMError):
        provider_with(handler).generate(PROMPT)


def test_missing_usage_is_an_error_because_the_cost_would_be_unknown() -> None:
    body = completion()
    del body["usage"]

    with pytest.raises(LLMError):
        answer_with(body).generate(PROMPT)


def test_refusal_gives_empty_text_for_the_pipeline_to_reject() -> None:
    result = answer_with(completion(content=None)).generate(PROMPT)

    assert result.text == ""
