"""Hint replay: run real failing cases through prompt variants, side by side.

A development tool for prompt work, not evaluation data (requirements 7 is his).

    uv run python scripts/hint_replay.py CASES.jsonl OUT.md \\
        [--variant profile] [--variant v4 --variant v5=path/to/prompt_dir] \\
        [--runs 2] [--with-reference] [--temperature 0.2|default] \\
        [--model gpt-x=0.40,1.60 --model gpt-y=2.00,8.00]

CASES.jsonl comes from scripts/hint_replay_export.sql, or is a synthetic set such as
scripts/replay_cases/nasm.jsonl. Each --variant is `name[=template_dir]`:
- `profile` (the default) uses the prompt of each case's language profile in
  config.toml (its hint_prompt), as the worker does for a Serbian class. An English
  class's prompt (hint_prompt_en, FR-85) is replayed by name: `--variant python-en-v1`.
- any other `name` alone loads that prompt version from src/hintrun/prompts ("v4",
  "nasm-v1") for every case.
- `=template_dir` loads system.txt, user.txt and an optional outcomes.toml from that
  folder instead (a draft).

The report puts each case's teachers' better hints (FR-64, `teacher_hints` in the
export) next to the production hint and the replayed ones.

A template gets the visible failing tests' input and expected output when its user.txt
uses {failing_test_details_with_io} (FR-58), as in production.

Everything else is the worker's own path: failing_tests_from_results with the case's
test file, build_prompt,
generate_hint (JSON validation, length limit, leak check with the reference, the
student's code and the leak rules of the case's language), with the model and limits
from config.toml. A case's language is `language` (Python when absent, as in exports
from before ticket 030). The reference counts only when its language
(`assignment.reference_language`) is the case's (FR-54): then the leak check sees it,
and with --with-reference the prompt does too (the "with" arm of FR-50). Without the
flag the prompt never has it (the "without" arm, as production ran until ticket 027).
A case may carry the test the student chose (FR-87): `"hint_choice": {"test": NAME}`
for a visible test or `{"hidden": true}` for "hidden tests"; the prompt gets it as the
worker gives it, and the report counts the hints on the chosen test.
--temperature overrides llm.temperature for this run; `default` sends none, so the
vendor's own default applies (only a replay can do that, the worker always sends it).
--model NAME=INPUT_PRICE,OUTPUT_PRICE (prices per million tokens in llm.cost_currency,
as in config.toml) may be repeated: every model replays every variant, and the summary
has a row per model and variant with cost per hint and latency. Without it the replay
uses llm.model and its configured prices. --temperature applies to every model.
Calls the configured provider: needs OPENAI_API_KEY (`uv run --env-file .env`).
"""

import argparse
import json
import math
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from hintrun.config import LanguageProfile, LLMConfig, Settings, load_settings
from hintrun.hint_choice import NO_CHOICE, HintChoice
from hintrun.hint_pipeline import (
    HintErrorReason,
    HintFailure,
    HintSuccess,
    generate_hint,
)
from hintrun.llm import LLMProvider
from hintrun.prompt_builder import (
    OUTCOMES_FILE,
    PromptTemplates,
    build_prompt,
    database_sql,
    failing_tests_from_results,
    hint_on_choice,
    load_outcome_descriptions,
    load_templates,
    numbered_lines,
    prompt_choice,
    shown_failing_tests,
)
from hintrun.providers import build_provider
from hintrun.results import JudgeResult
from hintrun.testcases import Case, HttpCase, cases_by_name, visible_case

# One line of the export: parsed JSON, shaped by scripts/hint_replay_export.sql.
JsonCase = dict[str, Any]
# Cases exported before ticket 030 have no language: everything was Python then.
DEFAULT_LANGUAGE = "python"
# The variant that takes each case's prompt from its language profile.
PROFILE_VARIANT = "profile"
# --temperature value that sends no temperature.
DEFAULT_TEMPERATURE = "default"


@dataclass(frozen=True)
class Variant:
    name: str
    # None: the prompt of the case's language profile (PROFILE_VARIANT).
    templates: PromptTemplates | None


@dataclass(frozen=True)
class ReplayedHint:
    variant: str
    run: int
    text: str | None
    target_test: str | None
    verdict: str  # "shown", "rejected: <rule>" or "failed: <reason>"
    cost: Decimal
    model: str
    # The pipeline's own latency, all attempts; a failed hint has one too.
    latency_ms: int
    # Tokens of all attempts, as the cost.
    input_tokens: int
    output_tokens: int
    # Whether the hint is about the chosen test (FR-87); None without a choice or hint.
    on_choice: bool | None = None


def parse_variant(spec: str) -> Variant:
    name, _, template_dir = spec.partition("=")
    templates: PromptTemplates | None
    if template_dir:
        folder = Path(template_dir)
        templates = PromptTemplates(
            system=(folder / "system.txt").read_text(encoding="utf-8"),
            user=(folder / "user.txt").read_text(encoding="utf-8"),
            outcome_descriptions=load_outcome_descriptions(folder / OUTCOMES_FILE),
        )
    elif name == PROFILE_VARIANT:
        templates = None
    else:
        templates = load_templates(name)
    return Variant(name=name, templates=templates)


def judge_results(case: JsonCase) -> list[JudgeResult]:
    return [
        JudgeResult(
            name=r["name"],
            outcome=r["outcome"],
            output=r["output"],
            duration_ms=r["duration_ms"],
            hidden=r["hidden"],
            stderr_tail=r["stderr_tail"] or None,
            peak_memory_kb=r["peak_memory_kb"],
        )
        for r in case["results"]
    ]


def case_choice(case: JsonCase) -> HintChoice:
    """The test the case's student chose (FR-87), or none."""
    choice = case.get("hint_choice")
    if choice is None:
        return NO_CHOICE
    return HintChoice(test=choice.get("test"), hidden=choice.get("hidden", False))


def case_profile(case: JsonCase, settings: Settings) -> LanguageProfile:
    language = case.get("language", DEFAULT_LANGUAGE)
    profile = settings.languages.get(language)
    if profile is None:
        sys.exit(f"case {case['case']}: no [languages.{language}] in the config")
    return profile


def case_reference(case: JsonCase) -> str | None:
    """The assignment's reference, if it is in the case's language (FR-54)."""
    assignment = case["assignment"]
    language = case.get("language", DEFAULT_LANGUAGE)
    if assignment.get("reference_language", DEFAULT_LANGUAGE) != language:
        return None
    reference: str | None = assignment["reference_solution"]
    return reference


def replay_case(
    case: JsonCase,
    variant: Variant,
    run: int,
    settings: Settings,
    provider: LLMProvider,
    with_reference: bool,
) -> ReplayedHint:
    hints_config = settings.hints
    assignment = case["assignment"]
    profile = case_profile(case, settings)
    templates = variant.templates
    prompt_version = variant.name
    if templates is None:
        if not profile.hint_prompt:
            sys.exit(f"case {case['case']}: its language has no hint_prompt")
        templates = load_templates(profile.hint_prompt)
        prompt_version = profile.hint_prompt
    reference = case_reference(case)
    prompt_reference = reference if with_reference else None
    # As the worker: a prompt without {chosen_test} gets no choice (an older version).
    choice = prompt_choice(templates, case_choice(case))
    failing = failing_tests_from_results(
        judge_results(case),
        hints_config.max_output_chars,
        cases_by_name(assignment["test_file"]),
    )
    prompt = build_prompt(
        templates,
        assignment=assignment["description"],
        code=case["code"],
        failing_tests=failing,
        reference_solution=prompt_reference,
        max_code_chars=hints_config.max_prompt_code_chars,
        max_failing_tests=hints_config.max_failing_tests,
        time_limit_ms=assignment["time_limit_ms"],
        memory_limit_mb=assignment["memory_limit_mb"],
        database=database_sql(assignment["test_file"]),
        max_web_details_chars=hints_config.max_web_details_chars,
        choice=choice,
    )
    shown = shown_failing_tests(failing, hints_config.max_failing_tests, choice)
    outcome = generate_hint(
        provider,
        prompt,
        allowed_test_names=[t.name for t in shown],
        reference_solution=reference,
        prompt_reference=prompt_reference,
        student_code=case["code"],
        hints_config=hints_config,
        llm_config=settings.llm,
        prompt_version=prompt_version,
        leak_rules=profile.hint_leak_rules,
    )
    if isinstance(outcome, HintSuccess):
        verdict = (
            "shown"
            if outcome.leak_check_passed
            else f"rejected: {outcome.leak_check_reason}"
        )
        on_choice = hint_on_choice(outcome.target_test, shown, choice)
        return ReplayedHint(
            variant.name,
            run,
            outcome.text,
            outcome.target_test,
            verdict,
            outcome.cost,
            settings.llm.model,
            outcome.latency_ms,
            outcome.input_tokens,
            outcome.output_tokens,
            on_choice,
        )
    return ReplayedHint(
        variant.name,
        run,
        None,
        None,
        f"failed: {outcome.error_reason}",
        outcome.cost,
        settings.llm.model,
        failed_latency_ms(outcome, settings),
        outcome.input_tokens,
        outcome.output_tokens,
    )


def failed_latency_ms(outcome: HintFailure, settings: Settings) -> int:
    """A timed-out call adds no latency in the pipeline (no result came back), but the
    caller waited the whole timeout: count that, or a slow model looks instant."""
    if outcome.error_reason == HintErrorReason.TIMEOUT:
        return outcome.latency_ms + settings.llm.timeout_s * 1000
    return outcome.latency_ms


def case_section(case: JsonCase, hints: list[ReplayedHint]) -> str:
    language = case.get("language", DEFAULT_LANGUAGE)
    heading = (
        f"## Case {case['case']} ({language}, {case['picked_because']}, "
        f"rated: {case['rating']})"
    )
    lines = [heading, ""]
    lines += [
        "### Assignment",
        "",
        "```text",
        case["assignment"]["description"].strip(),
        "```",
        "",
    ]
    lines += ["### Code", "", "```text", numbered_lines(case["code"]), "```", ""]
    lines += ["### Failing tests", ""]
    tests = cases_by_name(case["assignment"]["test_file"])
    for r, result in zip(case["results"], judge_results(case), strict=True):
        if r["outcome"] == "passed":
            continue
        lines.append(
            f"- **{r['name']}**{' (hidden)' if r['hidden'] else ''}: {r['outcome']}"
        )
        test = visible_case(result, tests)
        if isinstance(test, Case):
            lines.append(
                f"  - input: `{test.input.strip()!r}` expected: `{test.expected_output.strip()!r}`"
            )
            lines.append(f"  - printed: `{(r['output'] or '').strip()[:200]!r}`")
        if isinstance(test, HttpCase):  # a web case (FR-78): its requests in order
            requests = ", ".join(f"{s.method} {s.path}" for s in test.steps)
            lines.append(f"  - requests: {requests}")
        if r["stderr_tail"]:
            lines.append(
                f"  - stderr: `{r['stderr_tail'].strip().splitlines()[-1][:200]}`"
            )
    choice = case_choice(case)
    if choice.kind != "none":
        chosen = "hidden tests" if choice.hidden else f"**{choice.test}**"
        lines += ["", f"The student chose: {chosen}"]
    shown = case["shown_hint"]
    lines += ["", "### Hints", ""]
    if shown is not None:  # a synthetic case has no production hint
        # Exports from before ticket 042 have only hints the student saw.
        seen = shown.get("shown", True)
        verdict = "" if seen else f" [rejected: {shown['leak_check_reason']}]"
        lines.append(
            f"- **production ({shown['prompt_version']})** on {shown['target_test']}{verdict}: {shown['text']}"
        )
        if seen:  # the student never saw a rejected hint, so it led to nothing
            lines.append(
                f"  - next submission on that test: {case['next_outcome_on_target']}"
            )
    # FR-64: what a teacher would have said instead, as the answer to compare with.
    # Indented, so a line break in it stays inside the list item.
    for text in case.get("teacher_hints", []):
        lines.append("- **teacher**: " + text.replace("\n", "\n  "))
    for hint in hints:
        about = f" on {hint.target_test}" if hint.target_test else ""
        if hint.on_choice is False:
            about += " (not the chosen test)"
        lines.append(
            f"- **{hint.variant} #{hint.run} ({hint.model})**{about} [{hint.verdict}]: {hint.text or '-'}"
        )
    return "\n".join(lines) + "\n"


# The target for a hint (P-17): count the ones slower than this.
SLOW_HINT_S = 10


def percentile(sorted_values: list[float], fraction: float) -> float:
    """Nearest-rank percentile of a non-empty sorted list."""
    rank = max(1, math.ceil(fraction * len(sorted_values)))
    return sorted_values[rank - 1]


def summary(all_hints: list[ReplayedHint]) -> str:
    rows = [
        (
            "| model | variant | hints | shown | rejected | failed | on the chosen test "
            "| cost | cost per hint | median s | p90 s | max s | over 10 s | input tokens | output tokens |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for model, name in dict.fromkeys((h.model, h.variant) for h in all_hints):
        mine = [h for h in all_hints if (h.model, h.variant) == (model, name)]
        shown = sum(h.verdict == "shown" for h in mine)
        rejected = sum(h.verdict.startswith("rejected") for h in mine)
        failed = sum(h.verdict.startswith("failed") for h in mine)
        # Of the hints with a choice and a target, shown or rejected alike.
        with_choice = [h for h in mine if h.on_choice is not None]
        on_choice = sum(bool(h.on_choice) for h in with_choice)
        cost = sum((h.cost for h in mine), Decimal(0))
        seconds = sorted(h.latency_ms / 1000 for h in mine)
        slow = sum(s > SLOW_HINT_S for s in seconds)
        rows.append(
            f"| {model} | {name} | {len(mine)} | {shown} | {rejected} | {failed} "
            f"| {on_choice} of {len(with_choice)} | {cost:.4f} "
            f"| {cost / len(mine):.4f} | {percentile(seconds, 0.5):.1f} "
            f"| {percentile(seconds, 0.9):.1f} | {seconds[-1]:.1f} | {slow} "
            f"| {sum(h.input_tokens for h in mine) / len(mine):.0f} "
            f"| {sum(h.output_tokens for h in mine) / len(mine):.0f} |"
        )
    return "\n".join(rows) + "\n"


def with_temperature(settings: Settings, option: str | None) -> Settings:
    """The settings with --temperature applied. ValueError: not a number from 0 to 2."""
    if option is None:
        return settings
    value = None if option == DEFAULT_TEMPERATURE else float(option)
    llm = LLMConfig.model_validate({**settings.llm.model_dump(), "temperature": value})
    return settings.model_copy(update={"llm": llm})


def parse_model(spec: str, base: Settings) -> Settings:
    """The settings for one --model NAME=INPUT,OUTPUT. ValueError: malformed."""
    name, separator, prices = spec.partition("=")
    parts = prices.split(",")
    if not name or not separator or len(parts) != 2:
        raise ValueError(spec)
    try:
        input_price, output_price = (Decimal(p) for p in parts)
    except ArithmeticError as error:  # decimal.InvalidOperation
        raise ValueError(spec) from error
    llm = LLMConfig.model_validate(
        {
            **base.llm.model_dump(),
            "model": name,
            "input_price_per_1m_tokens": input_price,
            "output_price_per_1m_tokens": output_price,
        }
    )  # a negative price: pydantic's ValidationError, a ValueError too
    return base.model_copy(update={"llm": llm})


def model_settings(base: Settings, specs: list[str] | None) -> list[Settings]:
    """One settings per model to replay; the configured model when none is given."""
    if not specs:
        return [base]
    models = [parse_model(spec, base) for spec in specs]
    names = [m.llm.model for m in models]
    if len(set(names)) != len(names):  # the summary groups rows by model name
        raise ValueError("a model is given twice")
    return models


def heading(models: list[Settings]) -> str:
    temperature = models[0].llm.temperature
    shown = "the vendor's default" if temperature is None else f"{temperature:g}"
    names = ", ".join(m.llm.model for m in models)
    label = "Models" if len(models) > 1 else "Model"
    return f"# Hint replay\n\n{label} {names}, temperature {shown}.\n\n"


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("cases", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--variant",
        action="append",
        help=f"a prompt to replay with (default: {PROFILE_VARIANT})",
    )
    parser.add_argument(
        "--with-reference",
        action="store_true",
        help="put the reference in the prompt when it is in the case's language",
    )
    parser.add_argument(
        "--runs", type=int, default=1, help="hints per case and variant"
    )
    parser.add_argument(
        "--temperature",
        help="a number from 0 to 2, or `default` to send none (default: llm.temperature)",
    )
    parser.add_argument(
        "--model",
        action="append",
        help="NAME=INPUT_PRICE,OUTPUT_PRICE per million tokens; repeat to compare"
        " models (default: llm.model with its configured prices)",
    )
    parser.add_argument(
        "--only", type=int, action="append", help="replay only these case numbers"
    )
    args = parser.parse_args()

    settings = load_settings()
    try:
        settings = with_temperature(settings, args.temperature)
    except ValueError:  # pydantic's ValidationError too
        parser.error("--temperature: a number from 0 to 2, or `default`")
    try:
        models = model_settings(settings, args.model)
    except ValueError:  # pydantic's ValidationError too
        parser.error("--model: NAME=INPUT_PRICE,OUTPUT_PRICE, prices of 0 or more")
    providers: list[LLMProvider] = []
    for m in models:
        provider = build_provider(m.llm)
        if provider is None:
            sys.exit("llm.provider is empty in the config: no hints to replay")
        providers.append(provider)
    variants = [parse_variant(spec) for spec in args.variant or [PROFILE_VARIANT]]
    cases = [
        json.loads(line)
        for line in args.cases.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if args.only:
        cases = [c for c in cases if c["case"] in args.only]

    sections = []
    all_hints: list[ReplayedHint] = []
    for case in cases:
        hints = [
            replay_case(case, variant, run, model, provider, args.with_reference)
            for model, provider in zip(models, providers, strict=True)
            for variant in variants
            for run in range(1, args.runs + 1)
        ]
        all_hints += hints
        sections.append(case_section(case, hints))
        print(
            f"case {case['case']}: {', '.join(h.verdict for h in hints)}",
            file=sys.stderr,
        )

    args.out.write_text(
        heading(models) + summary(all_hints) + "\n" + "\n".join(sections),
        encoding="utf-8",
    )
    print(f"wrote {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
