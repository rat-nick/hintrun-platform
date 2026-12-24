"""The contract between the draft job and the draft agent (FR-90, D67).

Read this first if you are writing the agent (ticket 100).

What an agent is here: a function that is handed a goal (the teacher's topic), a few
tools that act on the world (check a test file, run code in the sandbox) and a language
model. It decides which of them to call, in which order and how often, reads what they
return, and stops when it has a result or must give up. The decision of what to do next
is the agent's; everything that must stay safe and cheap is outside it:

- The job (`hintrun.drafts.job`) builds the request, the tools and the LLM, calls the
  agent once, and stores what it returns. The agent never touches the database.
- The tools and the LLM record every call as a step (`draft_steps`) and enforce the
  draft's budget by raising `DraftBudgetExceeded` (ticket 098). The agent logs nothing
  and records nothing itself.
- Whether the draft is verified is decided by the job, which runs the returned
  reference solution against the returned cases once more after the agent is done
  (ticket 098). The agent cannot claim it.

So an agent is any function with the shape of `DraftAgent` below:

    def my_agent(request: DraftRequest, tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        ...

It is registered by name in `hintrun.drafts.agents.AGENTS`, and `drafts.agent` in
config.toml picks the one the worker uses.

One thread only: call the tools and the LLM from the thread that called your agent,
one call at a time. No thread pool, no asyncio tasks, no parallel graph branches that
call them at once. The budget and the step log share the job's single database
connection, which is not safe to use from two threads, and the step numbers assume
the calls come one after the other. A graph library may still run your nodes, as long
as it runs them one by one in this thread.

Exceptions: an exception is how a tool or the LLM says "this did not work" without
returning a value. Your agent decides which ones it handles (`try` / `except`) and
which it lets pass up to the job. The rules:

- Catch `DraftBudgetExceeded` (the budget is spent) and then stop: return the best
  draft you have with a note, without calling the LLM or a tool again (either kind,
  whichever was refused). A call after that refusal ends the run at once with
  `hintrun.drafts.budget.DraftBudgetSpent`, an exception you cannot catch, and the
  draft ends `failed` with reason `budget_spent`, so the draft you had is lost.
- If you want to retry or give up gracefully, also catch other `LLMError`s (a timeout
  or a provider failure) and `pydantic.ValidationError` (an LLM answer that is not a
  valid `Draft`). Each retry is a new call and counts against the budget.
- Never catch `DraftLost`: the job stops a run that no longer owns its draft with it
  (its lease ran out, or the worker is stopping). It derives from BaseException, as
  does `DraftBudgetSpent`, so `except Exception` lets both through; never write a
  bare `except:` or `except BaseException`. If a library you use catches
  BaseException, make it re-raise both.
- Never catch what is not your agent's fault; let it pass to the job: database errors
  (`psycopg.Error`) a tool or the LLM raises while it records its step, and
  `hintrun.sandbox.SandboxError` from a tool (the sandbox itself is broken, not your
  code). The job loop logs them, and the draft runs again from the start once its
  lease runs out (which costs one of its attempts). If you write `except Exception`
  around a tool call, re-raise these two first.
- Any other exception you let escape (a bug, or an `LLMError` you chose not to
  handle) ends the draft `failed` with the exception's class name as the reason.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from hintrun.llm import LLMError, LLMProvider
from hintrun.testcases import TestKind


@dataclass(frozen=True)
class DraftRequest:
    """What the teacher asked for: everything the agent learns about the request.

    Nothing about the teacher (no name, no email) and nothing about students: the agent
    passes this text to an LLM, so it must hold only what the LLM may see (D67).
    """

    topic: str
    """The teacher's own words: what the assignment should practise."""
    language: str
    """The language of the solution, a profile name from config.toml that the job
    drafts (`drafts.job.draftable`): one the prompts have notes for
    (`drafts.prompts.LANGUAGE_NOTES`), of either kind (`test_kind`)."""
    language_label: str
    """That profile's `label` ("C++"), the name the prompts call the language by."""
    test_kind: TestKind
    """That profile's `test_kind`: "stdin" (a program, FR-5a's test file) or "http" (a
    web app.py, FR-74's test file). Choose the path by this, never by the name."""
    ui_language: str
    """"sr" or "en": the language of the draft's title and description."""
    max_rounds: int
    """How many times the agent may revise a draft whose reference fails its cases
    (`drafts.max_rounds`): a limit of the run, not the teacher's words."""
    default_time_limit_ms: int
    """The time limit a new assignment in this profile starts with
    (`limits.default_limits` from config.toml), which the web prompt offers the model
    (ticket 117)."""
    default_memory_limit_mb: int
    """The memory limit a new assignment in this profile starts with, as above."""
    story: bool = False
    """The teacher's choice (FR-98): False, state the task plainly; True, tell it as a
    story the student has to read carefully to see what is asked, without naming the
    concept or algorithm. The input and output formats are exact either way. False is
    what every draft got before the choice existed."""
    forbidden: tuple[str, ...] = ()
    """Functions and libraries the reference solution must not use and the description
    must name (FR-98), in the teacher's order, without duplicates. Each is a Python-style
    identifier or dotted name (`sorted`, `os.path`), checked when the draft was queued
    (`drafts.queue.forbidden_problem`): no punctuation or non-ASCII letters, but plain
    words still pass, so treat them as the teacher's input, as the topic is."""


@dataclass(frozen=True)
class StepAnswer:
    """What a web app answered to one request (step) of a case (FR-74), as data.

    Every text here is cut to `drafts.output_max_chars`; `body_cut` and `cut_headers`
    say when one was.
    """

    method: str
    path: str
    """The request, as the test file wrote it."""
    status: int
    """The HTTP status the app returned."""
    body: Any
    """The body: the JSON data (dict, list, str, int, float, bool or None) when
    `body_is_json`, else the text. A body longer than `drafts.output_max_chars` is
    never half a JSON value: it is then the start of the text as sent, a str, and
    `body_cut` is True. Fill a `json` expectation from JSON data, a `text` one only
    from a body that is not JSON: the data is not the bytes the app sent (spacing,
    key order), and a text expectation compares those."""
    body_is_json: bool
    """True when the body is JSON: the app said so (a JSON Content-Type) or the step
    expects JSON, and the text parses."""
    body_cut: bool
    headers: dict[str, list[str]]
    """The headers the step's `expect` names, by the name the expect gives them, each
    with every value the app sent under that name (any letter case). An empty list:
    not sent, or left out of a `truncated` answer. Empty for a step without one."""
    cut_headers: tuple[str, ...]
    """The names in `headers` with a value that was longer than the limit and is
    cut."""
    mark: str | None
    """The judge's mark for this step: "passed", "failed", or None for a step without
    `expect` (nothing compared)."""
    differs: tuple[str, ...]
    """What did not match when `mark` is "failed": "status", "json", "text", or
    "header:<name in lower case>"."""


@dataclass(frozen=True)
class WebAnswer:
    """What a web app answered in one case: each step, then the `db_check` rows."""

    steps: list[StepAnswer]
    """One per step of the case, in order."""
    db_rows: list[list[int | float | str | None]] | None
    """The rows the case's `db_check` query returned after the steps, as SQLite gave
    them; None without a `db_check`, or when the query failed (`db_error`). Whole
    rows only: when their JSON is longer than the limit, the first rows that fit, and
    `db_rows_cut` is True."""
    db_rows_cut: bool
    db_error: str | None
    """SQLite's message when the `db_check` query failed after the steps (the app
    dropped or changed a table), cut."""
    db_mark: str | None
    """The judge's mark for the `db_check`: "passed", "failed", or None without one."""
    truncated: bool
    """True when the app's answers filled the sandbox's output limit and the harness
    cut a body or left out headers or rows: what is missing was not compared as
    sent."""


@dataclass(frozen=True)
class CaseRun:
    """How one test case went when a solution ran against the cases."""

    name: str
    """The case's name from the test file."""
    hidden: bool
    """Whether students would not see this case's input and output."""
    outcome: str
    """The judge's verdict, as a submission's (`hintrun.results.Outcome`): "passed",
    "failed" (wrong answer), "error" (a crash), "tle" (over the time limit), "mle"
    (killed for memory), "correct_mle" (right output, but over the memory limit),
    "ole" (too much output), "compile_error". Anything but "passed" means the solution
    did not pass this case, "correct_mle" included."""
    expected: str
    """The expected output from the test file, cut to a fixed length. For a web case,
    what each step and the `db_check` expect, as readable lines."""
    actual: str
    """What the solution printed, cut to a fixed length. For a web case, what the app
    answered, as readable lines (the same as `web`, for a prompt); empty when it gave
    no answer (see `stderr`)."""
    stderr: str
    """The end of what the solution wrote to stderr (a traceback), cut."""
    web: WebAnswer | None = None
    """A web case's answer as data, to fill expectations from: None for a stdin case,
    and for a web case the app gave no readable answer to (a crash before it answered,
    a time or memory kill)."""


@dataclass(frozen=True)
class RunReport:
    """What `DraftTools.run_cases` found: one `CaseRun` per case, in file order."""

    cases: list[CaseRun]
    all_passed: bool
    """True when every case passed. False also when there were no cases to run."""
    problems: list[str]
    """Why nothing ran, one line each, and `cases` is empty: the test file did not
    parse (FR-5a, FR-74), is of the other kind than the language's, or its database
    SQL does not run, or the limits are outside what the assignment form accepts.
    Empty when it ran."""


class DraftTools(Protocol):
    """The actions an agent can take besides asking the LLM.

    Each call is recorded as one step and counts against the draft's tool budget; a
    call past the budget raises `DraftBudgetExceeded` instead (ticket 098).
    """

    def check_cases(self, cases_yaml: str) -> list[str]:
        """Check a test file without running anything: FR-5a's format for a stdin
        language, FR-74's (`kind: http`, `database`, cases of `steps`) for a web one.

        Returns the problems a teacher would see when saving it, one line each, or an
        empty list when the file is valid: a file of the other kind is one problem,
        and a web file's database SQL and `db_check` queries must run on SQLite as the
        assignment form's check runs them. Cheap: no sandbox.
        """
        ...

    def run_cases(
        self,
        solution: str,
        cases_yaml: str,
        time_limit_ms: int | None = None,
        memory_limit_mb: int | None = None,
    ) -> RunReport:
        """Run `solution` against every case of `cases_yaml` in the sandbox.

        The same sandbox and judge as a student's submission, with the given limits
        (a draft's own, which the job's final check uses), or the language's defaults
        for a new assignment when they are None. A test file `check_cases` refuses, or
        limits the assignment form would refuse, are reported in `RunReport.problems`,
        not raised. For a web language `solution` is the `app.py`, and each `CaseRun`
        carries the app's answers as data in `web`. A broken sandbox raises
        `hintrun.sandbox.SandboxError`: let it pass (module docstring).
        """
        ...


class Draft(BaseModel):
    """A finished assignment draft: what the teacher will open in the assignment form.

    A Pydantic model, so an LLM's JSON answer can be checked against it in one call
    (`Draft.model_validate_json(text)`): a missing field, a wrong type or an extra key
    raises `pydantic.ValidationError` instead of slipping through.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    description_md: str
    """The task as students read it, in Markdown, in the request's ui_language."""
    cases_yaml: str
    """The test cases in FR-5a's YAML format (the same text the assignment form takes),
    or for a web language the whole FR-74 test file (`kind: http`, `database`, cases)."""
    reference_solution: str
    """A correct program in the request's language that passes every case."""
    time_limit_ms: int = Field(gt=0)
    memory_limit_mb: int = Field(gt=0)


@dataclass(frozen=True)
class DraftOutcome:
    """What the agent returns. Returning (not raising) is how an agent ends normally,
    also when it gives up."""

    draft: Draft | None
    """The best draft it has, or None when it has nothing worth showing."""
    note: str
    """One or two sentences for the teacher, in the request's ui_language: what it
    could not do or what to check. May be empty when there is nothing to say. Not
    whether the reference passes its cases: the job appends that from its final check
    (`drafts.check_note`, ticket 126), so the note never contradicts the page."""
    prompt_version: str = ""
    """The version of the prompts that wrote the draft, stored with it so a run can be
    compared with others afterwards. Empty for an agent without prompts (the stub)."""


class DraftBudgetExceeded(LLMError):
    """Raised by the LLM or a tool when the draft's budget is spent (ticket 098).

    The agent should catch it and return its best draft so far with a note, calling
    neither the LLM nor a tool again: the next call ends the run with an exception it
    cannot catch, and the draft fails with reason `budget_spent`. If it lets this one
    escape, the draft ends `failed` with this class's name as the reason. It is an
    `LLMError`, so code that already handles LLM failures also stops on it; a retry
    loop around LLM calls must not retry this one.
    """


class DraftLost(BaseException):
    """Raised by the LLM or a tool when the run no longer owns its draft: its lease ran
    out and another run took it, the worker is stopping and handed it back, or the
    draft is gone. Nothing the run does can be stored any more, so it must end.

    A BaseException, like KeyboardInterrupt, so an agent's `except Exception` cannot
    swallow it. Never catch it.
    """


DraftAgent = Callable[[DraftRequest, DraftTools, LLMProvider], DraftOutcome]
"""An agent: request, tools and LLM in, an outcome out. An exception it raises ends the
draft `failed`, with the exception's class name (never its message) as the reason,
except the ones the module docstring says go back to the job (`DraftLost`,
`psycopg.Error`, `SandboxError`) and `DraftBudgetSpent` (reason `budget_spent`)."""
