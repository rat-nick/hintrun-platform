from decimal import Decimal

import pytest

from hintrun.llm import LLMResult, compute_cost


def make_result(input_tokens: int, output_tokens: int) -> LLMResult:
    return LLMResult(
        text="dummy",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        model="dummy_model",
        latency_ms=100,
    )


@pytest.mark.parametrize(
    "input_tokens, output_tokens, input_price, output_price, expected_cost",
    [
        (1_000_000, 1_000_000, "3", "15", "18"),
        (0, 0, "3", "15", "0"),
        # Asymmetric token counts: these fail if the two prices are swapped.
        (1_000_000, 0, "3", "15", "3"),
        (0, 1_000_000, "3", "15", "15"),
        (500_000, 0, "3", "15", "1.5"),
        (0, 200_000, "3", "15", "3"),
        (1_000, 1_000, "3", "15", "0.018"),
        # Both sides non-zero with different counts, so the sum is checked too.
        (2_000_000, 500_000, "3", "15", "13.5"),
        # A free model costs nothing, whatever the token counts.
        (123_456, 654_321, "0", "0", "0"),
    ],
)
def test_compute_cost(
    input_tokens: int,
    output_tokens: int,
    input_price: str,
    output_price: str,
    expected_cost: str,
) -> None:
    cost = compute_cost(
        make_result(input_tokens, output_tokens),
        input_price_per_1m_tokens=Decimal(input_price),
        output_price_per_1m_tokens=Decimal(output_price),
    )

    assert cost == Decimal(expected_cost)


@pytest.mark.parametrize(
    "input_tokens, input_price, expected_cost",
    [
        # 1 token at 0.15 per million is 0.00000015: half a unit above the 7th place,
        # and half-even rounds the tie to the even digit, 2.
        (1, "0.15", "0.0000002"),
        # 0.00000025 is also a tie; half-even gives 2, where half-up would give 3.
        (1, "0.25", "0.0000002"),
        # 0.00000005 is a tie too; half-even rounds it down to 0.
        (1, "0.05", "0"),
        # Clearly below and clearly above a tie.
        (1, "0.04", "0"),
        (1, "0.06", "0.0000001"),
    ],
)
def test_compute_cost_rounds_to_seven_places(
    input_tokens: int, input_price: str, expected_cost: str
) -> None:
    cost = compute_cost(
        make_result(input_tokens, 0),
        input_price_per_1m_tokens=Decimal(input_price),
        output_price_per_1m_tokens=Decimal(0),
    )

    assert cost == Decimal(expected_cost)


def test_compute_cost_result_has_exactly_seven_decimal_places() -> None:
    cost = compute_cost(
        make_result(1_000_000, 0),
        input_price_per_1m_tokens=Decimal(3),
        output_price_per_1m_tokens=Decimal(15),
    )

    # The DB column is numeric(10,7); the exponent shows the value is already quantized.
    assert cost.as_tuple().exponent == -7


def test_compute_cost_prices_must_be_passed_by_name() -> None:
    # Keyword-only on purpose: two Decimals in a row are easy to swap by accident.
    with pytest.raises(TypeError):
        compute_cost(
            make_result(1, 1),
            Decimal(3),  # type: ignore
            Decimal(15),
        )
