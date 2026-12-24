import pytest

from hintrun.fake_llm import FakeLLM
from hintrun.llm import LLMError, LLMProvider, LLMResult, LLMTimeoutError, Prompt


def make_result(text: str, input_tokens: int = 10) -> LLMResult:
    return LLMResult(
        text=text,
        input_tokens=input_tokens,
        output_tokens=5,
        model="fake-model",
        latency_ms=1,
    )


def make_prompt(label: str = "a") -> Prompt:
    return Prompt(system=f"system {label}", user=f"user {label}")


def test_returns_scripted_results_in_order() -> None:
    first = make_result("first", input_tokens=10)
    second = make_result("second", input_tokens=20)
    fake = FakeLLM([first, second])

    assert fake.generate(make_prompt()) == first
    assert fake.generate(make_prompt()) == second


def test_raises_scripted_error() -> None:
    fake = FakeLLM([LLMTimeoutError("slow")])

    with pytest.raises(LLMTimeoutError, match="slow"):
        fake.generate(make_prompt())


def test_error_entry_is_consumed_and_the_next_entry_is_returned() -> None:
    # The shape of a retry: the provider fails once, then answers.
    answer = make_result("recovered")
    fake = FakeLLM([LLMError("boom"), answer])

    with pytest.raises(LLMError, match="boom"):
        fake.generate(make_prompt())

    assert fake.generate(make_prompt()) == answer


def test_records_every_prompt_including_one_that_raised() -> None:
    fake = FakeLLM([LLMError("boom"), make_result("ok")])
    failed_call = make_prompt("1")
    ok_call = make_prompt("2")

    with pytest.raises(LLMError):
        fake.generate(failed_call)
    fake.generate(ok_call)

    assert fake.prompts == [failed_call, ok_call]


def test_raises_a_clear_error_when_the_script_runs_out() -> None:
    fake = FakeLLM([])

    with pytest.raises(AssertionError, match="more times than it was scripted"):
        fake.generate(make_prompt())


def test_running_out_of_script_is_not_a_provider_failure() -> None:
    # The pipeline treats LLMError as "the provider failed". Running out of script must
    # not look like that, or a runaway retry loop would pass as a handled outage.
    fake = FakeLLM([])

    with pytest.raises(BaseException) as raised:
        fake.generate(make_prompt())

    assert not isinstance(raised.value, LLMError)


def test_the_call_that_ran_out_of_script_is_still_recorded() -> None:
    fake = FakeLLM([])
    prompt = make_prompt()

    with pytest.raises(AssertionError):
        fake.generate(prompt)

    assert fake.prompts == [prompt]


def test_does_not_empty_the_list_it_was_given() -> None:
    script: list[LLMResult | LLMError] = [make_result("one"), make_result("two")]
    fake = FakeLLM(script)

    fake.generate(make_prompt())
    fake.generate(make_prompt())

    assert len(script) == 2


def test_satisfies_the_provider_protocol() -> None:
    # mypy checks this assignment: it fails the type check if the fake drifts from
    # the interface the pipeline depends on.
    provider: LLMProvider = FakeLLM([make_result("ok")])

    assert provider.generate(make_prompt()).text == "ok"
