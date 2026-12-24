from hintrun.llm import LLMError, LLMProvider, LLMResult, Prompt


class FakeLLM(LLMProvider):
    """A scripted LLM provider for tests: each call consumes the next scripted entry."""

    def __init__(self, script: list[LLMResult | LLMError]) -> None:
        # Copied, because generate() consumes entries and must not empty the caller's list.
        self._script = list(script)
        # Public on purpose: tests inspect what the pipeline sent (for example, that no
        # hidden test data reached the prompt).
        self.prompts: list[Prompt] = []

    def generate(self, prompt: Prompt) -> LLMResult:
        # Recorded first, so a call that raises is still visible to the test.
        self.prompts.append(prompt)

        # Not an LLMError on purpose: the pipeline catches those as provider failures,
        # and running out of script is a bug in the test or the pipeline, not a failure.
        if not self._script:
            raise AssertionError(
                "FakeLLM was called more times than it was scripted for"
            )

        entry = self._script.pop(0)
        if isinstance(entry, LLMError):
            raise entry
        return entry
