"""Typed configuration: committed defaults in config.toml, overridable per environment.

Precedence, highest first: environment variable, config.toml. There are no defaults in
code on purpose: config.toml is the only place a default value lives.

Environment variables use the prefix HINTRUN_ and a double underscore between section
and key, for example HINTRUN_SANDBOX__TIMEOUT_S=5 overrides [sandbox] timeout_s.
"""

import datetime
import math
import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Literal, Self
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from hintrun.leak_check import LeakRules
from hintrun.prompt_builder import (
    PROMPT_VERSION_PATTERN,
    UnknownPromptVersionError,
    load_templates,
)
from hintrun.runner import (
    BUILD_DIR_PLACEHOLDER,
    MS_PER_S,
    Program,
    build_allowance_s,
    fork_server_allowance_s,
)
from hintrun.testcases import OUTPUT_MAX_LENGTH
from hintrun.tracebacks import CrashNotes

# What docker needs to create and start the container before the runner can begin its
# first case (about 1 s measured), plus the runner's memory baseline probe (at most
# runner.BASELINE_TIMEOUT_S, once per container). A profile with a fork server adds
# runner.fork_server_allowance_s on top (sandbox._container_deadline_s). Here, not in
# sandbox.py, because the lease check below must count it.
CONTAINER_STARTUP_MARGIN_S = 3
CONFIG_PATH_ENV_VAR = "HINTRUN_CONFIG"
DEFAULT_CONFIG_PATH = Path("config.toml")


class _Section(BaseModel):
    # forbid: a typo in config.toml (`timout_s`) must fail at startup, not be ignored.
    model_config = ConfigDict(extra="forbid", frozen=True)


class SandboxConfig(_Section):
    # The most an assignment may allow; a program can really use this much.
    memory_mb: int = Field(gt=0)
    # The least an assignment may set. The runner's measurement has a floor of about
    # 5 MB (D49) and the clock includes the interpreter's start-up, so smaller limits
    # fail correct solutions at random.
    min_memory_limit_mb: int = Field(gt=0)
    min_time_limit_ms: int = Field(gt=0)
    # Added to memory_mb for the container: the runner and the interpreter share it.
    runner_overhead_mb: int = Field(gt=0)
    cpus: float = Field(gt=0)
    pids_limit: int = Field(gt=0)
    timeout_s: int = Field(gt=0)
    output_limit_kb: int = Field(gt=0)
    tmp_size_mb: int = Field(gt=0)
    # The build directory: the only one that allows exec, mounted only for profiles
    # with a build step (NFR-14).
    build_tmp_size_mb: int = Field(gt=0)
    # The longest a job thread's ready container waits for a job before it is replaced
    # (NFR-18): no container lives without bound.
    ready_max_age_s: int = Field(gt=0)
    # A thread whose last job is older than this keeps no ready container until its
    # next job (nights, holidays): replacing it every ready_max_age_s would never end.
    ready_idle_max_s: int = Field(gt=0)
    # Empty in production. Tests and `make e2e` set it, so their containers carry one
    # more label and their cleanup removes only those, not a parallel run's (ticket 023).
    owner_label: str = Field(default="", pattern=r"^[A-Za-z0-9_.-]*$", max_length=64)


# Language names appear in URLs, form values and the database (030), so keep them plain.
# The schema's CHECKs on the language columns accept this form (and a hyphen too).
LANGUAGE_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
# An upload ending (FR-32): a dot and a few lowercase letters or digits. ".txt" is
# always accepted and is not listed.
UPLOAD_EXTENSION_PATTERN = r"^\.[a-z0-9]{1,10}$"
# The class page language whose hints use a profile's hint_prompt_en (FR-85): a value
# of classes.ui_language (the schema's CHECK allows "sr" and "en"; i18n.LANGUAGES).
ENGLISH_PAGE_LANGUAGE = "en"


class LanguageProfile(_Section):
    """How one language is built and run in the sandbox (FR-51, D55).

    Commands are argument lists, run without a shell. `{source}` becomes the path of
    the student's source file, `{build_dir}` the build directory (only with a build).
    """

    # A plain file name: the runner writes the student's code under it.
    source_file: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$", max_length=64)
    image: str = Field(min_length=1)
    # What its tests are (D62): "stdin" (input in, expected output out, D23) or "http"
    # (requests to a web app, FR-73). An assignment's kind picks which profiles it offers.
    test_kind: Literal["stdin", "http"]
    # What a new assignment of this profile's kind starts with in the form's limit
    # fields. Absent means the sandbox's own limits (TOML has no null).
    default_time_limit_ms: int | None = Field(default=None, gt=0)
    default_memory_limit_mb: int | None = Field(default=None, gt=0)
    run_command: list[str] = Field(min_length=1)
    # Prints one line once started, then waits for stdin to close (D49).
    baseline_command: list[str] = Field(min_length=1)
    # Absent for an interpreted language: TOML has no null, so absence means no build.
    build_command: list[str] | None = Field(default=None, min_length=1)
    build_time_limit_s: int | None = Field(default=None, gt=0)
    # Absent: every case starts its own process (D55). Present: a process of the
    # language that starts the run and baseline commands as copies of itself (D65).
    fork_server_command: list[str] | None = Field(default=None, min_length=1)
    # With a fork server, both required (the runner's protocol, runner._ForkServer):
    # its start with the baseline through it, and one start request. Bounded so a
    # typo cannot eat the worker's lease; the lease check counts them too.
    fork_server_start_timeout_ms: int | None = Field(default=None, ge=100, le=5000)
    fork_server_reply_timeout_ms: int | None = Field(default=None, ge=10, le=2000)
    # What people see (ticket 030): the name pages show, the file endings an upload in
    # this language may have besides .txt (FR-32), and the editor's highlighting (FR-33,
    # the editor bundle (scripts/editor-bundle/src/main.js); "" is plain text, for a language the editor does not know).
    label: str = Field(min_length=1, max_length=32)
    upload_extensions: list[str] = Field(default_factory=list)
    highlight: Literal["", "python", "nasm", "c", "cpp"] = ""
    # The hint prompt for this language (FR-51, FR-56): a prompt version, the folder
    # in src/hintrun/prompts it is read from and the name each hint row stores ("v4" is
    # prompts/v4, "nasm-v1" is prompts/nasm/v1). "" means no hints in this language,
    # and students see no hint button: a prompt must never see another language's code.
    hint_prompt: str = Field(pattern=rf"^(?:{PROMPT_VERSION_PATTERN})?$")
    # The prompt for hints in an English class (FR-85, D64): a version as above, or ""
    # for none, and then English classes get hint_prompt's (Serbian) hints too. Needs
    # hint_prompt, whose leak rules it shares.
    hint_prompt_en: str = Field(pattern=rf"^(?:{PROMPT_VERSION_PATTERN})?$")
    # Which code the leak check looks for in a hint line (FR-20, FR-56). Required when
    # hint_prompt is set, meaningless without it.
    leak_rules: LeakRules | None = None
    # Who prints this language's crash messages, for the note under them on the
    # results page: "python" (a traceback), or "" (no one to name: a native program).
    error_style: Literal["", "python"]
    # Which usual causes the line under a crash by signal names (tracebacks.CrashNotes):
    # "assembly" (NASM), "c" (C and C++), or "" for none (ticket 070).
    crash_notes: CrashNotes
    # How a draft's code is read for the teacher's banned names (FR-98, ticket 125):
    # "python" (with Python's own parser, `drafts.bans`), or "" for no check (the
    # names are then only asked of the model).
    banned_names_check: Literal["", "python"]
    # Who prints a failed build's messages, as the results page names them under it
    # ("asembler i linker"). Required with a build, meaningless without one.
    build_tools: str | None = Field(default=None, min_length=1, max_length=64)
    # The smallest memory limit this language's readings can judge (D49): below it a
    # program's own memory is hidden under the copy of the runner it starts as, so
    # memory gives no verdict and the pages say so.
    min_memory_limit_mb: int = Field(gt=0)

    @field_validator("hint_prompt", "hint_prompt_en")
    @classmethod
    def _prompt_exists(cls, version: str) -> str:
        # A missing folder must stop startup, not fail every hint request later.
        if version:
            try:
                load_templates(version)
            except UnknownPromptVersionError:
                raise ValueError(
                    f"no prompt {version!r} in src/hintrun/prompts"
                ) from None
        return version

    @field_validator("upload_extensions")
    @classmethod
    def _plain_extensions(cls, extensions: list[str]) -> list[str]:
        for extension in extensions:
            if not re.fullmatch(UPLOAD_EXTENSION_PATTERN, extension):
                raise ValueError(
                    f"upload extension {extension!r} must be a dot and up to 10 "
                    'lowercase letters or digits, like ".py"'
                )
        if len(set(extensions)) != len(extensions) or ".txt" in extensions:
            raise ValueError("upload_extensions must not repeat or list .txt")
        return extensions

    @field_validator("run_command", "baseline_command", "build_command")
    @classmethod
    def _no_empty_arguments(cls, command: list[str] | None) -> list[str] | None:
        if command is not None and not all(command):
            raise ValueError("a command must not contain an empty argument")
        return command

    @model_validator(mode="after")
    def _build_parts_go_together(self) -> Self:
        has_command = self.build_command is not None
        has_limit = self.build_time_limit_s is not None
        if has_command != has_limit:
            raise ValueError(
                "build_command and build_time_limit_s must be set together"
            )
        uses_build_dir = any(
            BUILD_DIR_PLACEHOLDER in part
            for part in self.run_command + self.baseline_command
        )
        if uses_build_dir and not has_command:
            raise ValueError(f"{BUILD_DIR_PLACEHOLDER} needs a build_command")
        if has_command != (self.build_tools is not None):
            raise ValueError("build_command and build_tools must be set together")
        return self

    @model_validator(mode="after")
    def _fork_server_parts_go_together(self) -> Self:
        parts = (
            self.fork_server_command,
            self.fork_server_start_timeout_ms,
            self.fork_server_reply_timeout_ms,
        )
        if len({part is None for part in parts}) != 1:
            raise ValueError(
                "fork_server_command, fork_server_start_timeout_ms and "
                "fork_server_reply_timeout_ms must be set together"
            )
        return self

    @model_validator(mode="after")
    def _hints_need_leak_rules(self) -> Self:
        if self.hint_prompt and self.leak_rules is None:
            raise ValueError("leak_rules is required when hint_prompt is set")
        if self.hint_prompt_en and not self.hint_prompt:
            # A language without hints has no hint button, in any class.
            raise ValueError("hint_prompt_en needs hint_prompt")
        return self

    def hint_prompt_for(self, ui_language: str) -> str:
        """The prompt version for a hint in a class of this page language (FR-85, D64):
        the English prompt in an English class when the profile has one, else
        hint_prompt. "" when the language has no hints."""
        if ui_language == ENGLISH_PAGE_LANGUAGE and self.hint_prompt_en:
            return self.hint_prompt_en
        return self.hint_prompt

    @property
    def hint_leak_rules(self) -> LeakRules:
        """The leak rules of a language with hints, which the validator requires."""
        if self.leak_rules is None:
            raise ValueError(f"{self.label} has no leak_rules: it has no hints")
        return self.leak_rules

    def program(self) -> Program:
        """The part of the profile the runner gets with each request, in its units."""
        build_time_limit_ms = None
        if self.build_time_limit_s is not None:
            build_time_limit_ms = self.build_time_limit_s * MS_PER_S
        return Program(
            source_file=self.source_file,
            run_command=list(self.run_command),
            baseline_command=list(self.baseline_command),
            build_command=(
                list(self.build_command) if self.build_command is not None else None
            ),
            build_time_limit_ms=build_time_limit_ms,
            fork_server_command=(
                list(self.fork_server_command)
                if self.fork_server_command is not None
                else None
            ),
            fork_server_start_timeout_ms=self.fork_server_start_timeout_ms,
            fork_server_reply_timeout_ms=self.fork_server_reply_timeout_ms,
        )


class WorkerConfig(_Section):
    poll_interval_s: float = Field(gt=0)
    max_retries: int = Field(ge=0)
    job_timeout_s: int = Field(gt=0)
    # Slack for starting and removing the container, which the sandbox timeout does not cover.
    lease_margin_s: int = Field(ge=0)
    # Job threads in the one worker process (D45). Each runs its own sandbox container.
    concurrency: int = Field(ge=1)
    # Threads that only generate hints, so an LLM call never delays test results (D45).
    hint_threads: int = Field(ge=1)
    # Expired roster previews are deleted at most this often (FR-112, ticket 156).
    preview_sweep_interval_s: float = Field(gt=0)


class SubmissionsConfig(_Section):
    cooldown_s: int = Field(ge=0)
    max_code_chars: int = Field(gt=0)
    result_output_max_chars: int = Field(gt=0)


class ReferenceChecksConfig(_Section):
    # A web case's answer line, as a reference check stores it (FR-82): JSON the page
    # parses, so it cannot be cut to result_output_max_chars.
    http_answer_max_chars: int = Field(gt=0)


class LLMConfig(_Section):
    # Empty provider means hints are off (providers.build_provider). See D37.
    provider: str
    model: str
    timeout_s: int = Field(gt=0)
    # Sent with every request: a lower value makes the same case give the same hint more
    # often, which replays need (ticket 038). 0 to 2 is the range the API accepts. None
    # (only the replay's `--temperature default`) sends none: the vendor's own default.
    temperature: float | None = Field(ge=0, le=2)
    # The prompt is per language: [languages.<name>] hint_prompt (FR-56).
    cost_currency: str = Field(min_length=1)
    # Decimal, not float: these are summed and compared against the cap, and money must
    # not pick up binary rounding error. Pydantic parses a TOML float like 0.15 exactly.
    monthly_cost_cap: Decimal = Field(ge=0)
    # The month the cap is counted in starts at midnight in this IANA timezone.
    budget_timezone: str = Field(min_length=1)
    # Input and output tokens are priced differently, and prices are per million tokens
    # because that is how vendors publish them. They belong to `model` above: change both together.
    input_price_per_1m_tokens: Decimal = Field(ge=0)
    output_price_per_1m_tokens: Decimal = Field(ge=0)


class HintsConfig(_Section):
    max_attempts: int = Field(ge=1)
    leak_max_code_line_length: int = Field(gt=0)
    leak_similarity_threshold: float = Field(ge=0, le=1)
    max_hint_length: int = Field(gt=0)
    # Oversized code is refused, not cut: half a program gives a wrong hint (prompt_builder).
    max_prompt_code_chars: int = Field(gt=0)
    # Caps the prompt size: the model sees at most this many failing tests, in order.
    max_failing_tests: int = Field(gt=0)
    # Each failing test's output and stderr is cut to this many characters (FR-14).
    max_output_chars: int = Field(gt=0)
    # FR-78: the web cases' steps, expectations and responses in one prompt, together.
    # Over it, each value is cut shorter; the hint is skipped only if that is not enough.
    max_web_details_chars: int = Field(gt=0)
    # FR-50: share of submissions whose prompt includes the reference solution (7.3).
    reference_solution_share: float = Field(ge=0, le=1)
    # D47: how long after the student asked the results page waits for a hint before
    # it gives up. Also how long the worker keeps trying to answer the request.
    pending_timeout_s: int = Field(gt=0)
    # D47: hints a student may ask for per day, counted from midnight in
    # llm.budget_timezone (the school's).
    daily_limit_per_student: int = Field(ge=0)
    # FR-64: longest better hint a teacher may write (never shown to students).
    teacher_hint_max_chars: int = Field(gt=0)


class DraftsConfig(_Section):
    # FR-90 (D67): the draft agent, by name (drafts.agents.AGENTS); the worker refuses
    # to start with a name it does not know.
    agent: str = Field(min_length=1)
    # At most this many drafts run at once in the worker; checked below to leave a job
    # thread for submissions besides them and a reference check.
    max_running: int = Field(ge=1)
    max_attempts: int = Field(ge=1)
    lease_s: int = Field(gt=0)
    # One draft LLM call writes a whole assignment, so it gets longer than a hint's
    # llm.timeout_s, which a student waits on at the screen.
    timeout_s: int = Field(ge=1)
    topic_max_chars: int = Field(gt=0)
    # Most names a teacher may ban from a draft's solution (FR-98).
    forbidden_max_names: int = Field(gt=0)
    # The model drafts are written with; empty means llm.model with llm's prices
    # (draft_llm_config). A model of its own needs its own prices (D37).
    model: str
    input_price_per_1m_tokens: Decimal = Field(ge=0)
    output_price_per_1m_tokens: Decimal = Field(ge=0)
    # One draft's budget (ticket 098): the LLM and the tools refuse a call past it.
    max_llm_calls: int = Field(ge=1)
    max_tool_calls: int = Field(ge=1)
    # In llm.cost_currency, summed over all the draft's attempts.
    max_cost: Decimal = Field(gt=0)
    # Revisions of a draft whose reference fails its cases, before the agent gives up.
    max_rounds: int = Field(ge=0)
    # Draft spending per month, apart from hints' llm.monthly_cost_cap. 0 = drafts off.
    monthly_cost_cap: Decimal = Field(ge=0)
    # A tool's report cuts each case's expected output, output and stderr to this.
    output_max_chars: int = Field(gt=0)
    # An LLM step stores the model's answer cut to this (draft_steps.answer).
    step_answer_max_chars: int = Field(gt=0)

    @model_validator(mode="after")
    def _a_model_of_its_own_is_priced(self) -> Self:
        # A model without prices would cost 0: no draft and no month would ever reach
        # its cap.
        unpriced = (
            self.input_price_per_1m_tokens <= 0 or self.output_price_per_1m_tokens <= 0
        )
        if self.model and unpriced:
            raise ValueError(
                f"drafts.model ({self.model!r}) needs drafts.input_price_per_1m_tokens "
                "and drafts.output_price_per_1m_tokens above 0."
            )
        return self

    @model_validator(mode="after")
    def _reports_show_whole_expected_outputs(self) -> Self:
        # The agent stores a reported output as an expected output; one cut shorter
        # than a test file allows would be stored cut.
        if self.output_max_chars < OUTPUT_MAX_LENGTH:
            raise ValueError(
                f"drafts.output_max_chars ({self.output_max_chars}) must be at least "
                f"{OUTPUT_MAX_LENGTH}, the longest expected output a test file allows."
            )
        return self


class AssignmentAiConfig(_Section):
    # FR-115 (ticket 174): the AI actions of the assignment form, a worker job kind.
    # Model, prices and LLM timeout are the drafts' (draft_llm_config), and so is the
    # monthly budget (drafts.monthly_cost_cap), which AI runs count toward.
    # What one assignment may spend on AI over its lifetime, every run and attempt, in
    # llm.cost_currency.
    max_cost: Decimal = Field(gt=0)
    # LLM calls one claim of a run may make, failed ones included: a failed call costs
    # nothing, so without it an action retrying through a provider outage never stops.
    max_llm_calls: int = Field(ge=1)
    max_attempts: int = Field(ge=1)
    # How long a run owns its row after its claim or its last LLM call, sandbox run or
    # progress write (each renews it); checked against the longest step at startup.
    lease_s: int = Field(gt=0)
    # FR-116 (ticket 175): the counts "Generiši testove" offers, of proposed tests and
    # of visible ones among them. A visible count above a test count is never usable.
    test_counts: list[int] = Field(min_length=1)
    visible_counts: list[int] = Field(min_length=1)
    # FR-117 (ticket 178): "Proveri jasnoću teksta" keeps at most this many places, and
    # drops a suggested addition longer than this many characters.
    clarity_max_entries: int = Field(ge=1)
    clarity_addition_max_chars: int = Field(ge=1)
    # FR-117 (ticket 179): "Proveri moje rešenje" runs both solutions on this many
    # inputs, and asks for the second solution at this temperature.
    own_check_inputs: int = Field(ge=1)
    own_check_temperature: float = Field(ge=0, le=2)
    # The second solution's time limit: this many times the assignment's, capped at
    # sandbox.timeout_s.
    own_check_time_factor: int = Field(ge=1)
    # FR-117 (ticket 180): what the two buttons tell the teacher one run costs ("oko
    # 0,001 USD"). Only a hint to read: nothing is charged by it.
    clarity_estimate_cost: Decimal = Field(gt=0)
    own_check_estimate_cost: Decimal = Field(gt=0)
    # Tickets 188 to 190: the same hint for "Pretvori u priču" and "Generiši rešenje".
    restory_estimate_cost: Decimal = Field(gt=0)
    solve_estimate_cost: Decimal = Field(gt=0)
    # FR-119 (ticket 188): the story opening's limits (checked by the action, asked
    # again once), the theme's length, and the temperature that makes "Druga priča"
    # another story.
    restory_max_sentences: int = Field(ge=1)
    restory_opening_max_chars: int = Field(ge=1)
    restory_theme_max_chars: int = Field(ge=1)
    restory_temperature: float = Field(ge=0, le=2)
    # FR-120 (ticket 189): the temperature "Generiši rešenje" asks for a solution at.
    solve_temperature: float = Field(ge=0, le=2)

    @model_validator(mode="after")
    def _counts_are_usable(self) -> Self:
        if any(count < 1 for count in self.test_counts):
            raise ValueError("assignment_ai.test_counts must all be at least 1")
        if any(count < 0 for count in self.visible_counts):
            raise ValueError("assignment_ai.visible_counts must all be at least 0")
        if max(self.visible_counts) > min(self.test_counts):
            raise ValueError(
                "assignment_ai.visible_counts must not exceed the smallest test count"
            )
        return self


class RosterConfig(_Section):
    # The roster is a CSV file with a header row and one row per student. The header
    # must contain at least the columns username, firstname, lastname, password (case
    # insensitive). Extra columns are ignored. The file must be UTF-8 encoded.
    max_file_size_kb: int = Field(gt=0)
    max_rows: int = Field(gt=0)
    preview_minutes: int = Field(gt=0)


class WebConfig(_Section):
    # Seconds between two checks of a waiting result page (student and teacher) and of
    # the reference check panel. Each check is one small query per waiting page.
    poll_interval_s: float = Field(ge=0.1, le=60)
    # FR-104: the Napredak grid refreshes this often until the teacher picks another
    # of 10, 30, 60 (0 is off).
    napredak_refresh_s: int = Field(ge=0, le=60)
    # FR-110: while the student's code changes, the page saves it as their draft at
    # most this often. Each save is one small upsert.
    draft_save_interval_s: int = Field(ge=1, le=300)
    # ...and sooner, once typing pauses this long, so a reload (F5) right after a
    # pause finds the code saved.
    draft_pause_s: float = Field(ge=0.2, le=60)
    # A link or form leaving the page waits at most this long for the draft's save.
    draft_leave_wait_s: int = Field(ge=0, le=30)
    # FR-114: the teacher's assignment form saves a field this long after the last
    # keystroke.
    form_autosave_pause_s: float = Field(ge=0.2, le=60)


class AdminConfig(_Section):
    # FR-111: thresholds of the admin's health tiles.
    check_wait_warn_s: int = Field(gt=0)
    check_wait_problem_s: int = Field(gt=0)
    hint_wait_problem_s: int = Field(gt=0)
    hint_problem_window_s: int = Field(gt=0)
    cost_warn_share: float = Field(gt=0, le=1)
    refresh_s: int = Field(ge=5, le=600)
    errors_days: int = Field(gt=0)
    error_run_gap_s: int = Field(gt=0)
    provider_status_url: str

    @model_validator(mode="after")
    def _warning_comes_before_problem(self) -> Self:
        if self.check_wait_warn_s >= self.check_wait_problem_s:
            raise ValueError("check_wait_warn_s must be below check_wait_problem_s")
        if self.hint_wait_problem_s >= self.hint_problem_window_s:
            raise ValueError("hint_wait_problem_s must be below hint_problem_window_s")
        return self


class LandingConfig(_Section):
    # FR-94: a video the landing page shows when it is set (a path under /static or an
    # https address; an https host other than ours is a third-party request, so the
    # operator chooses it knowingly). Empty: no video. Video files do not go into git.
    video_url: str

    @field_validator("video_url")
    @classmethod
    def _local_or_https(cls, value: str) -> str:
        # The page promises no third-party resource without HTTPS, and a "//host" path
        # would be one too.
        if value and not value.startswith(("https://", "/static/")):
            raise ValueError("video_url must be empty, start with /static/ or https://")
        return value


class WaitlistConfig(_Section):
    # FR-95: the data holder the privacy notice names. Both are set only in
    # production's environment; with either one empty the waitlist is closed.
    holder_name: str
    holder_email: str

    @field_validator("holder_name", "holder_email")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        return value.strip()

    @property
    def is_open(self) -> bool:
        return bool(self.holder_name and self.holder_email)


class AuthConfig(_Section):
    session_lifetime_h: int = Field(gt=0)


class LoggingConfig(_Section):
    # "text" is for reading in a terminal, "json" (one object per line) for monitoring.
    format: Literal["text", "json"]
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HINTRUN_",
        env_nested_delimiter="__",
        extra="forbid",
        frozen=True,
    )

    sandbox: SandboxConfig
    worker: WorkerConfig
    submissions: SubmissionsConfig
    reference_checks: ReferenceChecksConfig
    llm: LLMConfig
    hints: HintsConfig
    drafts: DraftsConfig
    assignment_ai: AssignmentAiConfig
    roster: RosterConfig
    auth: AuthConfig
    web: WebConfig
    admin: AdminConfig
    landing: LandingConfig
    waitlist: WaitlistConfig
    logging: LoggingConfig
    # One profile per language, by name (FR-51). [languages.python] in config.toml.
    languages: dict[str, LanguageProfile]

    @field_validator("languages")
    @classmethod
    def _languages_are_named_plainly(
        cls, languages: dict[str, LanguageProfile]
    ) -> dict[str, LanguageProfile]:
        if not languages:
            raise ValueError("at least one language profile is needed")
        for name in languages:
            if not re.fullmatch(LANGUAGE_NAME_PATTERN, name):
                raise ValueError(
                    f"language name {name!r} must be lowercase letters, digits and "
                    "underscores, starting with a letter"
                )
        return languages

    @model_validator(mode="after")
    def _drafts_leave_a_thread_for_submissions(self) -> Self:
        # A draft holds its job thread for minutes (FR-90), and a reference check
        # (worker.CHECK_SLOT) and an assignment AI run (worker.AI_RUN_SLOT, FR-115) hold
        # one each: with every thread on those, a student's submission would wait for
        # one to end.
        if self.drafts.max_running + 2 >= self.worker.concurrency:
            raise ValueError(
                f"drafts.max_running ({self.drafts.max_running}) plus the one "
                "reference check and the one assignment AI run must be less than "
                f"worker.concurrency ({self.worker.concurrency})."
            )
        return self

    @model_validator(mode="after")
    def _draft_lease_covers_the_longest_step(self) -> Self:
        # Each step renews a draft's lease (drafts.steps), so it must outlast one step,
        # or another run takes over a draft whose run is still waiting on a call. An
        # LLM call ends within drafts.timeout_s (the provider never retries, nor does
        # drafts.draft_llm: a retry is a step of its own); a sandbox run, the agent's
        # or the job's final check (also a step), within worker.job_timeout_s, which
        # already covers the build and the container's start. An assignment AI run
        # renews its lease the same way, with the same calls (FR-115).
        needed = self._longest_step_s() + self.worker.lease_margin_s
        for name, lease_s in (
            ("drafts.lease_s", self.drafts.lease_s),
            ("assignment_ai.lease_s", self.assignment_ai.lease_s),
        ):
            if lease_s < needed:
                raise ValueError(
                    f"{name} ({lease_s}) must be at least the longest step "
                    "(drafts.timeout_s or worker.job_timeout_s) + "
                    f"worker.lease_margin_s ({needed})."
                )
        return self

    def _longest_step_s(self) -> int:
        return max(self.drafts.timeout_s, self.worker.job_timeout_s)

    @model_validator(mode="after")
    def _lease_covers_sandbox_run(self) -> Self:
        # D25: the lease is fixed, so it must outlast the longest possible sandbox run.
        # Otherwise a second worker re-claims a job that is still running. The build
        # runs before the cases and is not part of sandbox.timeout_s (D55).
        longest_build_s = math.ceil(
            max(build_allowance_s(p.program()) for p in self.languages.values())
        )
        needed = self.sandbox.timeout_s + longest_build_s + self.worker.lease_margin_s
        if self.worker.job_timeout_s < needed:
            raise ValueError(
                f"worker.job_timeout_s ({self.worker.job_timeout_s}) must be at least "
                "sandbox.timeout_s + the longest build (limit and runner margin) + "
                f"worker.lease_margin_s ({needed})."
            )
        # The margin covers the container's start on top of its cases: Docker and the
        # baseline probe, and a fork server's timeouts (D65), plus a moment to remove
        # the container, hence strictly larger.
        longest_startup_s = CONTAINER_STARTUP_MARGIN_S + max(
            fork_server_allowance_s(p.program()) for p in self.languages.values()
        )
        if self.worker.lease_margin_s <= longest_startup_s:
            raise ValueError(
                f"worker.lease_margin_s ({self.worker.lease_margin_s}) must be more "
                "than the container's startup margin plus the largest fork server "
                f"start and reply timeouts ({longest_startup_s:g} s)."
            )
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Order is priority. The default also reads .env and secret files; we use neither
        # here (secrets are not part of this loader), so they are left out.
        return (
            init_settings,
            env_settings,
            TomlConfigSettingsSource(settings_cls),
        )


def draft_llm_config(settings: Settings) -> LLMConfig:
    """The LLM settings drafts run with: llm's, with drafts.model and its prices when
    one is set (FR-90), and drafts.timeout_s as the timeout. Provider and temperature
    are always llm's."""
    drafts = settings.drafts
    update: dict[str, object] = {"timeout_s": drafts.timeout_s}
    if drafts.model:
        update["model"] = drafts.model
        update["input_price_per_1m_tokens"] = drafts.input_price_per_1m_tokens
        update["output_price_per_1m_tokens"] = drafts.output_price_per_1m_tokens
    return settings.llm.model_copy(update=update)


def configured_languages(settings: Settings) -> list[str]:
    """The names of the configured language profiles, in config order."""
    return list(settings.languages)


def sandbox_images(settings: Settings) -> list[str]:
    """Every image a profile runs in, once each, in config order."""
    return list(dict.fromkeys(p.image for p in settings.languages.values()))


def school_today(settings: Settings) -> datetime.date:
    """Today in the school's timezone (llm.budget_timezone): the day an assignment's
    lesson date gets when the teacher first opens it (FR-103)."""
    zone = ZoneInfo(settings.llm.budget_timezone)
    return datetime.datetime.now(zone).date()


def load_settings(config_path: Path | None = None) -> Settings:
    path = config_path or Path(os.environ.get(CONFIG_PATH_ENV_VAR, DEFAULT_CONFIG_PATH))
    # The TOML source silently treats a missing file as empty, which would surface as a
    # confusing "field required" error. Say what is actually wrong.
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path.resolve()}")

    class _LoadedSettings(Settings):
        # toml_file is read from the class config, so the path has to be set on a subclass.
        model_config = SettingsConfigDict(toml_file=path)

    # Required fields are filled by the sources at runtime; mypy cannot see that.
    return _LoadedSettings()  # type: ignore[call-arg]
