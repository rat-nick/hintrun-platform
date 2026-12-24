"""The hint replay report (scripts/hint_replay.py) shows teachers' better hints next to
the model's (FR-64, ticket 042)."""

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from conftest import REPO_CONFIG
from staff_helpers import TEST_FILE

from hintrun.config import load_settings
from hintrun.llm import LLMResult, LLMTimeoutError, Prompt


def load_script() -> ModuleType:
    path = REPO_CONFIG.parent / "scripts" / "hint_replay.py"
    spec = importlib.util.spec_from_file_location("hint_replay", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def exported_case(**changes: Any) -> dict[str, Any]:
    case: dict[str, Any] = {
        "case": 1,
        "picked_because": "teacher_hint",
        "language": "python",
        "assignment": {"description": "Saberi.", "test_file": TEST_FILE},
        "code": "print(1)",
        "results": [
            {
                "name": "visible one",
                "hidden": False,
                "outcome": "failed",
                "output": "2",
                "stderr_tail": "",
                "duration_ms": 5,
                "peak_memory_kb": None,
            }
        ],
        "shown_hint": {
            "text": "MODEL_TEXT",
            "target_test": "visible one",
            "prompt_version": "v4",
            "model": "m",
            "used_reference_solution": False,
            "shown": False,
            "leak_check_reason": "code_block",
        },
        "teacher_hints": ["TEACHER_TEXT"],
        "rating": None,
        "next_outcome_on_target": None,
    }
    case.update(changes)
    return case


def test_report_shows_the_teacher_hint_next_to_the_rejected_production_hint() -> None:
    section = load_script().case_section(exported_case(), [])

    assert (
        "- **production (v4)** on visible one [rejected: code_block]: MODEL_TEXT"
        in section
    )
    assert "- **teacher**: TEACHER_TEXT" in section
    assert section.index("MODEL_TEXT") < section.index("TEACHER_TEXT")
    # The student never saw it, so nothing followed from it.
    assert "next submission on that test" not in section


def test_a_multi_line_teacher_hint_stays_in_its_list_item() -> None:
    case = exported_case(teacher_hints=["Prvi red.\n# drugi red"])

    section = load_script().case_section(case, [])

    assert "- **teacher**: Prvi red.\n  # drugi red" in section


def test_an_export_from_before_ticket_042_still_reads() -> None:
    case = exported_case()
    del case["teacher_hints"]
    case["shown_hint"] = {
        k: v
        for k, v in case["shown_hint"].items()
        if k not in ("shown", "leak_check_reason")
    }

    section = load_script().case_section(case, [])

    assert "- **production (v4)** on visible one: MODEL_TEXT" in section
    assert "next submission on that test: None" in section
    assert "**teacher**" not in section


def test_temperature_option_overrides_or_leaves_out_the_configured_one() -> None:
    script = load_script()
    settings = load_settings(REPO_CONFIG)

    assert script.with_temperature(settings, None) == settings
    vendor = script.with_temperature(settings, "default")
    assert vendor.llm.temperature is None
    assert "temperature the vendor's default" in script.heading([vendor])
    zero = script.with_temperature(settings, "0")
    assert zero.llm.temperature == 0.0
    assert "temperature 0." in script.heading([zero])
    for wrong in ("3", "abc"):
        with pytest.raises(ValueError):
            script.with_temperature(settings, wrong)


class RecordingProvider:
    """Answers with a valid hint and remembers which model it was built for."""

    def __init__(self, model: str, latency_ms: int) -> None:
        self.model = model
        self.latency_ms = latency_ms

    def generate(self, prompt: Prompt) -> LLMResult:
        return LLMResult(
            text='{"hint": "Pogledaj izlaz.", "related_test_case": "visible one"}',
            input_tokens=1_000_000,
            output_tokens=500_000,
            model=self.model,
            latency_ms=self.latency_ms,
        )


def replayable_case() -> dict[str, Any]:
    case = exported_case()
    case["assignment"].update(
        reference_solution=None, time_limit_ms=1000, memory_limit_mb=128
    )
    return case


def test_each_model_is_replayed_with_its_own_prices_and_named_in_the_report() -> None:
    script = load_script()
    models = script.model_settings(
        load_settings(REPO_CONFIG), ["cheap=1,2", "big=10.5,20"]
    )
    variant = script.parse_variant("v4")
    hints = [
        script.replay_case(
            replayable_case(),
            variant,
            1,
            settings,
            RecordingProvider(settings.llm.model, 1500),
            False,
        )
        for settings in models
    ]

    assert [h.model for h in hints] == ["cheap", "big"]
    assert [h.cost for h in hints] == [Decimal("2.0"), Decimal("20.5")]
    section = script.case_section(replayable_case(), hints)
    assert "**v4 #1 (cheap)**" in section and "**v4 #1 (big)**" in section


def test_without_model_the_configured_model_and_prices_are_used() -> None:
    script = load_script()
    settings = load_settings(REPO_CONFIG)

    assert script.model_settings(settings, None) == [settings]


@pytest.mark.parametrize(
    "spec", ["gpt", "gpt=1", "gpt=1,2,3", "gpt=a,2", "gpt=-1,2", "=1,2", "gpt=1,-2"]
)
def test_a_malformed_model_option_is_refused(spec: str) -> None:
    script = load_script()
    with pytest.raises(ValueError):
        script.model_settings(load_settings(REPO_CONFIG), [spec])


def test_main_stops_with_a_usage_error_before_any_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = load_script()
    called: list[str] = []
    monkeypatch.setattr(script, "build_provider", lambda llm: called.append("x"))
    monkeypatch.setattr(
        sys,
        "argv",
        ["hint_replay", "in.jsonl", str(tmp_path / "out.md"), "--model", "gpt=1"],
    )

    with pytest.raises(SystemExit) as stop:
        script.main()

    assert stop.value.code == 2
    assert called == []


def test_summary_has_a_row_per_model_with_cost_and_latency_including_failures() -> None:
    script = load_script()

    def hint(model: str, latency_ms: int, verdict: str = "shown") -> Any:
        return script.ReplayedHint(
            "v4", 1, "t", "x", verdict, Decimal("0.5"), model, latency_ms, 1000, 200
        )

    rows = script.summary(
        [
            hint("a", 2000),
            hint("a", 4000),
            hint("a", 12000, "failed: timeout"),
            hint("a", 6000),
            hint("b", 20000, "failed: timeout"),
        ]
    ).splitlines()

    assert len(rows) == 4  # header, rule, two models
    a = [c.strip() for c in rows[2].split("|")[1:-1]]
    # model, variant, hints, shown, rejected, failed, chosen, cost, per hint,
    # median, p90, max, over 10 s
    assert a == [
        *["a", "v4", "4", "3", "0", "1", "0 of 0", "2.0000", "0.5000"],
        *["4.0", "12.0", "12.0", "1", "1000", "200"],
    ]
    assert rows[3].endswith("| 20.0 | 20.0 | 20.0 | 1 | 1000 | 200 |")


def test_temperature_applies_to_every_model_and_the_heading_lists_them() -> None:
    script = load_script()
    base = script.with_temperature(load_settings(REPO_CONFIG), "0.3")
    models = script.model_settings(base, ["cheap=1,2", "big=3,4"])

    assert [m.llm.temperature for m in models] == [0.3, 0.3]
    assert "Models cheap, big, temperature 0.3." in script.heading(models)


class TimingOutProvider:
    def generate(self, prompt: Prompt) -> LLMResult:
        raise LLMTimeoutError("timeout")


def test_a_timed_out_hint_counts_the_whole_timeout_as_its_latency() -> None:
    script = load_script()
    settings = load_settings(REPO_CONFIG)

    hint = script.replay_case(
        replayable_case(),
        script.parse_variant("v4"),
        1,
        settings,
        TimingOutProvider(),
        False,
    )

    assert hint.verdict.startswith("failed")
    assert hint.latency_ms == settings.llm.timeout_s * 1000


def test_the_same_model_given_twice_is_refused() -> None:
    script = load_script()
    with pytest.raises(ValueError):
        script.model_settings(load_settings(REPO_CONFIG), ["a=1,2", "a=3,4"])
