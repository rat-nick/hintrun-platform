"""The OpenAI adapter behind LLMProvider (D37).

This is the only module that imports the OpenAI SDK. Everything the pipeline sees is an
LLMResult or one of the two LLMError types, so swapping the vendor changes this file only.
"""

import time

import openai
from openai import OpenAI
from openai.types.chat.completion_create_params import ResponseFormat

from hintrun.llm import LLMError, LLMProvider, LLMResult, LLMTimeoutError, Prompt

# The answer shape of hint_pipeline.HintOutput, written out by hand because the Pydantic
# schema carries keywords (title, minLength) that strict mode may refuse. Strict mode
# makes the model return exactly these two string fields, so a malformed answer becomes
# rare. It does not replace the Pydantic check in the pipeline: that stays the judge.
# A test compares the property names with HintOutput, so the two cannot drift apart.
# The test name comes first on purpose: the model commits to a test before it writes
# the hint, so the hint is about that test.
HINT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "related_test_case": {
            "type": "string",
            "description": (
                "Only the name of the failing test the hint is about, copied exactly "
                "from the list of failing test names. No input, output or other text."
            ),
        },
        "hint": {
            "type": "string",
            "description": "The hint for the student, in Serbian, with no code.",
        },
    },
    "required": ["related_test_case", "hint"],
    "additionalProperties": False,
}


HINT_RESPONSE_FORMAT: ResponseFormat = {
    "type": "json_schema",
    "json_schema": {"name": "hint", "strict": True, "schema": HINT_SCHEMA},
}

# Drafts (FR-90): JSON mode, so an answer is always one valid JSON object. In free text
# one draft in 14 of his step 6 runs came back with a broken string and was lost. Not
# a schema: the agent asks for two shapes (a draft, the wrong solutions) and Pydantic
# checks them. JSON mode needs the word JSON in the prompt; both draft prompts have it.
DRAFT_RESPONSE_FORMAT: ResponseFormat = {"type": "json_object"}


class OpenAIProvider(LLMProvider):
    def __init__(
        self,
        client: OpenAI,
        model: str,
        temperature: float | None,
        response_format: ResponseFormat | None,
    ) -> None:
        # The client is passed in, not built here, so tests can give it a fake transport.
        self._client = client
        self._model = model
        # None sends no temperature: the vendor's own default applies.
        self._temperature = temperature
        # HINT_RESPONSE_FORMAT for hints, DRAFT_RESPONSE_FORMAT for drafts. None sends
        # none, so the answer is free text.
        self._response_format = response_format

    def generate(self, prompt: Prompt) -> LLMResult:
        started = time.perf_counter()
        # A prompt's own temperature wins over the configured one (FR-117).
        temperature = (
            prompt.temperature if prompt.temperature is not None else self._temperature
        )
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                temperature=(temperature if temperature is not None else openai.omit),
                messages=[
                    {"role": "system", "content": prompt.system},
                    {"role": "user", "content": prompt.user},
                ],
                response_format=(
                    self._response_format
                    if self._response_format is not None
                    else openai.omit
                ),
            )
        except openai.APITimeoutError:
            # Caught before OpenAIError, which it is a subclass of (see D35).
            raise LLMTimeoutError("timeout") from None
        except openai.OpenAIError as e:
            # The class name only: the SDK message can quote the request, which holds
            # student code (privacy rule). `from None` also drops the chained cause.
            raise LLMError(type(e).__name__) from None
        latency_ms = round((time.perf_counter() - started) * 1000)

        usage = response.usage
        if usage is None:
            # Without token counts the cost and the monthly cap would be wrong.
            raise LLMError("response without usage")

        # content is None when the model refuses. An empty string then fails the
        # Pydantic check in the pipeline and is stored as invalid_output.
        text = response.choices[0].message.content or "" if response.choices else ""
        return LLMResult(
            text=text,
            input_tokens=usage.prompt_tokens,
            output_tokens=usage.completion_tokens,
            model=response.model,
            latency_ms=latency_ms,
        )
