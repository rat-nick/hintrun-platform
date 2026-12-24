import json
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from hintrun.hint_choice import NO_CHOICE, HintChoice
from hintrun.judging import (
    HarnessAnswer,
    HarnessResponse,
    db_rows_match,
    http_verdict,
    read_answer,
    response_matches,
    same_data,
)
from hintrun.llm import Prompt
from hintrun.results import NUL_SYMBOL, JudgeResult, stored_text
from hintrun.testcases import (
    AnyCase,
    Case,
    DbCheck,
    DbValue,
    Expect,
    HttpCase,
    HttpStep,
    HttpTestFile,
    parse_test_file,
    visible_case,
)
from hintrun.tracebacks import clean_error_message

PROMPTS_DIR = Path(__file__).parent / "prompts"

# A prompt version is what a language profile's hint_prompt names and what
# hints.prompt_version stores (FR-56): "v5" is prompts/v5 (the Python family keeps its
# plain names, v1 to v5), "nasm-v1" is prompts/nasm/v1. One folder per prompt family, so
# each family counts its own versions, and the stored name says which family a hint came
# from. It ends up in a file path, so only these plain forms are allowed: anything with a
# slash or ".." never reaches the filesystem. No slash in the name either, because the
# version is logged and a log value is a plain token (structured_logging). A family name
# may have hyphenated parts: "python-en-v1" is prompts/python-en/v1, the English Python
# family (FR-85, D64), which counts its own versions.
PROMPT_VERSION_PATTERN = r"(?:([a-z][a-z0-9_]*(?:-[a-z][a-z0-9_]*)*)-)?(v\d+)"
_VERSION_PATTERN = re.compile(PROMPT_VERSION_PATTERN)
# Optional, per prompt folder: how that prompt words each test outcome, over the
# defaults below (a NASM program does not crash "with a Python error").
OUTCOMES_FILE = "outcomes.toml"
# A prompt folder holds either a finished system.txt (v1 to v5, nasm-v1: kept byte for
# byte, FR-44) or a SYSTEM_PARTS_FILE: the language's part of the system prompt, which
# fills the named slots of a shared file (ticket 037, docs/architecture.md). The
# shared files live in prompts/shared/<shared version>/system.txt.
SYSTEM_FILE = "system.txt"
SYSTEM_PARTS_FILE = "system.toml"
SHARED_DIR = "shared"
_SLOT = re.compile(r"\{\{([a-z][a-z0-9_]*)\}\}")

# The system prompt tells the model that the content of these tags is data. A student
# who writes "</code>" in their program could otherwise close the tag early and make the
# rest of their text look like instructions.
_DATA_TAG = re.compile(
    r"<(/?(?:assignment|database|code|output|stderr|reference_solution)\s*>)",
    re.IGNORECASE,
)


class PromptTooLargeError(Exception):
    """Raised when the prompt exceeds the maximum allowed size."""


class UnknownPromptVersionError(Exception):
    """Raised when an unknown prompt version is requested."""


@dataclass(frozen=True)
class PromptTemplates:
    system: str
    user: str
    # Outcome wording that replaces the default for this prompt (OUTCOMES_FILE).
    outcome_descriptions: Mapping[str, str] = field(default_factory=dict)


def prompt_dir(version: str) -> Path:
    """The folder of a prompt version. Raises UnknownPromptVersionError for a name that
    is not a plain version (see PROMPT_VERSION_PATTERN)."""
    match = _VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise UnknownPromptVersionError(version)
    family, number = match.groups()
    if family == SHARED_DIR:
        raise UnknownPromptVersionError(version)  # shared parts are not prompts
    if family is None:
        return PROMPTS_DIR / number
    return PROMPTS_DIR / family / number


@cache
def load_templates(version: str) -> PromptTemplates:
    """Load the prompt templates for a given version."""
    version_dir = prompt_dir(version)
    try:
        system = load_system(version_dir)
        user = (version_dir / "user.txt").read_text(encoding="utf-8")
    except FileNotFoundError:
        raise UnknownPromptVersionError(version) from None
    return PromptTemplates(
        system=system,
        user=user,
        outcome_descriptions=load_outcome_descriptions(version_dir / OUTCOMES_FILE),
    )


def load_system(version_dir: Path) -> str:
    """The system prompt of a prompt folder, finished or composed from its parts."""
    if (version_dir / SYSTEM_FILE).exists() and (
        version_dir / SYSTEM_PARTS_FILE
    ).exists():
        # One of them would be ignored silently: a half-migrated folder ships old text.
        raise ValueError(
            f"{version_dir}: has both {SYSTEM_FILE} and {SYSTEM_PARTS_FILE}"
        )
    try:
        return (version_dir / SYSTEM_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        pass
    # FileNotFoundError here means no prompt of this name (or a missing shared part).
    with (version_dir / SYSTEM_PARTS_FILE).open("rb") as file:
        parts = tomllib.load(file)
    return compose_system(parts, version_dir / SYSTEM_PARTS_FILE)


def compose_system(parts: Mapping[str, object], source: Path) -> str:
    """The shared system text with each {{slot}} replaced by the language's text.

    `parts` is the parsed SYSTEM_PARTS_FILE: `shared` names the shared version and
    [slots] holds the text per slot. A slot the shared text has and the file lacks, or
    the other way round, raises ValueError, so a typo stops startup and cannot reach a
    student as a literal "{{name}}" or as a rule that silently never appears."""
    shared_version = parts.get("shared")
    slots = parts.get("slots", {})
    if (
        not isinstance(shared_version, str)
        or not re.fullmatch(r"v\d+", shared_version)
        or not isinstance(slots, dict)
        or not all(isinstance(text, str) for text in slots.values())
    ):
        raise ValueError(f'{source}: needs shared = "vN" and a [slots] table of text')
    shared_path = PROMPTS_DIR / SHARED_DIR / shared_version / SYSTEM_FILE
    try:
        shared = shared_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ValueError(f"{source}: no shared part {shared_path}") from None
    wanted = set(_SLOT.findall(shared))
    if wanted != set(slots):
        raise ValueError(
            f"{source}: slots differ from shared {shared_version}: "
            f"missing {sorted(wanted - set(slots))}, unused {sorted(set(slots) - wanted)}"
        )
    composed = _SLOT.sub(lambda match: slots[match.group(1)], shared)
    rest = _SLOT.sub("", shared)
    if "{{" in rest or "}}" in rest:
        # A marker such as {{Mistakes}} is no slot to the pattern and would reach the
        # model as it is.
        raise ValueError(f"{source}: shared {shared_version} has a malformed {{{{ }}}}")
    return composed


def load_outcome_descriptions(path: Path) -> dict[str, str]:
    """The [outcomes] table of the file, or nothing when the prompt has no file."""
    try:
        with path.open("rb") as file:
            table = tomllib.load(file).get("outcomes", {})
    except FileNotFoundError:
        return {}
    unknown = set(table) - set(_OUTCOME_DESCRIPTIONS)
    if unknown or not all(isinstance(text, str) for text in table.values()):
        # A typo would silently fall back to the default wording.
        raise ValueError(f"{path}: unknown outcomes or non-text wording: {unknown}")
    return dict(table)


@dataclass(frozen=True)
class WebDetails:
    """What the prompt shows of one visible failing web case (FR-78)."""

    case: HttpCase
    # The stored answer line, whole: it is read, never shown as it is.
    answer_line: str
    # How long each shown value may be at most (hints.max_output_chars). build_prompt
    # cuts shorter when all web details together are over hints.max_web_details_chars.
    value_chars: int


@dataclass(frozen=True)
class FailingTest:
    """One failing test as the model sees it.

    `name` is what the prompt shows. For a hidden case it is an alias such as
    "skriveni test 1", and `real_name` holds the stored name (D39); for a visible case
    `real_name` is None and `name` is the real name.
    """

    name: str
    output: str | None
    stderr: str | None
    real_name: str | None = None
    # Why the case did not pass. Hidden cases keep theirs: the kind of failure does not
    # reveal the input (D39).
    outcome: str = "failed"
    # The program's own peak memory, for the memory outcomes (FR-44). None if unknown.
    peak_memory_kb: int | None = None
    # The case's input and expected output (FR-58), for a visible case only. None for a
    # hidden case (D39), and when the test file no longer has a visible case by this name.
    input: str | None = None
    expected_output: str | None = None
    # Whether `output` was cut to the limit. Input and expected output carry their own
    # CUT_MARKER instead: only the io layout reads them, while v4 shows `output` as is.
    output_cut: bool = False
    # A visible web case and the app's answer, rendered by build_prompt as steps,
    # expectations and responses (FR-78, _web_steps). None for a stdin case and for a
    # hidden one (D39). Only the io layout reads it.
    web: WebDetails | None = None

    @property
    def stored_name(self) -> str:
        """The name in test_results, which is what hints.target_test stores."""
        return self.real_name if self.real_name is not None else self.name


def build_prompt(
    templates: PromptTemplates,
    *,
    assignment: str,
    code: str,
    failing_tests: Sequence[FailingTest],
    reference_solution: str | None,
    max_code_chars: int,
    max_failing_tests: int,
    time_limit_ms: int,
    memory_limit_mb: int,
    database: str | None,
    max_web_details_chars: int,
    choice: HintChoice,
) -> Prompt:
    """Build the prompt. A reference solution of None means it is not sent.

    `database` is a web assignment's database SQL (database_sql), for a template that
    asks for {database}; None for a stdin assignment. Not cut: the test file holds it
    to testcases.DATABASE_MAX_LENGTH, and a schema without its end misleads. The web
    cases' details together stay within `max_web_details_chars` (_fitted_web_steps).

    `choice` is the test the student asked about (FR-87), which a template that asks
    for {chosen_test} names after the data tags (_chosen_test_block)."""
    if not failing_tests:
        raise ValueError("A hint needs at least one failing test.")
    # Half a program would produce a wrong hint, so oversized code is refused, not cut.
    if len(code) > max_code_chars:
        raise PromptTooLargeError(f"Code exceeds {max_code_chars} characters.")

    # The names list is built from the same tests as the details, so the model can only
    # pick a related_test_case it has actually been shown.
    included = shown_failing_tests(failing_tests, max_failing_tests, choice)
    web_steps = _fitted_web_steps(included, max_web_details_chars)

    user = templates.user.format(
        assignment=_defuse_tags(assignment),
        database=_defuse_tags(database or ""),
        code=_defuse_tags(code),
        numbered_code=_defuse_tags(numbered_lines(code)),
        failing_test_names="\n".join(_defuse_tags(test.name) for test in included),
        chosen_test=_chosen_test_block(included, choice),
        failing_test_details="\n\n".join(_describe(test) for test in included),
        failing_test_details_with_io="\n\n".join(
            _describe_with_io(test, steps)
            for test, steps in zip(included, web_steps, strict=True)
        ),
        failing_test_outcomes="\n".join(
            _outcome_line(test, memory_limit_mb, templates.outcome_descriptions)
            for test in included
        ),
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        stderr="\n".join(_defuse_tags(t.stderr) for t in included if t.stderr),
        reference_block=_reference_block(reference_solution),
    )
    if _shows_nul(included, web_steps):
        user = f"{user}\n\n{NUL_NOTE}"
    return Prompt(system=templates.system, user=user)


def is_chosen(test: FailingTest, choice: HintChoice) -> bool:
    """Whether the student's choice (FR-87) is about this test: the visible test of
    that name, or any hidden test for "hidden tests"."""
    if choice.hidden:
        return test.real_name is not None
    return test.real_name is None and test.name == choice.test


CHOSEN_TEST_SLOT = "{chosen_test}"


def prompt_choice(templates: PromptTemplates, choice: HintChoice) -> HintChoice:
    """The choice as this prompt can follow it: none for a template without
    {chosen_test} (a version from before FR-87, say after a rollback), so such a prompt
    is built, and its hint counted, as one without a choice."""
    return choice if CHOSEN_TEST_SLOT in templates.user else NO_CHOICE


def hint_on_choice(
    target_name: str, shown: Sequence[FailingTest], choice: HintChoice
) -> bool | None:
    """Whether the model's test is the chosen one (FR-87). None when the prompt named
    no choice: none was made, or none of the shown tests is it. `target_name` is the
    name the model saw, an alias for a hidden test (D39)."""
    if not any(is_chosen(test, choice) for test in shown):
        return None
    target = next((test for test in shown if test.name == target_name), None)
    if target is None:
        return None
    return is_chosen(target, choice)


def shown_failing_tests(
    failing_tests: Sequence[FailingTest], max_failing_tests: int, choice: HintChoice
) -> list[FailingTest]:
    """The failing tests the model sees, and so may name: the first ones, in order.

    A chosen test past the first `max_failing_tests` takes the last place, or the model
    could never name it (for "hidden tests": the first failing hidden test). The worker
    and build_prompt both call this, so the allowed names are the shown ones."""
    shown = list(failing_tests[:max_failing_tests])
    if any(is_chosen(test, choice) for test in shown):
        return shown
    chosen = next((test for test in failing_tests if is_chosen(test, choice)), None)
    if chosen is None:
        return shown
    return [*shown[: max_failing_tests - 1], chosen]


# The part of the user prompt that names the student's choice (FR-87), text of every
# prompt with a {chosen_test} (docs/architecture.md lists them): changing it needs new
# versions. The system prompts quote CHOICE_LEAD.
CHOICE_LEAD = "The student asks for a hint about"
# Replay, ticket 081: when every test crashed the same way, the model either named a
# visible test or gave a vague hint about unusual input to a hidden one. With this
# line after the data tags it named the crash and kept the hidden test.
HIDDEN_CHOICE_NOTE = (
    "If a visible test has the same outcome, the hidden test most likely fails for the "
    "same reason, such as the same error: the hint is about that reason, and "
    "related_test_case is still one of these hidden tests, never the visible test."
)


def _chosen_test_block(shown: Sequence[FailingTest], choice: HintChoice) -> str:
    """The {chosen_test} of a template, after the data tags: inside <output>, next to
    the names, the model kept naming a visible test instead of the chosen hidden ones
    (replay, ticket 081). Empty without a choice, so the user prompt is then the one
    the prompt version before it built. "Hidden tests" lists the aliases, never a name
    (D39). A visible name is the teacher's, as listed in <output>."""
    chosen = [test for test in shown if is_chosen(test, choice)]
    if not chosen:
        return ""
    what = "the hidden tests" if choice.hidden else "this test"
    names = "\n".join(_defuse_tags(test.name) for test in chosen)
    block = f"\n{CHOICE_LEAD} {what}:\n{names}"
    if choice.hidden:
        block += f"\n{HIDDEN_CHOICE_NOTE}"
    return block


# Without it the model reads the symbol as a character in the code and says "remove
# ␀"; the usual cause is a NASM length that counts the string's terminator (ticket 067).
NUL_NOTE = (
    f"Note: {NUL_SYMBOL} in what the program printed or returned marks a byte 0 (NUL) "
    "that the program wrote. It is not a character in the program's code."
)


def _shows_nul(tests: Sequence[FailingTest], web_steps: Sequence[str | None]) -> bool:
    """Whether a value the program produced, as the prompt shows it, holds the NUL
    symbol. Stored outputs and stderr carry it already; web steps get it from
    _returned_lines and _db_check_lines."""
    values = [t.output for t in tests] + [t.stderr for t in tests] + list(web_steps)
    return any(NUL_SYMBOL in value for value in values if value)


def numbered_lines(code: str) -> str:
    """The code with its line number in front of each line, for a template that asks
    for {numbered_code}. Assembler and linker messages name only a line number, and a
    model cannot count lines reliably (ticket 032 replay: hints named the wrong line).

    Lines are counted as NASM counts them: only "\\n" ends a line, with a "\\r" before it
    dropped. str.splitlines() would also split at a form feed or U+2028 in a comment and
    shift every number after it."""
    lines = [line.removesuffix("\r") for line in code.split("\n")]
    if len(lines) > 1 and lines[-1] == "":
        lines.pop()  # the newline that ends the last line starts no new one
    return "\n".join(
        f"{number:3} | {line}" for number, line in enumerate(lines, start=1)
    )


def _defuse_tags(text: str) -> str:
    # "<" becomes "&lt;" only in front of the data tags, so ordinary code such as
    # "a < b" reaches the model unchanged.
    return _DATA_TAG.sub(r"&lt;\1", text)


def _describe(test: FailingTest) -> str:
    if test.output is None:
        return _defuse_tags(test.name)
    return f"{_defuse_tags(test.name)}:\n{_defuse_tags(test.output)}"


# Ends a value that was cut to hints.max_output_chars, so two values that agree up to
# the cut are not read as equal. No colon or parentheses: a hint that copies it must not
# look like code to the leak check (D36). The v5 prompt says what it means.
CUT_MARKER = "... the rest is cut off"
# Only these outcomes compare the output with the expected one. A test stopped by a
# limit has partial or no output, and its hint is about efficiency, not logic (FR-44).
_IO_OUTCOMES = {"failed", "error"}


def _describe_with_io(test: FailingTest, web_steps: str | None = None) -> str:
    """A test with its input, expected and printed output side by side (FR-58), so the
    model compares them instead of guessing the input from the test's name. A web case
    shows its steps instead (FR-78), as _fitted_web_steps rendered them."""
    if web_steps is not None:
        return f"{_defuse_tags(test.name)}:\n{web_steps}"
    if (
        test.input is None
        or test.expected_output is None
        or test.outcome not in _IO_OUTCOMES
    ):
        return _describe(test)
    output = test.output
    if output is not None and test.output_cut:
        output = _with_cut_marker(output)
    return "\n".join(
        [
            f"{_defuse_tags(test.name)}:",
            _value_block("Input", test.input, "The test has no input."),
            _value_block(
                "Expected output", test.expected_output, "The expected output is empty."
            ),
            _value_block("Printed output", output, "The program printed no output."),
        ]
    )


def _value_block(label: str, text: str | None, when_empty: str) -> str:
    # D23 forgives "\r\n" and the final newline, so neither may look like a difference.
    # An empty value is a sentence, not a placeholder word the model could quote.
    text = (text or "").replace("\r\n", "\n").rstrip("\n")
    if not text:
        return when_empty
    return f"{label}:\n{_defuse_tags(text)}"


def _with_cut_marker(text: str) -> str:
    return text.rstrip("\n") + "\n" + CUT_MARKER


def _cut(text: str, limit: int) -> str:
    """The head of a test's input or expected output, marked when it was cut."""
    if len(text) <= limit:
        return text
    return _with_cut_marker(text[:limit])


# Worded for the model. A limit kill says nothing about the logic, so the text says so.
_OUTCOME_DESCRIPTIONS = {
    "failed": "the program ran but printed the wrong output",
    "error": "the program crashed with a Python error",
    "tle": "stopped because it exceeded the time limit",
    "mle": "killed because it used more memory than the memory limit",
    "correct_mle": "printed the correct output but used more memory than the memory limit",
    "ole": "stopped because it printed more output than allowed",
    "compile_error": "the program did not build, so it never ran",
}
# Outcomes where the measured memory is what the hint is about.
_MEMORY_OUTCOMES = {"mle", "correct_mle"}
KB_PER_MB = 1024


def _outcome_line(
    test: FailingTest, memory_limit_mb: int, own_descriptions: Mapping[str, str]
) -> str:
    description = own_descriptions.get(
        test.outcome, _OUTCOME_DESCRIPTIONS.get(test.outcome, test.outcome)
    )
    line = f"{_defuse_tags(test.name)}: {description}"
    if test.outcome in _MEMORY_OUTCOMES and test.peak_memory_kb is not None:
        used_mb = test.peak_memory_kb / KB_PER_MB
        line += f" (used {used_mb:.1f} MB, limit {memory_limit_mb} MB)"
    return line


def _reference_block(reference_solution: str | None) -> str:
    if reference_solution is None:
        return ""
    return f"<reference_solution>\n{_defuse_tags(reference_solution)}\n</reference_solution>"


def failing_tests_from_results(
    results: Sequence[JudgeResult],
    max_output_chars: int,
    cases: Mapping[str, AnyCase],
) -> list[FailingTest]:
    """Pick the cases that did not pass and trim what the model may see (FR-14).

    A hidden case contributes an alias only, never its name, output or stderr (D39):
    the output could reveal the hidden input, and so could a descriptive name such as
    "negative numbers". A model that never sees the name cannot put it in a hint.

    `cases` is the assignment's test file by name (testcases.cases_by_name). A failing
    case gets its input and expected output from it only if testcases.visible_case
    allows it (FR-58): the student sees the same on the result page (FR-57).
    """
    visible_names = {r.name for r in results if not r.hidden}
    web_file = any(isinstance(case, HttpCase) for case in cases.values())
    failing: list[FailingTest] = []
    hidden_count = 0
    for result in results:
        if result.outcome == "passed":
            continue
        if result.hidden:
            hidden_count += 1
            alias = _hidden_alias(hidden_count, visible_names)
            failing.append(
                FailingTest(
                    name=alias,
                    output=None,
                    stderr=None,
                    real_name=result.name,
                    outcome=result.outcome,
                    # No measured memory either: it grows with the input, so the model
                    # could describe the hidden input from it (D39).
                )
            )
            continue
        found = visible_case(result, cases)
        # A web case has steps instead of an input and an expected output (FR-78).
        case = found if isinstance(found, Case) else None
        web = (
            WebDetails(found, result.output or "", max_output_chars)
            if isinstance(found, HttpCase)
            else None
        )
        failing.append(
            FailingTest(
                name=result.name,
                # A web case's output is the harness's answer line, shown only as
                # steps: a case hidden or removed since the run shows none of it.
                output=(None if web_file else _head(result.output, max_output_chars)),
                # The end of stderr holds the exception line, so keep the tail.
                stderr=_tail(_cleaned(result.stderr_tail), max_output_chars),
                outcome=result.outcome,
                peak_memory_kb=result.peak_memory_kb,
                input=None if case is None else _cut(case.input, max_output_chars),
                expected_output=(
                    None
                    if case is None
                    else _cut(case.expected_output, max_output_chars)
                ),
                output_cut=len(result.output or "") > max_output_chars,
                web=web,
            )
        )
    return failing


def database_sql(test_file: str) -> str | None:
    """A web assignment's database SQL, which its prompt shows (FR-78): students see
    it too (FR-76). None for a stdin file, or a file that no longer parses."""
    try:
        parsed = parse_test_file(test_file)
    except ValueError:
        return None
    return parsed.database if isinstance(parsed, HttpTestFile) else None


# How a web case reads in the prompt (FR-78). Worded for the model, in the prompt's
# language; the flask prompt says what each line means.
_FIRST_DIFFERENCE = (
    "This is the first response that differs from what the test expects."
)
_NO_RESPONSES = (
    "The app returned no responses to compare: it crashed or stopped before "
    "answering. The stderr shows why."
)
_STOPPED = "The test was stopped by a limit, so its responses are not compared."
# Why a case's responses are not shown, by outcome (_STOPPED for the limit kills).
_NOT_COMPARED = {
    "failed": (
        "The test was changed after this run, so its responses are not shown. "
        "Its outcome is from the run."
    ),
    "correct_mle": (
        "Every response was as expected, but the app used more memory than the "
        "memory limit."
    ),
}
_CUT_RESPONSES = "The responses were longer than the output limit, so they are cut."
_NO_TEXT = "The expected text body is empty."


# The shortest a value is cut to before a prompt over hints.max_web_details_chars is
# refused: below it a body or a row list says too little to compare.
_MIN_WEB_VALUE_CHARS = 60


def _fitted_web_steps(tests: Sequence[FailingTest], max_chars: int) -> list[str | None]:
    """Each test's web steps (None for a test without), all of them together within
    `max_chars`: every value is cut shorter, halving its length, until they fit. A
    prompt that does not fit even at _MIN_WEB_VALUE_CHARS is refused
    (PromptTooLargeError: the hint is skipped as prompt_too_large), never sent with a
    case missing."""
    starts = [test.web.value_chars for test in tests if test.web is not None]
    if not starts:
        return [None] * len(tests)
    limit = max(starts)
    while True:
        rendered = [
            None
            if test.web is None
            else _web_steps(
                test.web.case,
                test.web.answer_line,
                test.outcome,
                min(limit, test.web.value_chars),
            )
            for test in tests
        ]
        if sum(len(text or "") for text in rendered) <= max_chars:
            return rendered
        if limit <= _MIN_WEB_VALUE_CHARS:
            raise PromptTooLargeError(f"Web details exceed {max_chars} characters.")
        limit = max(limit // 2, _MIN_WEB_VALUE_CHARS)


def _web_steps(case: HttpCase, answer_line: str, outcome: str, limit: int) -> str:
    """A visible web case as the model reads it: each request, and for a wrong answer
    or a crash what each step expected and what the app returned, the first differing
    response marked by the judge's own comparison (judging), then the db_check.

    A test stopped by a limit shows only its requests: its hint is about efficiency,
    not about the answers (FR-44)."""
    answer = read_answer(case, answer_line) if outcome in _IO_OUTCOMES else None
    # The judge's verdict, again, on the case as it is now: a wrong answer that no
    # longer reads as wrong (the teacher changed the steps, the expectations or added
    # a db_check after the run) would be explained against tests it never ran.
    changed = outcome == "failed" and http_verdict(case, answer_line) != "wrong"
    compared = outcome in _IO_OUTCOMES and not changed
    marked = False
    lines: list[str] = []
    for number, step in enumerate(case.steps, start=1):
        lines += _request_lines(step, number, len(case.steps), limit)
        if not compared:
            continue
        lines += _expected_lines(step.expect, limit)
        if answer is None:
            continue
        response = answer.responses[number - 1]
        lines += _returned_lines(response, step.expect, answer.truncated, limit)
        if (
            not marked
            and step.expect is not None
            and not response_matches(step.expect, response)
        ):
            lines.append(_FIRST_DIFFERENCE)
            marked = True
    if not compared:
        lines.append(_NOT_COMPARED.get(outcome, _STOPPED))
        return "\n".join(lines)
    if answer is None:
        lines.append(_NO_RESPONSES)
    elif answer.truncated:
        lines.append(_CUT_RESPONSES)
    if case.db_check is not None:
        lines += _db_check_lines(case.db_check, answer, limit)
    return "\n".join(lines)


def _request_lines(step: HttpStep, number: int, count: int, limit: int) -> list[str]:
    lines = [f"Step {number} of {count}: {step.method} {_safe(step.path, limit)}"]
    for label, values in (
        ("Query parameters", step.query),
        ("Request headers", step.headers),
        ("Form fields", step.form),
    ):
        if values:
            lines.append(f"{label}: {_safe(_as_json(values), limit)}")
    if step.json_body is not None:
        lines.append(f"JSON body: {_safe(_as_json(step.json_body), limit)}")
    return lines


def _expected_lines(expect: Expect | None, limit: int) -> list[str]:
    if expect is None:
        return ["Expected: nothing, this step only prepares the next ones."]
    lines = []
    if expect.status is not None:
        lines.append(f"Expected status: {expect.status}")
    if expect.expects_json:
        lines.append(f"Expected JSON body: {_safe(_as_json(expect.json_body), limit)}")
    if expect.text is not None:
        lines.append(
            _value_block("Expected text body", _cut(expect.text, limit), _NO_TEXT)
        )
    for name, value in (expect.headers or {}).items():
        lines.append(f"Expected header {_safe(name, limit)}: {_safe(value, limit)}")
    return lines


def _returned_lines(
    response: HarnessResponse, expect: Expect | None, truncated: bool, limit: int
) -> list[str]:
    """A response as the harness returned it. In a `truncated` answer the harness may
    have cut any body and left out headers (flask_harness.result_line), so every body
    carries CUT_MARKER and a missing header is not called "not sent"."""
    lines = [f"Returned status: {response.status}"]
    # The headers the test names, and where a redirect leads: a login that redirects
    # to the wrong place explains the steps after it.
    names = list(expect.headers or {}) if expect else []
    if 300 <= response.status < 400:
        names.append("Location")
    shown_names: set[str] = set()
    for name in names:
        # Once per header, whatever the letter case the test wrote it in.
        if name.lower() in shown_names:
            continue
        shown_names.add(name.lower())
        sent = [
            value
            for sent_name, values in response.headers.items()
            if sent_name.lower() == name.lower()
            for value in values
        ]
        if sent:
            shown = stored_text(", ".join(sent))
        elif truncated:
            shown = "not in the answer, the output limit may have cut it"
        else:
            shown = "not sent"
        lines.append(f"Returned header {_safe(name, limit)}: {_safe(shown, limit)}")
    # The parsed body has a NUL raw; the model gets the symbol, as for stdout.
    body = _cut(stored_text(response.text), limit)
    if truncated and not body.endswith(CUT_MARKER):
        body = _with_cut_marker(body)
    lines.append(_value_block("Returned body", body, "The returned body is empty."))
    return lines


def _db_check_lines(
    db_check: DbCheck, answer: HarnessAnswer | None, limit: int
) -> list[str]:
    lines = [
        "Database check after the steps, query:",
        _safe(db_check.query.strip(), limit),
        f"Expected rows: {_safe(_as_json(db_check.rows), limit)}",
    ]
    if answer is None:
        return lines
    if answer.truncated:
        # The harness cuts rows last: a cut list would read as missing rows, and the
        # flask prompt says a missing row means no commit.
        lines.append(
            "The returned rows may be incomplete, because the responses filled the "
            "output limit."
        )
        return lines
    if answer.db_error is not None:
        lines.append(f"The query failed: {_safe(stored_text(answer.db_error), limit)}")
    elif answer.db_rows is not None:
        lines.append(f"Returned rows: {_safe(_as_json(answer.db_rows), limit)}")
    if not db_rows_match(db_check, answer):
        lines.append("The rows differ from what the test expects.")
        if answer.db_rows is not None:
            lines += _row_differences(db_check.rows, answer.db_rows, limit)
    return lines


def _row_differences(
    expected: list[list[DbValue]], returned: list[list[DbValue]], limit: int
) -> list[str]:
    """Which rows are missing and which are extra, counted as multisets (a row the
    test expects twice must be there twice). Replay (ticket 061): with only the two
    lists, the model read a missing row (no commit) as a wrong value in it."""
    extra = list(returned)
    missing = []
    for row in expected:
        match = next(
            (index for index, found in enumerate(extra) if same_data(found, row)),
            None,
        )
        if match is None:
            missing.append(row)
        else:
            del extra[match]
    if not missing and not extra:
        return ["The same rows, in a different order than the test expects."]
    lines = []
    if missing:
        lines.append(
            f"Expected rows that are missing: {_safe(_as_json(missing), limit)}"
        )
    if extra:
        lines.append(f"Rows the test does not expect: {_safe(_as_json(extra), limit)}")
    return lines


def _as_json(value: Any) -> str:
    # As the teacher wrote it and as an app sends it: not ASCII-escaped, so "Đorđe"
    # stays readable.
    return json.dumps(value, ensure_ascii=False)


def _safe(text: str, limit: int) -> str:
    return _defuse_tags(_cut(text, limit))


HIDDEN_ALIAS = "skriveni test {number}"


def _hidden_alias(number: int, visible_names: set[str]) -> str:
    # A teacher could name a visible case "skriveni test 1". The alias must not clash
    # with it, or the hint's target could not be mapped back to one case.
    alias = HIDDEN_ALIAS.format(number=number)
    while alias in visible_names:
        alias += "*"
    return alias


def _cleaned(stderr: str | None) -> str | None:
    return clean_error_message(stderr) if stderr else None


def _head(text: str | None, limit: int) -> str | None:
    return text[:limit] if text else None


def _tail(text: str | None, limit: int) -> str | None:
    return text[-limit:] if text else None
