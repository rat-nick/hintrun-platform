"""The tools a draft's agent gets, and the job's own final check (FR-90, ticket 098).

Generated code runs exactly as a student's: the worker hands in `DraftSandbox.run`,
which is the submission path itself (`worker.draft_sandbox`: `prepare_run`, the
sandbox's `run_submission`, `judge_all`), so the container rules, the limits and the
judge cannot differ. Nothing here starts a container on its own. A draft in a web
profile (Flask) runs its app.py against an FR-74 test file the same way, through the
Flask harness, and gets the app's answers as data (`web_runs`, ticket 116).

Every tool call is one step and counts against the draft's tool budget. The final
check runs the returned reference solution once more, with the draft's own limits, and
is the only thing that can make a draft verified; it is recorded as a step too, but
counts against no budget.
"""

import datetime
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

import yaml
from pydantic import ValidationError

from hintrun.config import SandboxConfig
from hintrun.drafts.bans import (
    BannedUse,
    ReferenceBans,
    banned_names_used,
    uses_text,
)
from hintrun.drafts.budget import DraftBudget
from hintrun.drafts.contract import CaseRun, Draft, DraftLost, RunReport
from hintrun.drafts.queue import storable_text
from hintrun.drafts.steps import DraftStep, StepLog
from hintrun.drafts.web_runs import web_case_run
from hintrun.limits import limit_problems
from hintrun.results import JudgeResult
from hintrun.sandbox import SandboxError
from hintrun.testcases import (
    MAX_TEST_FILE_BYTES,
    SQL_CHECK_TIMEOUT_S,
    SQL_RECHECK_TIMEOUT_S,
    AnyCase,
    AnyTestFile,
    HttpCase,
    HttpTestFile,
    SqlCheckTimeoutError,
    SqlCheckUnconfirmedError,
    TestKind,
    check_database_sql,
    parse_test_file,
)

CHECK_CASES = "check_cases"
RUN_CASES = "run_cases"
FINAL_CHECK = "final_check"
# What a step says when the sandbox itself failed (Docker, the runner), not the code.
SANDBOX_FAILED = "sandbox error"
# What a step says when the host could not check a web file's SQL (SqlCheckHostError).
SQL_CHECK_FAILED = "host error: the SQL could not be checked"
EMPTY_DATABASE = "database: the database SQL is empty"
# A YAML error spans lines; the contract promises one line per problem.
_SPACES = re.compile(r"\s+")
# A test file of the other kind than the language's, by the kind the language needs.
KIND_PROBLEMS: dict[TestKind, str] = {
    "stdin": (
        "this language needs a stdin test file (cases of input and expected_output), "
        "not one with kind"
    ),
    "http": (
        "this language needs a web test file: kind: http, database, and cases of steps"
    ),
}


class ProgramRun(Protocol):
    """Runs code against a test file in the sandbox, judged as a submission is: a
    program against stdin cases, an app.py against web ones (the Flask harness).
    Raises SandboxError when the sandbox itself is broken."""

    def __call__(
        self, *, code: str, cases_yaml: str, time_limit_ms: int, memory_limit_mb: int
    ) -> list[JudgeResult]: ...


@dataclass(frozen=True)
class DraftSandbox:
    """What the worker lends a draft: its sandbox path, and a way to tell a broken
    sandbox from an image built from another runner (NFR-13)."""

    run: ProgramRun
    image_differs: Callable[[], bool]


class SqlCheckHostError(SandboxError):
    """The worker host could not check a web file's SQL (no temporary folder, no file
    descriptor): not the draft's fault. A SandboxError, so it goes where a broken
    sandbox goes: past the agent to the job, and the draft runs again after its lease;
    in the final check it leaves the draft unverified."""


class SandboxImageMismatch(DraftLost):
    """The sandbox image was built from another runner.py: the worker is stopping, and
    the job hands the draft back uncharged, as it does a submission. A DraftLost, so
    the agent cannot catch it."""


def parse_cases(
    cases_yaml: str, test_kind: TestKind, *, retry_slow_sql: bool
) -> AnyTestFile | list[str]:
    """The test file, or the problems a teacher saving it would be refused for (FR-5a,
    FR-74), one line each. `test_kind` is the language's: a file of the other kind is
    one problem. A web file's database SQL and db_check queries are run as the
    assignment form's save runs them (`check_database_sql`, on this host; see
    _sql_problem for `retry_slow_sql`).

    Raises SqlCheckHostError when this host could not check the SQL at all.
    """
    # surrogatepass: generated text may hold a lone surrogate; it is measured, not
    # refused here (callers make it storable first).
    if len(cases_yaml.encode("utf-8", "surrogatepass")) > MAX_TEST_FILE_BYTES:
        return [f"the test file is larger than {MAX_TEST_FILE_BYTES} bytes"]
    try:
        parsed = parse_test_file(cases_yaml)
    except ValueError as e:
        if _declared_kind(cases_yaml) not in (None, test_kind):
            return [KIND_PROBLEMS[test_kind]]
        return _problem_lines(e)
    if parsed.kind != test_kind:
        return [KIND_PROBLEMS[test_kind]]
    if isinstance(parsed, HttpTestFile):
        if parsed.database.strip() == "":
            # The form refuses blank SQL before anything else (sql_missing).
            return [EMPTY_DATABASE]
        problem = _sql_problem(parsed, retry_slow_sql=retry_slow_sql)
        if problem is not None:
            return [problem]
    return parsed


def _sql_problem(test_file: HttpTestFile, *, retry_slow_sql: bool) -> str | None:
    """Why the form's save check would refuse the database SQL or a db_check query.

    With the form's own time limit. With `retry_slow_sql` (the agent's tools), a check
    that ran out of time on the worker host, busy with sandboxes, is no proof against
    the file (as for the worker's own recheck), so it runs once more with the worker's
    longer limit. The final check never retries: a draft it verifies passes the
    form's limit. A check the host could not run at all (no temporary folder, no file
    descriptor) is the host's fault, not the SQL's: SqlCheckHostError.
    """
    limits = [SQL_CHECK_TIMEOUT_S]
    if retry_slow_sql:
        limits.append(SQL_RECHECK_TIMEOUT_S)
    problem: str | None = None
    for timeout_s in limits:
        try:
            check_database_sql(test_file, timeout_s=timeout_s)
        except SqlCheckTimeoutError as e:
            problem = _one_line(str(e))
            continue
        except SqlCheckUnconfirmedError as e:
            raise SqlCheckHostError(_one_line(str(e))) from None
        except ValueError as e:
            return _one_line(str(e))
        return None
    return problem


def _declared_kind(cases_yaml: str) -> TestKind | None:
    """The kind a file says it is: http when it is a mapping with a top-level `kind`
    key, else stdin (a list or a scalar is no web file either); None when it is not
    YAML at all."""
    try:
        data = yaml.safe_load(cases_yaml)
    except yaml.YAMLError:
        return None
    return "http" if isinstance(data, dict) and "kind" in data else "stdin"


def _problem_lines(error: ValueError) -> list[str]:
    cause = error.__cause__
    if isinstance(cause, ValidationError):
        return [
            f"{'.'.join(str(part) for part in item['loc']) or 'file'}: {item['msg']}"
            for item in cause.errors(include_url=False)
        ]
    if isinstance(cause, yaml.YAMLError):
        return [f"not valid YAML: {_one_line(str(cause))}"]
    return [_one_line(str(cause or error))]


def _one_line(text: str) -> str:
    return _SPACES.sub(" ", text).strip()


class CaseRunner:
    """Runs a solution against a test file and records the run as one step.

    `test_kind` is the draft's profile's: the kind of test file it runs against.
    """

    def __init__(
        self,
        sandbox: DraftSandbox,
        steps: StepLog,
        output_max_chars: int,
        test_kind: TestKind,
    ) -> None:
        self._sandbox = sandbox
        self._steps = steps
        self._output_max_chars = output_max_chars
        self.test_kind = test_kind

    def parse(
        self,
        name: str,
        cases_yaml: str,
        started_at: datetime.datetime,
        started: float,
        *,
        retry_slow_sql: bool,
    ) -> AnyTestFile | list[str]:
        """parse_cases for this draft's kind of test file. A host that could not check
        the SQL is recorded as the step `name`, then raised."""
        try:
            return parse_cases(
                cases_yaml, self.test_kind, retry_slow_sql=retry_slow_sql
            )
        except SqlCheckHostError:
            self.record(name, started_at, started, SQL_CHECK_FAILED)
            raise

    def run(
        self,
        name: str,
        solution: str,
        cases_yaml: str,
        *,
        time_limit_ms: int,
        memory_limit_mb: int,
        retry_slow_sql: bool,
    ) -> RunReport:
        """A report of the run. A test file that does not parse is reported, not run.

        Raises SandboxError when the sandbox failed (or the host could not check a web
        file's SQL), and SandboxImageMismatch when its image is another runner's;
        either way the step is recorded first.
        """
        started_at, started = _now(), time.monotonic()
        # What runs is what the draft would store: no NUL and no lone surrogate (which
        # the sandbox request could not even encode).
        solution, cases_yaml = storable_text(solution), storable_text(cases_yaml)
        parsed = self.parse(
            name, cases_yaml, started_at, started, retry_slow_sql=retry_slow_sql
        )
        if isinstance(parsed, list):
            self.record(name, started_at, started, f"test file invalid: {parsed[0]}")
            return RunReport(cases=[], all_passed=False, problems=parsed)
        try:
            judged = self._sandbox.run(
                code=solution,
                cases_yaml=cases_yaml,
                time_limit_ms=time_limit_ms,
                memory_limit_mb=memory_limit_mb,
            )
        except SandboxError:
            self.record(name, started_at, started, SANDBOX_FAILED)
            if self._sandbox.image_differs():
                raise SandboxImageMismatch() from None
            raise
        file_cases: Sequence[AnyCase] = parsed.cases
        cases = [
            self._case_run(case, result)
            for case, result in zip(file_cases, judged, strict=True)
        ]
        self.record(name, started_at, started, _run_summary(cases))
        all_passed = bool(cases) and all(case.outcome == "passed" for case in cases)
        return RunReport(cases=cases, all_passed=all_passed, problems=[])

    def record(
        self, name: str, started_at: datetime.datetime, started: float, summary: str
    ) -> None:
        self._steps.record(
            DraftStep(
                kind="tool",
                name=name,
                started_at=started_at,
                duration_ms=int((time.monotonic() - started) * 1000),
                summary=summary,
            )
        )

    def _case_run(self, case: AnyCase, result: JudgeResult) -> CaseRun:
        cut = self._output_max_chars
        if isinstance(case, HttpCase):
            return web_case_run(case, result, cut)
        return CaseRun(
            name=result.name,
            hidden=result.hidden,
            outcome=result.outcome,
            expected=case.expected_output[:cut],
            actual=(result.output or "")[:cut],
            stderr=(result.stderr_tail or "")[:cut],
        )


def _run_summary(cases: Sequence[CaseRun]) -> str:
    """ "2 of 3 passed; large: tle". Names and outcomes only, never outputs; the step log
    cuts it to its summary length."""
    passed = sum(1 for case in cases if case.outcome == "passed")
    summary = f"{passed} of {len(cases)} passed"
    failing = [
        f"{case.name}: {case.outcome}" for case in cases if case.outcome != "passed"
    ]
    if failing:
        summary += "; " + ", ".join(failing)
    return summary


class SandboxTools:
    """The agent's DraftTools: the budget first, then the work, then one step."""

    def __init__(
        self,
        runner: CaseRunner,
        budget: DraftBudget,
        sandbox: SandboxConfig,
        bans: ReferenceBans,
        *,
        time_limit_ms: int,
        memory_limit_mb: int,
    ) -> None:
        self._runner = runner
        self._budget = budget
        self._sandbox = sandbox
        self._bans = bans
        # The last reference refused for banned names without a tool call (run_cases).
        self._refused_free: str | None = None
        # For a run_cases call without limits: the language's defaults for a new
        # assignment.
        self._time_limit_ms = time_limit_ms
        self._memory_limit_mb = memory_limit_mb

    def check_cases(self, cases_yaml: str) -> list[str]:
        self._budget.take_tool_call()
        started_at, started = _now(), time.monotonic()
        parsed = self._runner.parse(
            CHECK_CASES,
            storable_text(cases_yaml),
            started_at,
            started,
            retry_slow_sql=True,
        )
        if isinstance(parsed, list):
            summary = f"{len(parsed)} problems: {parsed[0]}"
            problems = parsed
        else:
            summary = f"valid, {len(parsed.cases)} cases"
            problems = []
        self._runner.record(CHECK_CASES, started_at, started, summary)
        return problems

    def run_cases(
        self,
        solution: str,
        cases_yaml: str,
        time_limit_ms: int | None = None,
        memory_limit_mb: int | None = None,
    ) -> RunReport:
        uses = self._bans.uses(solution)
        if uses and solution != self._refused_free:
            # A reference refused for banned names runs nothing, so it costs no tool
            # call: the budget is for runs. Once per reference, so an agent asking
            # again with the same code still counts down; after a budget refusal the
            # run still ends here (DraftBudgetSpent).
            self._refused_free = solution
            self._budget.end_if_refused_before()
        else:
            self._budget.take_tool_call()
        time_ms = self._time_limit_ms if time_limit_ms is None else time_limit_ms
        memory_mb = (
            self._memory_limit_mb if memory_limit_mb is None else memory_limit_mb
        )
        refused = limit_problems(self._sandbox, time_ms, memory_mb)
        if refused or uses:
            # The final check would refuse them too: say so instead of running.
            started_at, started = _now(), time.monotonic()
            self._runner.record(
                RUN_CASES, started_at, started, not_run_summary(refused, uses)
            )
            problems = [self._limit_text(code) for code in refused]
            if uses:
                problems.append(banned_problem(uses))
            return RunReport(cases=[], all_passed=False, problems=problems)
        return self._runner.run(
            RUN_CASES,
            solution,
            cases_yaml,
            time_limit_ms=time_ms,
            memory_limit_mb=memory_mb,
            retry_slow_sql=True,
        )

    def _limit_text(self, code: str) -> str:
        """A limits problem code (limits.limit_problems) as a line for the model."""
        sandbox = self._sandbox
        texts = {
            "time_too_high": f"time_limit_ms is above {sandbox.timeout_s * 1000}",
            "time_too_low": f"time_limit_ms is below {sandbox.min_time_limit_ms}",
            "memory_too_high": f"memory_limit_mb is above {sandbox.memory_mb}",
            "memory_too_low": f"memory_limit_mb is below {sandbox.min_memory_limit_mb}",
        }
        return texts.get(code, code)


def banned_problem(uses: Sequence[BannedUse]) -> str:
    """The problem line for the model when a reference uses banned names (FR-98)."""
    return (
        f"reference_solution uses names the teacher banned: {uses_text(uses)}. "
        "Do that work in the solution's own code instead: a loop, or a function "
        "with another name."
    )


@dataclass(frozen=True)
class FinalCheck:
    """What the job's final check decided."""

    verified: bool
    # The banned names the reference uses: why it was not run. Empty otherwise.
    banned: list[BannedUse]


def not_run_summary(refused: Sequence[str], uses: Sequence[BannedUse]) -> str:
    """A refused run's step summary: the limits codes, then the banned names and their
    lines (never the code)."""
    parts = [", ".join(refused)] if refused else []
    if uses:
        parts.append(f"banned names used: {uses_text(uses)}")
    return "not run: " + "; ".join(parts)


def final_check(
    draft: Draft,
    runner: CaseRunner,
    sandbox: SandboxConfig,
    max_code_chars: int,
    banned: tuple[str, ...],
) -> FinalCheck:
    """Whether the draft is verified, and the banned names its reference uses (the
    job stores them with the outcome, for the draft page). Verified: its cases, its limits and its reference solution
    are ones the assignment form accepts (for a web file, its database SQL and db_check
    queries run, `parse_cases`), the reference uses none of the `banned` names (the
    ones its language checks, `bans.checked_names`, FR-98), and it passes every case
    with the draft's own limits. Recorded as one step, outside the budget.

    A failed sandbox leaves the draft unverified (its step says so) rather than
    failing it: the draft was paid for and the teacher can still use it. An image
    mismatch raises SandboxImageMismatch.
    """
    started_at, started = _now(), time.monotonic()
    refused = limit_problems(sandbox, draft.time_limit_ms, draft.memory_limit_mb)
    if len(draft.reference_solution) > max_code_chars:
        refused.append("reference_too_long")
    uses = banned_names_used(draft.reference_solution, banned)
    if refused or uses:
        runner.record(FINAL_CHECK, started_at, started, not_run_summary(refused, uses))
        return FinalCheck(verified=False, banned=uses)
    try:
        report = runner.run(
            FINAL_CHECK,
            draft.reference_solution,
            draft.cases_yaml,
            time_limit_ms=draft.time_limit_ms,
            memory_limit_mb=draft.memory_limit_mb,
            # Verified means the form will accept it: its own time limit only.
            retry_slow_sql=False,
        )
    except SandboxError:
        return FinalCheck(verified=False, banned=[])
    return FinalCheck(verified=report.all_passed, banned=[])


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)
