"""The draft's tools, budgeted LLM and the job's final check (FR-90, ticket 098).

Most tests fake the worker's sandbox call (`worker.run_submission`), the one a
submission makes; the ones marked `malicious` run the real sandbox (Docker and the
image, `pytest -m malicious`).
"""

import datetime
import json
import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from db_helpers import insert_hint, insert_submission
from fresh_db import DOWN_MARKER, MIGRATIONS_DIR, read_up_sql
from pydantic import ValidationError
from sandbox_helpers import REPO_CONFIG
from test_drafts import (
    OK_MODEL,
    TOPIC,
    TOPIC_MAX_CHARS,
    OkLLM,
    draft_row,
    new_draft,
    queue_in,
    run_round,
    step_rows,
    teacher,
    with_agent,
)
from test_runner_version import event_fields
from test_worker import _ran

from hintrun import testcases, worker
from hintrun.config import Settings, load_settings
from hintrun.db_hints import get_current_monthly_spending
from hintrun.drafts import job, tools, web_runs
from hintrun.drafts.agent import NOTES
from hintrun.drafts.agents import AGENTS
from hintrun.drafts.budget import DraftBudget, draft_spending_this_month
from hintrun.drafts.check_note import (
    CHECK_NOTES,
    check_sentence,
    with_check_sentence,
)
from hintrun.drafts.contract import (
    Draft,
    DraftAgent,
    DraftBudgetExceeded,
    DraftOutcome,
    DraftRequest,
    DraftTools,
    RunReport,
)
from hintrun.drafts.pages import drafts_off_reason
from hintrun.drafts.prompts import WrongSolution, WrongSolutions
from hintrun.drafts.queue import queue_draft
from hintrun.drafts.steps import ANSWER_CUT_MARK, DraftStep
from hintrun.drafts.stub import STUB_CASES_YAML, STUB_SOLUTION, stub_draft
from hintrun.drafts.tools import (
    EMPTY_DATABASE,
    KIND_PROBLEMS,
    SQL_CHECK_FAILED,
    SqlCheckHostError,
)
from hintrun.drafts.web_prompts import (
    EXAMPLE_WEB_TEST_FILE,
    FLASK_EXAMPLE,
    WrongApp,
    WrongApps,
)
from hintrun.drafts.web_runs import TRUNCATED_LINE, web_case_run
from hintrun.fake_llm import FakeLLM
from hintrun.limits import default_limits
from hintrun.llm import LLMError, LLMProvider, LLMResult, LLMTimeoutError, Prompt
from hintrun.results import NUL_SYMBOL, JudgeResult
from hintrun.runner import RunRequest, RunResult
from hintrun.sandbox import SandboxError
from hintrun.testcases import (
    SQL_CHECK_TIMEOUT_S,
    SQL_RECHECK_TIMEOUT_S,
    DbCheck,
    HttpCase,
    HttpTestFile,
    SqlCheckTimeoutError,
    SqlCheckUnconfirmedError,
    parse_test_file,
)
from hintrun.worker import RunnerGuard, claim_and_run_one

DRAFTS_DIR = Path(__file__).parent.parent / "src" / "hintrun" / "drafts"
ANSWER_MIGRATION = MIGRATIONS_DIR / "20261213120000_add_draft_step_answer.sql"
WRONG_SOLUTION = "print(0)\n"
# --- A web draft (ticket 116): an FR-74 file and the harness's answer lines -----------

WEB_CASES = """\
kind: http
database: |
  CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
  INSERT INTO items (name) VALUES ('olovka');
cases:
  - name: list
    steps:
      - method: GET
        path: /items
        expect: {status: 200, json: [{id: 1, name: olovka}]}
  - name: add
    steps:
      - method: POST
        path: /items
        form: {name: sveska}
        expect: {status: 201, headers: {Location: /items/2}}
      - method: GET
        path: /hello
    db_check:
      query: SELECT name FROM items ORDER BY id
      rows: [[olovka], [sveska]]
"""
# Only what the sandbox sees decides the answers: the fake keys them by the code.
WEB_APP = "from flask import Flask\napp = Flask(__name__)  # right\n"
WRONG_WEB_APP = "from flask import Flask\napp = Flask(__name__)  # wrong\n"
CRASHING_WEB_APP = "raise ValueError('boom')\n"
LONG_WEB_APP = "from flask import Flask\napp = Flask(__name__)  # long\n"
JSON_TYPE = {"Content-Type": ["application/json"]}
HTML_TYPE = {"Content-Type": ["text/html; charset=utf-8"]}


def answer_line(
    *responses: tuple[int, dict[str, list[str]], str],
    rows: list[list[Any]] | None = None,
    db_error: str | None = None,
    truncated: bool = False,
) -> str:
    """The Flask harness's answer line for one case (flask_harness.result_line)."""
    return json.dumps(
        {
            "responses": [
                {"status": status, "headers": headers, "text": text}
                for status, headers, text in responses
            ],
            "db_rows": rows,
            "db_error": db_error,
            "truncated": truncated,
        }
    )


# What each program prints per case of STUB_CASES_YAML or WEB_CASES, as the fake
# sandbox answers (a RunResult: the whole run).
OUTPUTS: dict[str, dict[str, str | RunResult]] = {
    STUB_SOLUTION: {"small": "3\n", "negative": "-3\n", "large": "3000000\n"},
    WRONG_SOLUTION: {"small": "0\n", "negative": "0\n", "large": "0\n"},
    WEB_APP: {
        "list": answer_line((200, JSON_TYPE, '[{"name": "olovka", "id": 1}]')),
        "add": answer_line(
            (201, {**HTML_TYPE, "location": ["/items/2"]}, "dodato"),
            (200, HTML_TYPE, "zdravo"),
            rows=[["olovka"], ["sveska"]],
        ),
    },
    WRONG_WEB_APP: {
        "list": answer_line((200, JSON_TYPE, "[]")),
        "add": answer_line(
            (200, HTML_TYPE, "dodato"),
            (200, HTML_TYPE, "zdravo"),
            rows=[["olovka"]],
        ),
    },
    CRASHING_WEB_APP: {
        name: RunResult(
            name=name,
            output="",
            stderr_tail="ValueError: boom\n",
            exit_code=1,
            duration_ms=5,
            killed_by=None,
        )
        for name in ("list", "add")
    },
    LONG_WEB_APP: {
        "list": answer_line(
            (
                200,
                JSON_TYPE,
                json.dumps([{"id": n, "name": "x" * 10} for n in range(9)]),
            )
        ),
        "add": answer_line(
            (201, {"Location": ["/items/" + "2" * 50]}, "dodato"),
            (200, HTML_TYPE, "z" * 50),
            rows=[["olovka"], ["sveska"], ["x" * 30]],
            truncated=True,
        ),
    },
}
PROMPT = Prompt(system="s", user="u")

AgentBody = Callable[[DraftTools, LLMProvider], DraftOutcome]


# The fixtures of test_drafts.py, by the same names (imported ones would shadow the
# parameters that request them).
@pytest.fixture
def settings() -> Settings:
    loaded = load_settings(REPO_CONFIG)
    return loaded.model_copy(
        update={"worker": loaded.worker.model_copy(update={"poll_interval_s": 0.01})}
    )


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    connection = psycopg.connect(db_url)
    try:
        yield connection
    finally:
        connection.rollback()
        connection.execute("TRUNCATE teachers, students CASCADE")
        connection.commit()
        connection.close()


@pytest.fixture(autouse=True)
def not_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job, "_STOPPING", threading.Event())


@pytest.fixture
def use_agent(monkeypatch: pytest.MonkeyPatch) -> Callable[[DraftAgent], None]:
    """Register a test agent as "test"."""

    def register(agent: DraftAgent) -> None:
        monkeypatch.setitem(AGENTS, "test", agent)

    return register


class CodeSandbox:
    """Stands in for run_submission: answers each case from OUTPUTS by the code that
    ran, records the requests, and raises SandboxError for code in `broken`."""

    def __init__(self) -> None:
        self.requests: list[RunRequest] = []
        self.images: list[str] = []
        self.broken: set[str] = set()

    def __call__(
        self, settings: object, image: str, request: RunRequest, ready: object = None
    ) -> list[RunResult]:
        self.requests.append(request)
        self.images.append(image)
        if request.code in self.broken:
            raise SandboxError("docker went away")
        outputs = OUTPUTS[request.code]
        return [_as_run(case.name, outputs[case.name]) for case in request.cases]


def _as_run(name: str, output: str | RunResult) -> RunResult:
    return output if isinstance(output, RunResult) else _ran(name, output, 5)


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> CodeSandbox:
    fake = CodeSandbox()
    monkeypatch.setattr(worker, "run_submission", fake)
    return fake


def with_drafts(settings: Settings, **changes: Any) -> Settings:
    return settings.model_copy(
        update={"drafts": settings.drafts.model_copy(update=changes)}
    )


def run_agent(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    body: AgentBody,
    draft_llm: LLMProvider | None = None,
    guard: RunnerGuard | None = None,
    language: str | None = None,
    forbidden: tuple[str, ...] = (),
) -> int:
    """Queue a draft (in Python, or `language`; with `forbidden`, the teacher's banned
    names) and run `body` as its agent; the draft's id."""
    if forbidden:
        draft_id = queue_banned(conn, language or "python", forbidden)
    elif language is None:
        draft_id = new_draft(conn)
    else:
        draft_id = queue_in(conn, language)

    def agent(request: DraftRequest, tools: DraftTools, llm: LLMProvider) -> Any:
        return body(tools, llm)

    use_agent(agent)
    run_round(conn, with_agent(settings, "test"), draft_llm, guard)
    return draft_id


def queue_banned(
    conn: psycopg.Connection, language: str, forbidden: tuple[str, ...]
) -> int:
    draft_id = queue_draft(
        conn,
        teacher(conn),
        TOPIC,
        language=language,
        ui_language="sr",
        topic_max_chars=TOPIC_MAX_CHARS,
        story=False,
        forbidden=forbidden,
    )
    conn.commit()
    return draft_id


def returning(draft: Draft | None) -> DraftOutcome:
    return DraftOutcome(draft=draft, note="")


def stub_with(**changes: Any) -> Draft:
    return stub_draft("sr").model_copy(update=changes)


# --- run_cases and check_cases ------------------------------------------------------


def test_run_cases_reports_every_case_with_expected_and_actual_output(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    reports: list[RunReport] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        reports.append(tools.run_cases(WRONG_SOLUTION, STUB_CASES_YAML))
        reports.append(tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML))
        return returning(None)

    draft_id = run_agent(conn, settings, use_agent, body)

    wrong, right = reports
    assert (wrong.all_passed, wrong.problems) == (False, [])
    assert [(c.name, c.hidden, c.outcome) for c in wrong.cases] == [
        ("small", False, "failed"),
        ("negative", False, "failed"),
        ("large", True, "failed"),
    ]
    assert (wrong.cases[1].expected, wrong.cases[1].actual) == ("-3\n", "0\n")
    assert right.all_passed and all(c.outcome == "passed" for c in right.cases)
    summaries = [s["summary"] for s in step_rows(conn, draft_id)]
    assert summaries == [
        "0 of 3 passed; small: failed, negative: failed, large: failed",
        "3 of 3 passed",
    ]


def test_run_cases_makes_the_submission_sandbox_call_with_the_default_limits(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML)
        return returning(None)

    run_agent(conn, settings, use_agent, body)

    # worker.run_submission is the call run_job makes for a student's code.
    profile = settings.languages["python"]
    (request,) = sandbox.requests
    assert sandbox.images == [profile.image]
    assert (request.time_limit_ms, request.memory_limit_mb) == default_limits(
        settings.sandbox, profile
    )
    assert request.program == profile.program()
    assert request.output_limit_kb == settings.sandbox.output_limit_kb
    assert [(c.name, c.input) for c in request.cases] == [
        ("small", "1 2\n"),
        ("negative", "-5 2\n"),
        ("large", "1000000 2000000\n"),
    ]


def test_a_test_file_that_does_not_parse_comes_back_as_problems_and_nothing_runs(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    found: list[Any] = []
    duplicate = 'cases:\n  - {name: a, input: "", expected_output: ""}\n' * 1
    duplicate += '  - {name: a, input: "", expected_output: ""}\n'

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        found.append(tools.run_cases(STUB_SOLUTION, "cases: [\n  - name: x\n"))
        found.append(tools.check_cases(duplicate))
        found.append(tools.check_cases("cases:\n  - {name: a, input: 1}\n"))
        found.append(tools.check_cases(STUB_CASES_YAML))
        return returning(None)

    draft_id = run_agent(conn, settings, use_agent, body)

    report, duplicate_names, wrong_fields, valid = found
    assert report.cases == [] and report.all_passed is False
    assert len(report.problems) == 1 and report.problems[0].startswith("not valid YAML")
    assert "\n" not in report.problems[0]
    assert len(duplicate_names) == 1 and "unique" in duplicate_names[0]
    # One line per field: the input is not a string, the expected output is missing.
    assert wrong_fields == [
        "cases.0.input: Input should be a valid string",
        "cases.0.expected_output: Field required",
    ]
    assert valid == []
    assert sandbox.requests == []
    summaries = [s["summary"] for s in step_rows(conn, draft_id)]
    assert summaries[0].startswith("test file invalid: not valid YAML")
    assert summaries[2].startswith("2 problems: cases.0.input")
    assert summaries[3] == "valid, 3 cases"


def test_outputs_in_the_report_are_cut_to_output_max_chars(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    reports: list[RunReport] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        reports.append(tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML))
        return returning(None)

    run_agent(conn, with_drafts(settings, output_max_chars=4), use_agent, body)

    large = reports[0].cases[2]
    assert (large.expected, large.actual) == ("3000", "3000")


# --- web drafts (ticket 116) --------------------------------------------------------


def run_web(
    conn: psycopg.Connection, settings: Settings, use_agent: Any, *apps: str
) -> tuple[list[RunReport], int]:
    """A Flask draft's agent runs each app against WEB_CASES: the reports, the id."""
    reports: list[RunReport] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        reports.extend(tools.run_cases(app, WEB_CASES) for app in apps)
        return returning(None)

    draft_id = run_agent(conn, settings, use_agent, body, language="flask")
    return reports, draft_id


def test_a_web_draft_runs_its_app_through_the_submission_path(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    (report,), draft_id = run_web(conn, settings, use_agent, WEB_APP)

    assert (report.all_passed, report.problems) == (True, [])
    assert [(c.name, c.outcome) for c in report.cases] == [
        ("list", "passed"),
        ("add", "passed"),
    ]
    # The Flask profile's image, harness and defaults, as run_job uses for a student.
    profile = settings.languages["flask"]
    (request,) = sandbox.requests
    assert sandbox.images == [profile.image]
    assert request.program == profile.program()
    assert (request.time_limit_ms, request.memory_limit_mb) == default_limits(
        settings.sandbox, profile
    )
    # D23: the harness gets the requests and the database, never an expectation.
    sent = json.loads(request.cases[1].input)
    assert sent["db_check_query"] == "SELECT name FROM items ORDER BY id"
    assert "/items/2" not in request.cases[1].input
    assert "expect" not in request.cases[1].input
    assert [s["summary"] for s in step_rows(conn, draft_id)] == ["2 of 2 passed"]


def test_a_web_report_gives_each_steps_answer_and_the_rows_as_data(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    (report,), _ = run_web(conn, settings, use_agent, WEB_APP)

    listing, adding = report.cases
    assert listing.web is not None and adding.web is not None
    (get,) = listing.web.steps
    # JSON as data, so the agent can write it into an expect as it is.
    assert (get.method, get.path, get.status) == ("GET", "/items", 200)
    assert (get.body, get.body_is_json, get.body_cut) == (
        [{"name": "olovka", "id": 1}],
        True,
        False,
    )
    assert (get.headers, get.mark, get.differs) == ({}, "passed", ())
    post, hello = adding.web.steps
    # The header the expect names, by its name, found in any letter case.
    assert (post.status, post.body, post.body_is_json) == (201, "dodato", False)
    assert (post.headers, post.cut_headers, post.mark) == (
        {"Location": ["/items/2"]},
        (),
        "passed",
    )
    # A step without expect: what it answered, nothing compared.
    assert (hello.body, hello.headers, hello.mark) == ("zdravo", {}, None)
    assert (adding.web.db_rows, adding.web.db_rows_cut) == (
        [["olovka"], ["sveska"]],
        False,
    )
    assert (adding.web.db_error, adding.web.db_mark) == (None, "passed")
    assert adding.web.truncated is False
    # The same as readable lines, for a prompt.
    assert adding.expected == (
        "step 1 POST /items: status 201, header Location: /items/2\n"
        "step 2 GET /hello: expects nothing\n"
        'db_check rows: [["olovka"], ["sveska"]]'
    )
    assert adding.actual == (
        'step 1 POST /items [passed]: status 201, text "dodato", '
        "header Location: /items/2\n"
        'step 2 GET /hello: status 200, text "zdravo"\n'
        'db_check [passed]: rows [["olovka"], ["sveska"]]'
    )
    assert listing.actual == (
        'step 1 GET /items [passed]: status 200, json [{"name": "olovka", "id": 1}]'
    )


def test_a_wrong_app_gets_the_judges_marks_and_what_differs(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    (report,), draft_id = run_web(conn, settings, use_agent, WRONG_WEB_APP)

    listing, adding = report.cases
    assert [c.outcome for c in report.cases] == ["failed", "failed"]
    assert listing.web is not None and adding.web is not None
    assert (listing.web.steps[0].mark, listing.web.steps[0].differs) == (
        "failed",
        ("json",),
    )
    post = adding.web.steps[0]
    assert (post.mark, post.differs) == ("failed", ("status", "header:location"))
    assert post.headers == {"Location": []}
    assert (adding.web.db_rows, adding.web.db_mark) == ([["olovka"]], "failed")
    assert adding.actual.splitlines() == [
        (
            "step 1 POST /items [failed: status, header:location]: status 200, "
            'text "dodato", header Location: not sent'
        ),
        'step 2 GET /hello: status 200, text "zdravo"',
        'db_check [failed]: rows [["olovka"]]',
    ]
    assert [s["summary"] for s in step_rows(conn, draft_id)] == [
        "0 of 2 passed; list: failed, add: failed"
    ]


def web_case(name: str) -> HttpCase:
    parsed = parse_test_file(WEB_CASES)
    assert isinstance(parsed, HttpTestFile)
    return next(case for case in parsed.cases if case.name == name)


def judged(name: str, output: str) -> JudgeResult:
    return JudgeResult(name=name, outcome="failed", output=output, duration_ms=5)


def test_a_long_body_never_pushes_out_the_db_check_or_the_cut_note() -> None:
    output = answer_line(
        (201, HTML_TYPE, "<p>" * 400),
        (200, HTML_TYPE, "zdravo"),
        rows=[["olovka"]],
        truncated=True,
    )

    run = web_case_run(web_case("add"), judged("add", output), 200)

    lines = run.actual.splitlines()
    assert len(run.actual) <= 200
    assert lines[0].startswith("step 1 POST /items [failed: header:location]")
    assert lines[-2:] == ['db_check [failed]: rows [["olovka"]]', TRUNCATED_LINE]


def test_a_body_is_json_when_any_content_type_says_so_or_the_step_expects_json() -> (
    None
):
    output = answer_line(
        (201, {"Content-Type": ["text/plain", "application/json"]}, '{"a":1}'),
        (200, {}, "[1]"),
        rows=[["olovka"], ["sveska"]],
    )

    run = web_case_run(web_case("add"), judged("add", output), 2000)
    listing = web_case_run(
        web_case("list"), judged("list", answer_line((200, {}, "[1]"))), 2000
    )

    assert run.web is not None and listing.web is not None
    post, hello = run.web.steps
    assert (post.body, post.body_is_json) == ({"a": 1}, True)
    # No JSON type and no JSON expected: text, even when it parses.
    assert (hello.body, hello.body_is_json) == ("[1]", False)
    assert (listing.web.steps[0].body, listing.web.steps[0].body_is_json) == (
        [1],
        True,
    )


def test_sql_too_slow_for_a_busy_worker_is_checked_again_with_the_workers_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limits: list[float] = []
    slow_every_time = False

    def check(test_file: HttpTestFile, *, timeout_s: float) -> None:
        limits.append(timeout_s)
        if timeout_s == SQL_CHECK_TIMEOUT_S or slow_every_time:
            raise SqlCheckTimeoutError("The database SQL failed: too slow")

    monkeypatch.setattr(tools, "check_database_sql", check)

    parsed = tools.parse_cases(WEB_CASES, "http", retry_slow_sql=True)
    assert isinstance(parsed, HttpTestFile)
    assert limits == [SQL_CHECK_TIMEOUT_S, SQL_RECHECK_TIMEOUT_S]
    slow_every_time = True
    assert tools.parse_cases(WEB_CASES, "http", retry_slow_sql=True) == [
        "The database SQL failed: too slow"
    ]


def test_the_final_check_holds_web_sql_to_the_forms_time_limit_only(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Slow under the form's limit, fine under the worker's: the form would refuse it
    # (sql_unconfirmed), so the draft must not be verified.
    limits: list[float] = []

    def check(test_file: HttpTestFile, *, timeout_s: float) -> None:
        limits.append(timeout_s)
        if timeout_s == SQL_CHECK_TIMEOUT_S:
            raise SqlCheckTimeoutError("The database SQL failed: too slow")

    monkeypatch.setattr(tools, "check_database_sql", check)

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        return returning(web_draft())

    draft_id = run_agent(conn, settings, use_agent, body, language="flask")

    assert draft_row(conn, draft_id)["verified"] is False
    assert limits == [SQL_CHECK_TIMEOUT_S]
    assert [s["summary"] for s in step_rows(conn, draft_id)] == [
        "test file invalid: The database SQL failed: too slow"
    ]
    assert sandbox.requests == []


def test_a_host_that_cannot_check_the_sql_is_a_host_error_not_a_problem_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect = sqlite3.connect

    def no_reader(database: str, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if kwargs.get("uri"):
            raise sqlite3.OperationalError("unable to open database file")
        opened: sqlite3.Connection = connect(database, *args, **kwargs)
        return opened

    # testcases reads sqlite3.connect at call time.
    monkeypatch.setattr(sqlite3, "connect", no_reader)

    # testcases._check_query: a connect error is no longer a bare sqlite3.Error.
    with pytest.raises(SqlCheckUnconfirmedError, match="unable to open database"):
        testcases.check_database_sql(tools_web_file(), timeout_s=SQL_CHECK_TIMEOUT_S)
    # Not the SQL's fault: a SandboxError for the job, never a line the agent
    # rewrites good SQL for.
    with pytest.raises(SqlCheckHostError):
        tools.parse_cases(WEB_CASES, "http", retry_slow_sql=True)


def tools_web_file() -> HttpTestFile:
    parsed = parse_test_file(WEB_CASES)
    assert isinstance(parsed, HttpTestFile)
    return parsed


def test_a_host_error_in_a_tool_is_a_step_and_the_draft_runs_again(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_folder(test_file: HttpTestFile, *, timeout_s: float) -> None:
        raise SqlCheckUnconfirmedError("The SQL could not be checked: no space")

    monkeypatch.setattr(tools, "check_database_sql", no_folder)

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        tools.check_cases(WEB_CASES)
        return returning(None)

    draft_id = run_agent(conn, settings, use_agent, body, language="flask")

    # Left to its lease, as after a broken sandbox: it runs again, not failed.
    assert draft_row(conn, draft_id)["status"] == "running"
    assert [s["summary"] for s in step_rows(conn, draft_id)] == [SQL_CHECK_FAILED]


def test_blank_database_sql_is_refused_as_the_form_refuses_it() -> None:
    blank = WEB_CASES.replace(
        "database: |\n"
        "  CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL);\n"
        "  INSERT INTO items (name) VALUES ('olovka');\n",
        'database: "  \\n"\n',
    )

    assert tools.parse_cases(blank, "http", retry_slow_sql=False) == [EMPTY_DATABASE]


def test_a_deeply_nested_json_body_is_no_match_not_a_crash_of_the_judge() -> None:
    nested = "[" * 100_000 + "]" * 100_000
    output = answer_line((200, JSON_TYPE, nested))

    run = web_case_run(web_case("list"), judged("list", output), 2000)

    assert run.web is not None
    assert (run.web.steps[0].mark, run.web.steps[0].differs) == ("failed", ("json",))
    assert run.web.steps[0].body_is_json is False


def test_many_rows_leave_the_step_lines_the_cut_mark_and_the_note() -> None:
    rows = [[f"predmet {n}"] for n in range(40)]
    output = answer_line(
        (201, {"Location": ["/items/2"]}, "dodato"),
        (200, HTML_TYPE, "zdravo"),
        rows=rows,
        truncated=True,
    )

    run = web_case_run(web_case("add"), judged("add", output), 200)

    lines = run.actual.splitlines()
    assert len(run.actual) <= 200
    assert lines[0].startswith("step 1 POST /items [passed]: status 201")
    assert lines[-1] == TRUNCATED_LINE
    db_line = lines[-2]
    assert db_line.startswith('db_check [failed]: rows [["predmet 0"]')
    # Whole rows, then the mark: never a list cut in the middle.
    assert db_line.endswith("]] (cut)")
    kept = json.loads(
        db_line.removeprefix("db_check [failed]: rows ").removesuffix(" (cut)")
    )
    assert kept == rows[: len(kept)] and kept


def test_many_expected_rows_leave_the_step_lines() -> None:
    case = web_case("add").model_copy(
        update={
            "db_check": DbCheck(
                query="SELECT name FROM items", rows=[[f"p{n}"] for n in range(50)]
            )
        }
    )

    expected = web_case_run(case, judged("add", ""), 120).expected

    assert len(expected) <= 120
    assert expected.startswith("step 1 POST /items: status 201")
    assert expected.splitlines()[-1].endswith("]] (cut)")


def test_whole_rows_measure_the_list_as_it_is_written() -> None:
    rows: list[list[Any]] = [[n] for n in range(20)]

    kept, cut = web_runs._whole_rows(rows, 40)

    assert cut is True and kept
    assert len(json.dumps(kept, ensure_ascii=False)) <= 40
    # One more row would not fit: the limit is used, not undercounted.
    assert len(json.dumps(rows[: len(kept) + 1], ensure_ascii=False)) > 40


def test_a_cut_header_value_is_marked_in_the_readable_lines() -> None:
    output = answer_line(
        (201, {"Location": ["/items/" + "2" * 300]}, "dodato"),
        (200, HTML_TYPE, "zdravo"),
        rows=[["olovka"], ["sveska"]],
    )

    run = web_case_run(web_case("add"), judged("add", output), 100)

    assert run.web is not None
    assert run.web.steps[0].cut_headers == ("Location",)
    # Read with room to spare, so the line itself is not cut again.
    first = web_runs.actual_text(run.web, 2000).splitlines()[0]
    assert first.endswith(
        "header Location: " + ("/items/" + "2" * 300)[:100] + " (cut)"
    )


def test_an_app_that_gives_no_answer_has_no_data_and_its_traceback(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    (report,), _ = run_web(conn, settings, use_agent, CRASHING_WEB_APP)

    crashed = report.cases[0]
    assert (crashed.outcome, crashed.web, crashed.actual) == ("error", None, "")
    assert crashed.stderr == "ValueError: boom\n"
    assert crashed.expected.startswith("step 1 GET /items: status 200, json [")


def test_web_answers_are_cut_without_breaking_a_json_value_or_a_row(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    cut = 40
    (report,), _ = run_web(
        conn, with_drafts(settings, output_max_chars=cut), use_agent, LONG_WEB_APP
    )

    listing, adding = report.cases
    assert listing.web is not None and adding.web is not None
    (get,) = listing.web.steps
    # Too long to give whole: the start of the text, marked, never half a value.
    sent = json.dumps([{"id": n, "name": "x" * 10} for n in range(9)])
    assert (get.body, get.body_is_json, get.body_cut) == (sent[:cut], True, True)
    post, hello = adding.web.steps
    assert post.headers == {"Location": [("/items/" + "2" * 50)[:cut]]}
    assert (post.cut_headers, post.body_cut) == (("Location",), False)
    assert (hello.body, hello.body_cut) == ("z" * cut, True)
    # Whole rows only, as many as fit.
    assert (adding.web.db_rows, adding.web.db_rows_cut) == (
        [["olovka"], ["sveska"]],
        True,
    )
    assert adding.web.truncated is True
    assert all(len(case.actual) <= cut for case in report.cases)
    assert all(len(case.expected) <= cut for case in report.cases)


@pytest.mark.parametrize(
    ("cases_yaml", "problem"),
    [
        (
            WEB_CASES.replace("CREATE TABLE items", "CREATE TABL items"),
            'The database SQL failed: near "TABL": syntax error',
        ),
        (
            WEB_CASES.replace("FROM items ORDER", "FROM things ORDER"),
            (
                "case 'add': the db_check query does not run on the database SQL: "
                "no such table: things"
            ),
        ),
        (STUB_CASES_YAML, KIND_PROBLEMS["http"]),
        # Shaped as a stdin file, without kind: the kind is the problem, not its fields.
        ("cases:\n  - {name: a}\n", KIND_PROBLEMS["http"]),
        ("- steps: []\n", KIND_PROBLEMS["http"]),
        (
            WEB_CASES.replace("path: /hello", "path: hello"),
            "cases.1.steps.1.path: Value error, path must start with /",
        ),
    ],
)
def test_a_web_file_the_form_would_refuse_is_one_problem_line_and_never_runs(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    cases_yaml: str,
    problem: str,
) -> None:
    found: list[Any] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        found.append(tools.check_cases(cases_yaml))
        found.append(tools.run_cases(WEB_APP, cases_yaml))
        found.append(tools.check_cases(WEB_CASES))
        return returning(None)

    run_agent(conn, settings, use_agent, body, language="flask")

    checked, report, valid = found
    assert checked == [problem]
    assert (report.cases, report.problems) == ([], [problem])
    assert valid == []
    assert sandbox.requests == []


def test_a_web_file_for_a_stdin_language_is_one_problem_and_never_runs(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    found: list[Any] = []
    broken_web = WEB_CASES.replace("path: /hello", "path: hello")

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        found.append(tools.check_cases(WEB_CASES))
        found.append(tools.check_cases(broken_web))
        found.append(tools.run_cases(STUB_SOLUTION, WEB_CASES))
        return returning(None)

    run_agent(conn, settings, use_agent, body)

    valid_web, broken, report = found
    assert valid_web == broken == report.problems == [KIND_PROBLEMS["stdin"]]
    assert sandbox.requests == []


def web_draft(**changes: Any) -> Draft:
    return Draft(
        title="Predmeti",
        description_md="Napravi API za predmete.",
        cases_yaml=WEB_CASES,
        reference_solution=WEB_APP,
        time_limit_ms=2000,
        memory_limit_mb=64,
    ).model_copy(update=changes)


def test_a_web_draft_whose_reference_passes_is_verified(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        return returning(web_draft())

    draft_id = run_agent(conn, settings, use_agent, body, language="flask")

    assert draft_row(conn, draft_id)["verified"] is True
    (step,) = step_rows(conn, draft_id)
    assert (step["name"], step["summary"]) == ("final_check", "2 of 2 passed")
    (request,) = sandbox.requests
    assert sandbox.images == [settings.languages["flask"].image]
    assert (request.time_limit_ms, request.memory_limit_mb) == (2000, 64)


@pytest.mark.parametrize(
    ("changes", "summary"),
    [
        (
            {"cases_yaml": WEB_CASES.replace("CREATE TABLE", "CREATE TABL")},
            "test file invalid: The database SQL failed: near",
        ),
        (
            {"cases_yaml": WEB_CASES.replace("FROM items ORDER", "FROM x ORDER")},
            "test file invalid: case 'add': the db_check query does not run",
        ),
        ({"cases_yaml": STUB_CASES_YAML}, "test file invalid: this language needs"),
        ({"reference_solution": WRONG_WEB_APP}, "0 of 2 passed"),
    ],
)
def test_a_web_draft_the_form_would_refuse_or_its_reference_fails_is_not_verified(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    changes: dict[str, Any],
    summary: str,
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        return returning(web_draft(**changes))

    draft_id = run_agent(conn, settings, use_agent, body, language="flask")

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", False)
    (step,) = step_rows(conn, draft_id)
    assert step["summary"].startswith(summary)
    ran = "reference_solution" in changes
    assert len(sandbox.requests) == (1 if ran else 0)


# --- the budget ---------------------------------------------------------------------


def test_llm_calls_past_max_llm_calls_raise_without_calling_the_provider(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = OkLLM()
    refused: list[str] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        try:
            for _ in range(3):
                llm.generate(PROMPT)
        except DraftBudgetExceeded as e:
            refused.append(str(e))
        return returning(stub_draft("sr"))

    caplog.set_level(logging.INFO)
    draft_id = run_agent(
        conn, with_drafts(settings, max_llm_calls=2), use_agent, body, provider
    )

    assert len(provider.prompts) == 2
    assert refused == ["max_llm_calls"]
    assert [s["kind"] for s in step_rows(conn, draft_id)][:2] == ["llm", "llm"]
    # The agent's best draft is kept: the refusal is its chance to return it.
    assert draft_row(conn, draft_id)["status"] == "done"
    assert event_fields(caplog, "draft_budget_spent")["reason"] == "max_llm_calls"


def test_tool_calls_past_max_tool_calls_raise_before_anything_runs(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    refused: list[str] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        tools.check_cases(STUB_CASES_YAML)
        tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML)
        try:
            tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML)
        except DraftBudgetExceeded as e:
            refused.append(str(e))
        return returning(None)

    draft_id = run_agent(conn, with_drafts(settings, max_tool_calls=2), use_agent, body)

    assert refused == ["max_tool_calls"]
    assert len(sandbox.requests) == 1
    assert [s["name"] for s in step_rows(conn, draft_id)] == [
        "check_cases",
        "run_cases",
    ]


def test_a_draft_at_its_cost_cap_gets_no_more_llm_calls(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    events: list[str] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)  # 120 + 80 tokens at gpt-4.1-mini's prices: 0.000176
        try:
            llm.generate(PROMPT)
        except DraftBudgetExceeded as e:
            events.append(str(e))
        return returning(None)

    run_agent(conn, with_drafts(settings, max_cost=Decimal("0.0001")), use_agent, body)

    assert events == ["max_cost"]


@pytest.mark.parametrize("next_call", ["llm", "tool"])
def test_an_agent_that_calls_again_after_a_refusal_ends_its_run(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    caplog: pytest.LogCaptureFixture,
    next_call: str,
) -> None:
    # Before the fix this spun for ever: a refused call writes no step, so it never
    # met DraftLost, and the draft slot was never given back.
    caplog.set_level(logging.INFO)
    calls: list[str] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)
        while len(calls) < 100:  # the bound only keeps a regression from hanging
            calls.append("ask")
            try:
                if next_call == "llm":
                    llm.generate(PROMPT)
                else:
                    tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML)
            except Exception:  # noqa: BLE001, S112 - an agent that catches broadly
                continue
        return returning(stub_draft("sr"))

    limits = {"max_llm_calls": 1, "max_tool_calls": 1}
    draft_id = run_agent(conn, with_drafts(settings, **limits), use_agent, body)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "budget_spent")
    # llm: refused, then ended. tool: one run allowed, one refused, then ended.
    assert len(calls) == (2 if next_call == "llm" else 3)
    assert len(step_rows(conn, draft_id)) == (1 if next_call == "llm" else 2)
    # Logged once, however often the agent asked.
    spent = [
        r for r in caplog.records if getattr(r, "event", "") == "draft_budget_spent"
    ]
    assert len(spent) == 1


def test_an_agent_that_swallows_database_errors_from_the_budget_still_ends(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Against the contract, but it must not spin: every ask counts as a call.
    def database_gone(self: DraftBudget) -> tuple[Decimal, Decimal]:
        raise psycopg.OperationalError("gone")

    monkeypatch.setattr(DraftBudget, "_spent", database_gone)
    asks: list[str] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        while len(asks) < 100:  # the bound only keeps a regression from hanging
            asks.append("ask")
            try:
                llm.generate(PROMPT)
            except Exception:  # noqa: BLE001, S112 - an agent that catches broadly
                continue
        return returning(None)

    draft_id = run_agent(conn, with_drafts(settings, max_llm_calls=2), use_agent, body)

    # Two failed reads, one refusal, then the run ends.
    assert len(asks) == 4
    assert draft_row(conn, draft_id)["error_reason"] == "budget_spent"


def test_the_cost_cap_counts_the_steps_of_earlier_attempts(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    refused: list[str] = []
    draft_id = new_draft(conn)
    conn.execute(
        "UPDATE assignment_drafts SET total_cost = 0.5 WHERE id = %s", (draft_id,)
    )
    conn.commit()

    def agent(request: DraftRequest, tools: DraftTools, llm: LLMProvider) -> Any:
        try:
            llm.generate(PROMPT)
        except DraftBudgetExceeded as e:
            refused.append(str(e))
        return returning(None)

    use_agent(agent)
    run_round(conn, with_agent(settings, "test"))

    assert refused == ["max_cost"]


def other_drafts_spent(conn: psycopg.Connection, cost: str) -> None:
    """A step of another draft, this month, that cost `cost`."""
    other = new_draft(conn)
    conn.execute(
        """
        INSERT INTO draft_steps (draft_id, step_no, kind, name, started_at,
                                 duration_ms, model, input_tokens, output_tokens, cost)
        VALUES (%s, 1, 'llm', 'generate', NOW(), 1, 'm', 1, 1, %s)
        """,
        (other, cost),
    )
    conn.execute(
        "UPDATE assignment_drafts SET status = 'failed', error_reason = 'x', "
        "attempts = 1, finished_at = NOW() WHERE id = %s",
        (other,),
    )
    conn.commit()


def test_the_month_at_its_draft_cap_stops_every_drafts_llm(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
) -> None:
    other_drafts_spent(conn, "0.0100000")
    provider = OkLLM()
    refused: list[str] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        try:
            llm.generate(PROMPT)
        except DraftBudgetExceeded as e:
            refused.append(str(e))
        return returning(None)

    capped = with_drafts(settings, monthly_cost_cap=Decimal("0.01"))
    # The teacher's page (ticket 099) reads the same cap and the same month.
    assert drafts_off_reason(conn, capped) == "spent"
    assert drafts_off_reason(conn, settings) is None
    run_agent(conn, capped, use_agent, body, provider)

    assert refused == ["monthly_cost_cap"]
    assert provider.prompts == []


def test_draft_and_hint_spending_are_counted_apart(
    conn: psycopg.Connection, settings: Settings
) -> None:
    timezone = settings.llm.budget_timezone
    submission_id, _ = insert_submission(conn)
    insert_hint(conn, submission_id, cost="0.0020000", currency="USD")
    conn.commit()
    other_drafts_spent(conn, "0.0300000")

    assert draft_spending_this_month(conn, timezone) == Decimal("0.03")
    assert get_current_monthly_spending(conn, timezone) == Decimal("0.002")


def test_a_hint_month_at_its_cap_does_not_stop_drafts(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    submission_id, _ = insert_submission(conn)
    insert_hint(conn, submission_id, cost="20.0000000", currency="USD")
    # The submission is queued: students come first, so this round takes it.
    conn.execute(
        "UPDATE submissions SET status = 'done' WHERE id = %s", (submission_id,)
    )
    conn.commit()
    provider = OkLLM()

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)
        return returning(None)

    run_agent(conn, settings, use_agent, body, provider)

    assert settings.llm.monthly_cost_cap < Decimal(20)
    assert len(provider.prompts) == 1


# --- drafts off ---------------------------------------------------------------------


def test_with_a_zero_monthly_cap_a_queued_draft_fails_drafts_off(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    called: list[str] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        called.append("agent")
        return returning(None)

    off = with_drafts(settings, monthly_cost_cap=Decimal(0))
    draft_id = run_agent(conn, off, use_agent, body)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "drafts_off")
    assert called == [] and step_rows(conn, draft_id) == []
    # The teacher's page (ticket 099) offers no draft by the same rule.
    assert drafts_off_reason(conn, off) == "no_budget"
    no_provider = settings.model_copy(
        update={"llm": settings.llm.model_copy(update={"provider": ""})}
    )
    assert drafts_off_reason(conn, no_provider) == "no_budget"


@pytest.mark.parametrize(
    ("cap", "provider", "reason"),
    [
        (Decimal(0), "openai", "monthly_cost_cap_zero"),
        (Decimal(3), "", "no_provider"),
        (Decimal(3), "openai", None),
    ],
)
def test_the_worker_says_at_startup_when_drafts_are_off(
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
    cap: Decimal,
    provider: str,
    reason: str | None,
) -> None:
    configured = with_drafts(settings, monthly_cost_cap=cap).model_copy(
        update={"llm": settings.llm.model_copy(update={"provider": provider})}
    )
    caplog.set_level(logging.INFO)

    worker.log_if_drafts_off(configured)

    logged = [r for r in caplog.records if getattr(r, "event", "") == "drafts_disabled"]
    if reason is None:
        assert logged == []
    else:
        assert event_fields(caplog, "drafts_disabled")["reason"] == reason


def test_without_a_provider_a_queued_draft_fails_drafts_off(
    conn: psycopg.Connection, settings: Settings
) -> None:
    draft_id = new_draft(conn)

    claim_and_run_one(conn, settings, RunnerGuard([], ""), draft_llm=None)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "drafts_off")


# --- the step of an LLM call ----------------------------------------------------------


@pytest.mark.parametrize(
    "error", [LLMTimeoutError("timeout"), LLMError("provider said no")]
)
def test_a_failed_llm_call_is_a_step_with_its_error_no_cost_and_no_answer(
    conn: psycopg.Connection, settings: Settings, use_agent: Any, error: LLMError
) -> None:
    provider = FakeLLM([error])

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        try:
            llm.generate(PROMPT)
        except LLMError:
            pass
        return returning(None)

    draft_id = run_agent(conn, settings, use_agent, body, provider)

    (step,) = step_rows(conn, draft_id)
    assert (step["kind"], step["model"], step["summary"]) == (
        "llm",
        settings.llm.model,
        type(error).__name__,
    )
    assert (step["input_tokens"], step["output_tokens"], step["cost"]) == (0, 0, 0)
    assert step["answer"] is None


def answering(text: str) -> FakeLLM:
    """A provider giving one answer of `text`, at OkLLM's size."""
    return llm_answers(text)


def test_an_llm_step_stores_the_answer_as_the_database_can_hold_it(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)
        tools.check_cases(STUB_CASES_YAML)
        return returning(None)

    draft_id = run_agent(
        conn, settings, use_agent, body, answering("print(1)\x00\n\ud800kraj")
    )

    llm_step, tool_step = step_rows(conn, draft_id)
    assert llm_step["answer"] == f"print(1){NUL_SYMBOL}\n�kraj"
    assert (tool_step["kind"], tool_step["answer"]) == ("tool", None)


def test_a_long_answer_is_cut_and_its_tokens_and_cost_stay_the_calls(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)
        return returning(None)

    short = run_agent(conn, settings, use_agent, body, answering("a"))
    capped = with_drafts(settings, step_answer_max_chars=10)
    cut = run_agent(conn, capped, use_agent, body, answering("0123456789" + "x" * 50))
    whole = run_agent(conn, capped, use_agent, body, answering("0123456789"))

    (short_step,) = step_rows(conn, short)
    (cut_step,) = step_rows(conn, cut)
    (whole_step,) = step_rows(conn, whole)
    # Cut within the cap, and marked: one exactly the cap's length is whole.
    assert cut_step["answer"] == "0123" + ANSWER_CUT_MARK
    assert whole_step["answer"] == "0123456789"
    assert (cut_step["input_tokens"], cut_step["output_tokens"]) == (120, 80)
    assert cut_step["cost"] == short_step["cost"] > 0
    assert draft_row(conn, cut)["total_cost"] == cut_step["cost"]


def test_a_step_does_not_print_its_answer() -> None:
    step = DraftStep(
        kind="llm",
        name="generate",
        started_at=datetime.datetime.now(datetime.UTC),
        duration_ms=1,
        answer="the whole generated assignment",
    )

    assert "the whole generated assignment" not in repr(step)


def test_the_database_refuses_a_tool_step_with_an_answer(
    conn: psycopg.Connection,
) -> None:
    draft_id = new_draft(conn)

    with pytest.raises(psycopg.errors.CheckViolation) as refused:
        conn.execute(
            "INSERT INTO draft_steps (draft_id, step_no, kind, name, started_at, "
            "duration_ms, summary, answer) "
            "VALUES (%s, 1, 'tool', 'run_cases', NOW(), 1, '1 of 1 passed', 'x')",
            (draft_id,),
        )
    assert refused.value.diag.constraint_name == "draft_steps_answer_only_llm"


def answer_column(conn: psycopg.Connection) -> list[tuple[Any, ...]]:
    return conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'draft_steps' AND column_name = 'answer'"
    ).fetchall()


def test_the_answer_migration_keeps_existing_steps_null_and_rolls_back(
    conn: psycopg.Connection,
) -> None:
    draft_id = new_draft(conn)
    # Inside the test's transaction, which is rolled back: DDL is transactional.
    conn.execute(ANSWER_MIGRATION.read_text().split(DOWN_MARKER, 1)[1])
    assert answer_column(conn) == []
    conn.execute(
        "INSERT INTO draft_steps (draft_id, step_no, kind, name, started_at, "
        "duration_ms, model, input_tokens, output_tokens, cost) "
        "VALUES (%s, 1, 'llm', 'generate', NOW(), 1, 'm', 1, 1, 0)",
        (draft_id,),
    )

    conn.execute(read_up_sql(ANSWER_MIGRATION))

    stored = conn.execute(
        "SELECT answer FROM draft_steps WHERE draft_id = %s", (draft_id,)
    ).fetchall()
    assert stored == [(None,)]
    conn.execute(
        "UPDATE draft_steps SET answer = 'x' WHERE draft_id = %s AND kind = 'llm'",
        (draft_id,),
    )
    conn.execute(ANSWER_MIGRATION.read_text().split(DOWN_MARKER, 1)[1])
    assert answer_column(conn) == []


def test_no_answer_reaches_a_log_line(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)
        try:
            llm.generate(PROMPT)
        except DraftBudgetExceeded:
            pass
        return returning(stub_draft("sr"))

    caplog.set_level(logging.DEBUG)
    draft_id = run_agent(
        conn,
        with_drafts(settings, max_llm_calls=1),
        use_agent,
        body,
        answering("SECRET_ANSWER def resi(): pass"),
    )

    assert step_rows(conn, draft_id)[0]["answer"] == "SECRET_ANSWER def resi(): pass"
    assert event_fields(caplog, "draft_budget_spent")["reason"] == "max_llm_calls"
    assert event_fields(caplog, "draft_finished")["status"] == "done"
    assert "SECRET_ANSWER" not in caplog.text
    for record in caplog.records:
        assert "SECRET_ANSWER" not in repr(record.__dict__)


def test_a_draft_model_of_its_own_is_priced_with_its_own_prices(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    own = with_drafts(
        settings,
        model="draft-model",
        input_price_per_1m_tokens=Decimal(1000),
        output_price_per_1m_tokens=Decimal(2000),
    )

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)
        return returning(None)

    draft_id = run_agent(conn, own, use_agent, body)

    (step,) = step_rows(conn, draft_id)
    # 120 input and 80 output tokens: 0.12 + 0.16.
    assert (step["model"], step["cost"]) == (OK_MODEL, Decimal("0.28"))


def test_a_draft_model_without_prices_is_refused() -> None:
    data = load_settings(REPO_CONFIG).model_dump()
    data["drafts"]["model"] = "gpt-4.1"

    with pytest.raises(ValidationError, match=r"drafts\.model"):
        Settings.model_validate(data)


def test_no_provider_sdk_is_imported_in_the_drafts_package() -> None:
    importing = re.compile(r"^\s*(import|from)\s+(openai|anthropic)\b", re.MULTILINE)

    offenders = [
        path.name
        for path in DRAFTS_DIR.glob("*.py")
        if importing.search(path.read_text())
    ]

    assert offenders == []


# --- the final check ----------------------------------------------------------------


def test_a_draft_whose_reference_fails_is_done_not_verified_with_the_failing_cases(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        return returning(stub_with(reference_solution=WRONG_SOLUTION))

    draft_id = run_agent(conn, settings, use_agent, body)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", False)
    assert row["outcome"]["draft"]["reference_solution"] == WRONG_SOLUTION
    (step,) = step_rows(conn, draft_id)
    assert (step["name"], step["summary"]) == (
        "final_check",
        "0 of 3 passed; small: failed, negative: failed, large: failed",
    )
    # Run with the draft's own limits, not the tools' defaults.
    (request,) = sandbox.requests
    assert (request.time_limit_ms, request.memory_limit_mb) == (1000, 64)


def test_the_final_check_counts_against_no_budget(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML)  # the only call allowed
        return returning(stub_draft("sr"))

    draft_id = run_agent(conn, with_drafts(settings, max_tool_calls=1), use_agent, body)

    assert draft_row(conn, draft_id)["verified"] is True
    assert [s["name"] for s in step_rows(conn, draft_id)] == [
        "run_cases",
        "final_check",
    ]


@pytest.mark.parametrize(
    ("changes", "summary"),
    [
        ({"time_limit_ms": 10_000_000}, "not run: time_too_high"),
        ({"memory_limit_mb": 1}, "not run: memory_too_low"),
        ({"cases_yaml": "cases: []"}, "test file invalid: cases: List should have"),
    ],
)
def test_a_draft_the_assignment_form_would_refuse_is_not_verified(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    changes: dict[str, Any],
    summary: str,
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        return returning(stub_with(**changes))

    draft_id = run_agent(conn, settings, use_agent, body)

    assert draft_row(conn, draft_id)["verified"] is False
    (step,) = step_rows(conn, draft_id)
    assert step["summary"].startswith(summary)
    assert sandbox.requests == []


def test_a_broken_sandbox_in_the_final_check_keeps_the_draft_unverified(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    sandbox.broken.add(STUB_SOLUTION)

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        return returning(stub_draft("sr"))

    draft_id = run_agent(conn, settings, use_agent, body)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", False)
    assert row["outcome"]["draft"] is not None
    assert [s["summary"] for s in step_rows(conn, draft_id)] == ["sandbox error"]


def test_a_broken_sandbox_in_a_tool_leaves_the_draft_to_run_again(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Docker busy for a moment is not the draft's fault: it runs again after its
    # lease, as a submission does, instead of failing for good.
    sandbox.broken.add(STUB_SOLUTION)

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML)
        return returning(None)

    caplog.set_level(logging.INFO)
    draft_id = run_agent(conn, settings, use_agent, body)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"], row["attempts"]) == (
        "running",
        None,
        1,
    )
    assert [s["summary"] for s in step_rows(conn, draft_id)] == ["sandbox error"]
    error = event_fields(caplog, "job_error")
    assert (error["draft_id"], error["reason"]) == (draft_id, "SandboxError")
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_a_lone_surrogate_in_generated_cases_is_checked_as_it_is_stored(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    # An LLM's JSON "\ud83d" decodes to half a surrogate pair; it is stored as U+FFFD,
    # and the run and the check see that same text.
    cases = "# \ud83d\n" + STUB_CASES_YAML
    reports: list[RunReport] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        reports.append(tools.run_cases(STUB_SOLUTION, cases))
        return returning(stub_with(cases_yaml=cases))

    draft_id = run_agent(conn, settings, use_agent, body)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", True)
    assert row["outcome"]["draft"]["cases_yaml"].startswith("# �\n")
    assert reports[0].all_passed


def test_an_image_of_another_runner_hands_the_draft_back_uncharged(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sandbox.broken.add(STUB_SOLUTION)
    guard = RunnerGuard([], "")
    guard.stopped.set()  # what confirm_mismatch finds after a real mismatch
    went_on: list[str] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        try:
            tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML)
        except Exception:  # noqa: BLE001 - an agent that catches broadly
            went_on.append("swallowed")
        went_on.append("went on")
        return returning(None)

    caplog.set_level(logging.INFO)
    draft_id = run_agent(conn, settings, use_agent, body, guard=guard)

    assert went_on == []
    row = draft_row(conn, draft_id)
    assert (row["status"], row["attempts"], row["error_reason"]) == ("queued", 0, None)
    assert event_fields(caplog, "draft_released")["reason"] == "sandbox_image_mismatch"


# --- the real sandbox ---------------------------------------------------------------


@pytest.fixture
def real_sandbox_settings(settings: Settings, sandbox_owner_label: str) -> Settings:
    """The real sandbox, its containers owned by this run, with a short deadline: the
    tools' default time limit is then the deadline (the Python profile sets none)."""
    sandbox = settings.sandbox.model_copy(
        update={"timeout_s": 5, "owner_label": sandbox_owner_label}
    )
    return settings.model_copy(update={"sandbox": sandbox})


def one_case(expected: str = "", stdin: str = "") -> str:
    # JSON strings are YAML double-quoted strings, escapes included.
    return (
        "cases:\n"
        f"  - name: only\n    input: {json.dumps(stdin)}\n"
        f"    expected_output: {json.dumps(expected)}\n"
    )


def run_for_real(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    code: str,
    cases: str,
    language: str | None = None,
) -> RunReport:
    reports: list[RunReport] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        reports.append(tools.run_cases(code, cases))
        return returning(None)

    run_agent(conn, settings, use_agent, body, language=language)
    return reports[0]


# A Flask draft as ticket 117's agent would write one: a login kept in the session
# cookie, then a note stored for the logged-in user.
NOTES_APP = """\
import sqlite3

from flask import Flask, jsonify, request, session

app = Flask(__name__)


@app.post("/login")
def login():
    session["user"] = request.form["user"]
    return "", 204


@app.post("/notes")
def add_note():
    if "user" not in session:
        return jsonify(error="login first"), 401
    text = request.form["text"]
    with sqlite3.connect("app.db") as db:
        db.execute("INSERT INTO notes (owner, text) VALUES (?, ?)", (session["user"], text))
    return jsonify(owner=session["user"], text=text), 201
"""
NOTES_CASES = """\
kind: http
database: |
  CREATE TABLE notes (id INTEGER PRIMARY KEY, owner TEXT NOT NULL, text TEXT NOT NULL);
cases:
  - name: login then note
    steps:
      - method: POST
        path: /login
        form: {user: ana}
        expect: {status: 204}
      - method: POST
        path: /notes
        form: {text: zdravo}
        expect: {status: 201, headers: {Content-Type: application/json}}
    db_check:
      query: SELECT owner, text FROM notes ORDER BY id
      rows: [[ana, zdravo]]
  - name: no login
    steps:
      - method: POST
        path: /notes
        form: {text: zdravo}
        expect: {status: 401, json: {error: login first}}
"""


@pytest.mark.malicious
def test_a_flask_draft_runs_in_the_real_flask_image_and_reports_the_answers(
    conn: psycopg.Connection, real_sandbox_settings: Settings, use_agent: Any
) -> None:
    report = run_for_real(
        conn, real_sandbox_settings, use_agent, NOTES_APP, NOTES_CASES, "flask"
    )

    assert report.problems == []
    assert [(c.name, c.outcome) for c in report.cases] == [
        ("login then note", "passed"),
        ("no login", "passed"),
    ]
    noted, refused = (case.web for case in report.cases)
    assert noted is not None and refused is not None
    login, note = noted.steps
    assert (login.status, login.body, login.body_is_json) == (204, "", False)
    # The session cookie of step 1 carried the login into step 2.
    assert note.status == 201
    assert (note.body, note.body_is_json) == ({"owner": "ana", "text": "zdravo"}, True)
    assert note.headers == {"Content-Type": ["application/json"]}
    assert (noted.db_rows, noted.db_mark, noted.truncated) == (
        [["ana", "zdravo"]],
        "passed",
        False,
    )
    assert refused.steps[0].body == {"error": "login first"}
    assert refused.db_rows is None


def llm_answers(*texts: str) -> FakeLLM:
    return FakeLLM(
        [
            LLMResult(
                text=text,
                input_tokens=120,
                output_tokens=80,
                model=OK_MODEL,
                latency_ms=0,
            )
            for text in texts
        ]
    )


# The draft prompt's example app with one mistake each (ticket 117).
WRONG_STATUS = FLASK_EXAMPLE.replace("year=year), 201", "year=year)")
NO_YEAR_CHECK = FLASK_EXAMPLE.replace(" or type(year) is not int", "")
NO_ORDER_BY = FLASK_EXAMPLE.replace(" FROM books ORDER BY id", " FROM books")


@pytest.mark.malicious
def test_the_graph_agent_fills_and_verifies_a_flask_draft_in_the_real_sandbox(
    conn: psycopg.Connection, real_sandbox_settings: Settings
) -> None:
    # The graph agent on the draft prompt's own example, end to end through the job:
    # the hidden cases are filled from the example app's real answers, a wrong app
    # its killing requests expose adds a case, and the job's final check verifies it.
    assert WRONG_STATUS != FLASK_EXAMPLE != NO_YEAR_CHECK != NO_ORDER_BY
    draft = Draft(
        title="Books",
        description_md="GET /books, GET /books/<id>, POST /books.",
        cases_yaml=EXAMPLE_WEB_TEST_FILE,
        reference_solution=FLASK_EXAMPLE,
        time_limit_ms=2000,
        memory_limit_mb=64,
    )
    year_as_text: dict[str, Any] = {
        "method": "POST",
        "path": "/books",
        "json": {"title": "X", "year": "1990"},
    }
    apps = WrongApps(
        wrong_apps=[
            WrongApp(
                mistake="200 for a new book",
                code=WRONG_STATUS,
                killing_steps=[],
                killing_db_check=None,
            ),
            WrongApp(
                mistake="a year as text is accepted",
                code=NO_YEAR_CHECK,
                killing_steps=[year_as_text],
                killing_db_check="SELECT COUNT(*) FROM books",
            ),
            # Not a mistake on SQLite, which returns them by id anyway: a survivor.
            WrongApp(
                mistake="no ORDER BY",
                code=NO_ORDER_BY,
                killing_steps=[{"method": "GET", "path": "/books"}],
                killing_db_check=None,
            ),
        ]
    )
    draft_id = queue_in(conn, "flask")
    llm = llm_answers(draft.model_dump_json(), apps.model_dump_json())

    run_round(conn, with_agent(real_sandbox_settings, "graph"), llm)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", True)
    outcome = row["outcome"]
    assert outcome["note"] == NOTES["sr"]["weak_cases"]
    parsed = parse_test_file(outcome["draft"]["cases_yaml"])
    assert isinstance(parsed, HttpTestFile)
    cases = {case.name: case for case in parsed.cases}

    def expects(name: str) -> list[dict[str, Any] | None]:
        return [
            None
            if step.expect is None
            else step.expect.model_dump(by_alias=True, exclude_unset=True)
            for step in cases[name].steps
        ]

    title_error = {"error": "title and year are required"}
    assert expects("no such book") == [
        {"status": 404, "json": {"error": "no such book"}}
    ]
    assert expects("a book without a title") == [{"status": 400, "json": title_error}]
    without_title = cases["a book without a title"].db_check
    assert without_title is not None and without_title.rows == [[2]]
    assert expects("add, then read it back") == [
        None,
        {"status": 200, "json": {"id": 3, "title": "Ulysses", "year": 1922}},
    ]
    added = cases["dodatni skriveni primer 1"]
    assert added.hidden and added.db_check is not None
    assert expects("dodatni skriveni primer 1") == [
        {"status": 400, "json": title_error}
    ]
    assert added.db_check.rows == [[2]]
    assert len(cases) == 6


def malicious(name: str) -> str:
    return (Path(__file__).parent / "malicious" / name).read_text()


@pytest.mark.malicious
@pytest.mark.parametrize(
    ("code", "outcome"),
    [
        (STUB_SOLUTION, "passed"),
        (WRONG_SOLUTION, "failed"),
        ("while True:\n    pass\n", "tle"),
        ("raise ValueError('boom')\n", "error"),
    ],
)
def test_run_cases_in_the_real_sandbox(
    conn: psycopg.Connection,
    real_sandbox_settings: Settings,
    use_agent: Any,
    code: str,
    outcome: str,
) -> None:
    report = run_for_real(
        conn, real_sandbox_settings, use_agent, code, one_case("3\n", "1 2\n")
    )

    assert [case.outcome for case in report.cases] == [outcome]
    if outcome == "error":
        assert report.cases[0].stderr.endswith("ValueError: boom\n")


@pytest.mark.malicious
def test_the_stub_draft_is_verified_in_the_real_sandbox(
    conn: psycopg.Connection, real_sandbox_settings: Settings
) -> None:
    draft_id = new_draft(conn)

    run_round(conn, with_agent(real_sandbox_settings, "stub"))

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", True)
    assert [s["summary"] for s in step_rows(conn, draft_id)][-1] == "3 of 3 passed"


@pytest.mark.malicious
def test_a_bad_test_file_never_reaches_the_real_sandbox(
    conn: psycopg.Connection, real_sandbox_settings: Settings, use_agent: Any
) -> None:
    report = run_for_real(
        conn, real_sandbox_settings, use_agent, STUB_SOLUTION, "cases: [oops"
    )

    assert report.cases == [] and report.problems


@pytest.mark.malicious
@pytest.mark.parametrize(
    "program",
    ["network_attempt.py", "write_outside_tmp.py", "read_secrets.py", "privileges.py"],
)
def test_generated_code_is_contained_like_a_students(
    conn: psycopg.Connection,
    real_sandbox_settings: Settings,
    use_agent: Any,
    monkeypatch: pytest.MonkeyPatch,
    program: str,
) -> None:
    monkeypatch.setenv("HINTRUN_TEST_SECRET", "super-secret")

    report = run_for_real(
        conn, real_sandbox_settings, use_agent, malicious(program), one_case()
    )

    assert report.cases[0].actual.startswith("BLOCKED")


@pytest.mark.malicious
@pytest.mark.parametrize(
    ("program", "outcomes"),
    [
        ("infinite_loop.py", {"tle"}),
        ("large_output.py", {"ole"}),
        ("memory_bomb.py", {"mle"}),
        ("process_bomb.py", {"error", "tle"}),
    ],
)
def test_generated_code_is_stopped_at_the_limits_like_a_students(
    conn: psycopg.Connection,
    real_sandbox_settings: Settings,
    use_agent: Any,
    program: str,
    outcomes: set[str],
) -> None:
    report = run_for_real(
        conn, real_sandbox_settings, use_agent, malicious(program), one_case()
    )

    assert report.cases[0].outcome in outcomes
    if program == "process_bomb.py":
        assert "Resource temporarily unavailable" in report.cases[0].stderr


def test_run_cases_with_a_drafts_own_limits_runs_with_them(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML, 1500, 48)
        return returning(None)

    run_agent(conn, settings, use_agent, body)

    (request,) = sandbox.requests
    assert (request.time_limit_ms, request.memory_limit_mb) == (1500, 48)


def test_limits_the_form_would_refuse_come_back_as_problems_and_nothing_runs(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    found: list[RunReport] = []
    too_long = settings.sandbox.timeout_s * 1000 + 1

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        found.append(tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML, too_long, 64))
        return returning(None)

    draft_id = run_agent(conn, settings, use_agent, body)

    (refused,) = found
    assert (refused.cases, refused.all_passed) == ([], False)
    assert refused.problems == [
        f"time_limit_ms is above {settings.sandbox.timeout_s * 1000}"
    ]
    assert sandbox.requests == []
    assert [s["summary"] for s in step_rows(conn, draft_id)] == [
        "not run: time_too_high"
    ]


# --- the teacher's banned names (FR-98, ticket 125) ---------------------------------

# `sorted` on line 2; the stub's sums otherwise.
SORTED_SOLUTION = "a, b = map(int, input().split())\nprint(sum(sorted([a, b])))\n"
# A wrong solution with the banned name: the smaller of the two.
SORTED_WRONG = "a, b = map(int, input().split())\nprint(sorted([a, b])[0])\n"
SORTED_PROBLEM = (
    "reference_solution uses names the teacher banned: `sorted` (line 2). Do that "
    "work in the solution's own code instead: a loop, or a function with another name."
)


@pytest.fixture
def sorted_outputs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(OUTPUTS, SORTED_SOLUTION, OUTPUTS[STUB_SOLUTION])
    monkeypatch.setitem(
        OUTPUTS,
        SORTED_WRONG,
        {"small": "1\n", "negative": "-5\n", "large": "1000000\n"},
    )


def drafted_answer(reference: str) -> str:
    return stub_with(reference_solution=reference).model_dump_json()


def tool_summaries(conn: psycopg.Connection, draft_id: int) -> list[str]:
    return [s["summary"] for s in step_rows(conn, draft_id) if s["kind"] == "tool"]


@pytest.mark.usefixtures("sorted_outputs")
def test_a_reference_with_a_banned_name_is_refused_and_a_wrong_solution_still_runs(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    reports: list[RunReport] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)  # the model writes SORTED_SOLUTION as its reference
        reports.append(tools.run_cases(SORTED_SOLUTION, STUB_CASES_YAML))
        reports.append(tools.run_cases(SORTED_WRONG, STUB_CASES_YAML))
        return returning(None)

    llm = llm_answers(drafted_answer(SORTED_SOLUTION))
    draft_id = run_agent(
        conn, settings, use_agent, body, llm, forbidden=("sorted", "max")
    )

    reference, wrong = reports
    assert (reference.cases, reference.all_passed) == ([], False)
    assert reference.problems == [SORTED_PROBLEM]
    assert (wrong.problems, len(wrong.cases)) == ([], 3)
    assert [request.code for request in sandbox.requests] == [SORTED_WRONG]
    assert tool_summaries(conn, draft_id) == [
        "not run: banned names used: `sorted` (line 2)",
        "0 of 3 passed; small: failed, negative: failed, large: failed",
    ]


@pytest.mark.usefixtures("sorted_outputs")
def test_a_refused_reference_costs_no_tool_call_but_the_same_one_again_does(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
) -> None:
    reports: list[RunReport | str] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)
        reports.append(tools.run_cases(SORTED_SOLUTION, STUB_CASES_YAML))  # free
        reports.append(tools.run_cases(SORTED_WRONG, STUB_CASES_YAML))  # the 1 call
        try:
            tools.run_cases(SORTED_SOLUTION, STUB_CASES_YAML)  # again: counted
        except DraftBudgetExceeded:
            reports.append("refused")
        return returning(None)

    llm = llm_answers(drafted_answer(SORTED_SOLUTION))
    run_agent(
        conn,
        with_drafts(settings, max_tool_calls=1),
        use_agent,
        body,
        llm,
        forbidden=("sorted",),
    )

    refused, ran, again = reports
    assert isinstance(refused, RunReport) and refused.problems == [SORTED_PROBLEM]
    assert isinstance(ran, RunReport) and len(ran.cases) == 3
    assert again == "refused"


@pytest.mark.usefixtures("sorted_outputs")
@pytest.mark.parametrize(
    ("language", "forbidden"),
    [("python", ()), ("c", ("sorted",)), ("nasm", ("sorted",)), ("cpp", ("sorted",))],
)
def test_without_bans_or_in_a_language_not_checked_the_reference_runs(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    language: str,
    forbidden: tuple[str, ...],
) -> None:
    reports: list[RunReport] = []

    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        llm.generate(PROMPT)
        reports.append(tools.run_cases(SORTED_SOLUTION, STUB_CASES_YAML))
        return returning(stub_with(reference_solution=SORTED_SOLUTION))

    llm = llm_answers(drafted_answer(SORTED_SOLUTION))
    draft_id = run_agent(
        conn, settings, use_agent, body, llm, language=language, forbidden=forbidden
    )

    (report,) = reports
    assert report.all_passed and report.problems == []
    assert draft_row(conn, draft_id)["verified"] is True
    assert tool_summaries(conn, draft_id) == ["3 of 3 passed", "3 of 3 passed"]


@pytest.mark.usefixtures("sorted_outputs")
@pytest.mark.parametrize(
    ("language", "forbidden", "draft", "summary"),
    [
        (
            "python",
            ("max", "sorted"),
            stub_with(reference_solution=SORTED_SOLUTION),
            "not run: banned names used: `sorted` (line 2)",
        ),
        # A teacher who bans flask gets Flask drafts that are never verified.
        (
            "flask",
            ("flask",),
            web_draft(),
            # Line 2's Flask is flask.Flask, imported on line 1.
            "not run: banned names used: `flask` (lines 1, 2)",
        ),
        ("python", ("sorted",), stub_with(), "3 of 3 passed"),
        ("flask", ("sorted",), web_draft(), "2 of 2 passed"),
    ],
)
def test_the_final_check_refuses_a_reference_with_a_banned_name(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    sandbox: CodeSandbox,
    language: str,
    forbidden: tuple[str, ...],
    draft: Draft,
    summary: str,
) -> None:
    def body(tools: DraftTools, llm: LLMProvider) -> DraftOutcome:
        return returning(draft)

    draft_id = run_agent(
        conn, settings, use_agent, body, language=language, forbidden=forbidden
    )

    refused = summary.startswith("not run")
    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", not refused)
    # What the page shows: stored with the outcome, by name with its lines.
    stored = row["outcome"].get("banned")
    if refused:
        name = forbidden[-1] if language == "python" else "flask"
        lines = [2] if language == "python" else [1, 2]
        assert stored == [{"name": name, "lines": lines}]
    else:
        assert stored is None
    (step,) = step_rows(conn, draft_id)
    assert (step["name"], step["summary"]) == ("final_check", summary)
    assert len(sandbox.requests) == (0 if refused else 1)


@pytest.mark.usefixtures("sorted_outputs")
def test_a_graph_run_revises_a_banned_reference_and_ends_verified(
    conn: psycopg.Connection, settings: Settings, sandbox: CodeSandbox
) -> None:
    wrong = WrongSolutions(
        wrong_solutions=[
            # The model was told not to; if it does, the solution still runs and the
            # cases catch it (not a survivor, which would add a note).
            WrongSolution(
                mistake="the smaller one", code=SORTED_WRONG, killing_input="1 2"
            ),
            WrongSolution(
                mistake="always zero", code=WRONG_SOLUTION, killing_input="1 2"
            ),
            WrongSolution(
                mistake="always zero again", code=WRONG_SOLUTION, killing_input="3 4"
            ),
        ]
    )
    draft_id = queue_banned(conn, "python", ("sorted",))
    llm = llm_answers(
        drafted_answer(SORTED_SOLUTION),
        drafted_answer(STUB_SOLUTION),
        wrong.model_dump_json(),
    )

    run_round(conn, with_agent(settings, "graph"), llm)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", True)
    assert row["outcome"]["note"] == ""
    assert row["outcome"]["draft"]["reference_solution"] == STUB_SOLUTION
    # The refusal reached the model as the reason to revise.
    assert SORTED_PROBLEM in llm.prompts[1].user
    summaries = tool_summaries(conn, draft_id)
    assert summaries[0] == "not run: banned names used: `sorted` (line 2)"
    assert summaries[1] == summaries[-1] == "3 of 3 passed"
    assert [r.code for r in sandbox.requests] == [
        STUB_SOLUTION,
        SORTED_WRONG,
        WRONG_SOLUTION,
        WRONG_SOLUTION,
        STUB_SOLUTION,
    ]


# --- what the note says the agent did not check (ticket 126) ------------------------


def answered(text: str) -> LLMResult:
    return LLMResult(
        text=text, input_tokens=120, output_tokens=80, model=OK_MODEL, latency_ms=0
    )


def test_a_graph_run_whose_wrong_solutions_never_ran_is_verified_and_says_so(
    conn: psycopg.Connection, settings: Settings, sandbox: CodeSandbox
) -> None:
    # 124's real draft: the call after the reference passed hit drafts.timeout_s.
    draft_id = new_draft(conn)
    llm = FakeLLM(
        [answered(drafted_answer(STUB_SOLUTION)), LLMTimeoutError("drafts.timeout_s")]
    )

    run_round(conn, with_agent(settings, "graph"), llm)

    row = draft_row(conn, draft_id)
    # "Verified" keeps its meaning: the reference passes every case.
    assert (row["status"], row["verified"]) == ("done", True)
    assert row["outcome"]["note"] == (
        f"{NOTES['sr']['llm_failed']} {NOTES['sr']['unchecked']}"
    )
    # No wrong solution ran: the reference, then the final check.
    assert [r.code for r in sandbox.requests] == [STUB_SOLUTION, STUB_SOLUTION]


@pytest.mark.usefixtures("sorted_outputs")
def test_a_graph_run_whose_every_reference_was_refused_says_it_never_ran(
    conn: psycopg.Connection, settings: Settings, sandbox: CodeSandbox
) -> None:
    draft_id = queue_banned(conn, "python", ("sorted",))
    rounds = settings.drafts.max_rounds
    llm = llm_answers(*[drafted_answer(SORTED_SOLUTION)] * (rounds + 1))

    run_round(conn, with_agent(settings, "graph"), llm)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", False)
    assert row["outcome"]["note"] == CHECK_NOTES["sr"]["banned"]
    # The page's reason, from the final check, says the same.
    assert row["outcome"]["banned"] == [{"name": "sorted", "lines": [2]}]
    assert sandbox.requests == []


@pytest.mark.usefixtures("sorted_outputs")
def test_a_banned_reference_repeated_until_the_budget_says_it_never_ran(
    conn: psycopg.Connection, settings: Settings, sandbox: CodeSandbox
) -> None:
    # The first refusal is free, the repeat takes the one tool call, the third is
    # refused by the budget before the revision ran: the agent's state has no reason.
    draft_id = queue_banned(conn, "python", ("sorted",))
    llm = llm_answers(*[drafted_answer(SORTED_SOLUTION)] * 3)

    run_round(conn, with_agent(with_drafts(settings, max_tool_calls=1), "graph"), llm)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", False)
    texts = NOTES["sr"] | CHECK_NOTES["sr"]
    assert row["outcome"]["note"] == (
        f"{texts['budget']} {texts['unchecked']} {texts['banned']}"
    )
    assert sandbox.requests == []


def test_a_reference_the_agent_saw_pass_but_the_final_check_refused_is_unverified(
    conn: psycopg.Connection, settings: Settings, sandbox: CodeSandbox
) -> None:
    # The agent's runs do not check the code's length; the final check does.
    draft_id = new_draft(conn)
    llm = FakeLLM(
        [answered(drafted_answer(STUB_SOLUTION)), LLMTimeoutError("drafts.timeout_s")]
    )
    short = settings.model_copy(
        update={
            "submissions": settings.submissions.model_copy(
                update={"max_code_chars": len(STUB_SOLUTION) - 1}
            )
        }
    )

    run_round(conn, with_agent(short, "graph"), llm)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", False)
    texts = NOTES["sr"] | CHECK_NOTES["sr"]
    assert row["outcome"]["note"] == (
        f"{texts['llm_failed']} {texts['unchecked']} {texts['unverified']}"
    )


def test_a_revise_timeout_whose_draft_the_final_check_verifies_says_unchecked(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: CodeSandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The agent saw its reference fail once (a flaky run), the revise call timed out,
    # and the final check passed it: "Proveren", and no wrong solution ever ran.
    def flaky_once(
        settings: object, image: str, request: RunRequest, ready: object = None
    ) -> list[RunResult]:
        results = sandbox(settings, image, request, ready)
        if len(sandbox.requests) == 1:
            results[0] = _ran(request.cases[0].name, "0\n", 5)
        return results

    monkeypatch.setattr(worker, "run_submission", flaky_once)
    draft_id = new_draft(conn)
    llm = FakeLLM(
        [answered(drafted_answer(STUB_SOLUTION)), LLMTimeoutError("drafts.timeout_s")]
    )

    run_round(conn, with_agent(settings, "graph"), llm)

    assert [r.code for r in sandbox.requests] == [STUB_SOLUTION, STUB_SOLUTION]
    # The agent's run failed, so the timed-out call was revise's.
    assert tool_summaries(conn, draft_id)[0] == "2 of 3 passed; small: failed"
    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", True)
    assert row["outcome"]["note"] == (
        f"{NOTES['sr']['llm_failed']} {NOTES['sr']['unchecked']}"
    )


def test_a_reference_that_ran_and_failed_to_the_round_limit_is_unverified(
    conn: psycopg.Connection, settings: Settings, sandbox: CodeSandbox
) -> None:
    draft_id = new_draft(conn, ui_language="en")
    rounds = settings.drafts.max_rounds
    llm = llm_answers(*[drafted_answer(WRONG_SOLUTION)] * (rounds + 1))

    run_round(conn, with_agent(settings, "graph"), llm)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["verified"]) == ("done", False)
    assert row["outcome"]["note"] == CHECK_NOTES["en"]["unverified"]


@pytest.mark.parametrize("ui_language", ["sr", "en"])
def test_the_final_checks_sentence_follows_its_verdict(ui_language: str) -> None:
    texts = CHECK_NOTES[ui_language]

    assert check_sentence(ui_language, verified=True, banned=False) == ""
    assert (
        check_sentence(ui_language, verified=False, banned=False)
        == (texts["unverified"])
    )
    assert check_sentence(ui_language, verified=False, banned=True) == texts["banned"]
    assert with_check_sentence("", texts["banned"]) == texts["banned"]
    assert with_check_sentence("A.", "") == "A."
    assert with_check_sentence("A.", "B.") == "A. B."


def test_every_check_note_exists_in_both_languages() -> None:
    assert CHECK_NOTES["sr"].keys() == CHECK_NOTES["en"].keys()
