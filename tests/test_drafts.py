"""Assignment drafts (FR-90, ticket 097): the queue, the worker's draft round with the
stub agent, the step log and the log lines. The real draft LLM and tools (ticket 098)
around a provider that answers OK and the worker's sandbox call faked (`sandbox`);
the budget, the tools and the final check have tests of their own
(test_draft_tools.py)."""

import datetime
import logging
import threading
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import psycopg
import psycopg.errors
import pytest
from db_helpers import insert_teacher
from pydantic import ValidationError
from sandbox_helpers import REPO_CONFIG
from test_reference_checks import (
    RIGHT_ANSWERS,
    check_row,
    new_assignment,
    queue_submission,
)
from test_runner_version import event_fields
from test_worker import FakeSandbox, _ran

from hintrun import worker
from hintrun.config import Settings, load_settings
from hintrun.drafts import job
from hintrun.drafts.agent import graph_agent
from hintrun.drafts.agents import AGENTS, agent_by_name
from hintrun.drafts.budget import DraftBudget
from hintrun.drafts.contract import (
    Draft,
    DraftAgent,
    DraftBudgetExceeded,
    DraftLost,
    DraftOutcome,
    DraftRequest,
    DraftTools,
    RunReport,
)
from hintrun.drafts.draft_llm import DraftLLM
from hintrun.drafts.job import release_running_drafts
from hintrun.drafts.prompts import LANGUAGE_NOTES
from hintrun.drafts.queue import (
    ABANDONED_REASON,
    REPLACEMENT_CHARACTER,
    ClaimedDraft,
    DraftLease,
    ForbiddenProblem,
    abandon_exhausted_drafts,
    claim_draft,
    fail_draft,
    finish_draft,
    forbidden_names,
    forbidden_problem,
    get_draft,
    queue_draft,
    release_draft,
)
from hintrun.drafts.steps import SUMMARY_MAX_CHARS, DraftStep, StepLog
from hintrun.drafts.stub import (
    STUB_CASES_YAML,
    STUB_SOLUTION,
    STUB_TEXTS,
    stub_agent,
)
from hintrun.fake_llm import FakeLLM
from hintrun.llm import LLMError, LLMProvider, LLMResult, Prompt
from hintrun.results import NUL_SYMBOL
from hintrun.worker import RunnerGuard, claim_and_run_one

LEASE_S = 60
# drafts.step_answer_max_chars of a StepLog a test builds itself.
ANSWER_MAX_CHARS = 100
MAX_ATTEMPTS = 2
OK_MODEL = "ok-model"
TOPIC = "SECRET_TOPIC petlje i zbir parnih brojeva"
TOPIC_MAX_CHARS = 2000


@pytest.fixture
def settings() -> Settings:
    loaded = load_settings(REPO_CONFIG)
    # A round with nothing to do waits this long; tests must not.
    fast = loaded.model_copy(
        update={"worker": loaded.worker.model_copy(update={"poll_interval_s": 0.01})}
    )
    # These tests are about the job: the stub's fixed example, not the graph agent
    # config.toml names, whose several prompts a canned LLM cannot answer.
    return with_agent(fast, "stub")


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
def sandbox(monkeypatch: pytest.MonkeyPatch) -> FakeSandbox:
    """The worker's sandbox call, answering the stub's cases (and the reference check
    tests' small and negative) right. Draft tools go through it too."""
    fake = FakeSandbox({**RIGHT_ANSWERS, "large": _ran("large", "3000000\n", 8)})
    monkeypatch.setattr(worker, "run_submission", fake)
    return fake


class OkLLM:
    """A provider that answers every prompt with OK, at a small call's size."""

    def __init__(self) -> None:
        self.prompts: list[Prompt] = []

    def generate(self, prompt: Prompt) -> LLMResult:
        self.prompts.append(prompt)
        return LLMResult(
            text="OK", input_tokens=120, output_tokens=80, model=OK_MODEL, latency_ms=0
        )


def priced_llm(
    conn: psycopg.Connection, settings: Settings, steps: StepLog, draft_id: int
) -> DraftLLM:
    """The real draft LLM (budget, step, cost) around OkLLM."""
    budget = DraftBudget(conn, draft_id, settings.drafts, settings.llm.budget_timezone)
    return DraftLLM(OkLLM(), steps, budget, settings.llm, lambda text: None)


def teacher(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT id FROM teachers LIMIT 1").fetchone()
    return int(row[0]) if row else insert_teacher(conn)


def new_draft(
    conn: psycopg.Connection, topic: str = TOPIC, ui_language: str = "sr"
) -> int:
    draft_id = queue_draft(
        conn,
        teacher(conn),
        topic,
        language="python",
        ui_language=ui_language,
        topic_max_chars=TOPIC_MAX_CHARS,
        story=False,
        forbidden=(),
    )
    conn.commit()
    return draft_id


def draft_row(conn: psycopg.Connection, draft_id: int) -> dict[str, Any]:
    stored = get_draft(conn, draft_id)
    conn.commit()
    assert stored is not None
    return stored.__dict__


def step_rows(conn: psycopg.Connection, draft_id: int) -> list[dict[str, Any]]:
    cur = conn.execute(
        """
        SELECT step_no, kind, name, started_at, duration_ms, model, input_tokens,
               output_tokens, cost, summary, answer
        FROM draft_steps WHERE draft_id = %s ORDER BY step_no
        """,
        (draft_id,),
    )
    names = [column.name for column in cur.description or []]
    rows = [dict(zip(names, row, strict=True)) for row in cur.fetchall()]
    conn.commit()
    return rows


def claimed(conn: psycopg.Connection) -> ClaimedDraft:
    draft = claim_draft(conn, LEASE_S, MAX_ATTEMPTS)
    conn.commit()
    assert draft is not None
    return draft


def run_round(
    conn: psycopg.Connection,
    settings: Settings,
    draft_llm: LLMProvider | None = None,
    guard: RunnerGuard | None = None,
) -> None:
    claim_and_run_one(
        conn,
        settings,
        guard or RunnerGuard([], ""),
        draft_llm=draft_llm or OkLLM(),
    )


def with_agent(settings: Settings, name: str) -> Settings:
    return settings.model_copy(
        update={"drafts": settings.drafts.model_copy(update={"agent": name})}
    )


@pytest.fixture(autouse=True)
def not_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hand-back marks the process as stopping; each test starts with a fresh one."""
    monkeypatch.setattr(job, "_STOPPING", threading.Event())


@pytest.fixture
def use_agent(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Iterator[Any]:
    """Register a test agent and return settings that pick it."""

    def register(agent: DraftAgent) -> Settings:
        monkeypatch.setitem(AGENTS, "test", agent)
        return with_agent(settings, "test")

    yield register


# --- the contract -------------------------------------------------------------------


def llm_result() -> LLMResult:
    return LLMResult(
        text="OK", input_tokens=1, output_tokens=1, model="fake", latency_ms=0
    )


def test_the_stub_agent_satisfies_the_contract() -> None:
    # mypy checks the assignment: the stub has DraftAgent's shape.
    agent: DraftAgent = stub_agent
    calls: list[str] = []

    class Tools:
        def check_cases(self, cases_yaml: str) -> list[str]:
            calls.append("check_cases")
            return []

        def run_cases(
            self,
            solution: str,
            cases_yaml: str,
            time_limit_ms: int | None = None,
            memory_limit_mb: int | None = None,
        ) -> RunReport:
            calls.append("run_cases")
            return RunReport(cases=[], all_passed=True, problems=[])

    class Llm(FakeLLM):
        def generate(self, prompt: Prompt) -> LLMResult:
            calls.append("generate")
            return super().generate(prompt)

    tools: DraftTools = Tools()
    llm: LLMProvider = Llm([llm_result()])

    outcome = agent(
        DraftRequest(TOPIC, "python", "Python", "stdin", "en", 3, 1000, 64), tools, llm
    )

    assert isinstance(outcome, DraftOutcome)
    assert outcome.draft is not None
    assert outcome.draft.title == STUB_TEXTS["en"][0]
    assert outcome.draft.cases_yaml == STUB_CASES_YAML
    assert outcome.draft.reference_solution == STUB_SOLUTION
    assert calls == ["generate", "check_cases", "run_cases"]


def test_the_stub_asks_for_json_as_the_draft_providers_json_mode_needs() -> None:
    # OpenAI refuses JSON mode for a prompt without the word JSON (code review).
    class Tools:
        def check_cases(self, cases_yaml: str) -> list[str]:
            return []

        def run_cases(
            self,
            solution: str,
            cases_yaml: str,
            time_limit_ms: int | None = None,
            memory_limit_mb: int | None = None,
        ) -> RunReport:
            return RunReport(cases=[], all_passed=True, problems=[])

    llm = FakeLLM([llm_result()])

    stub_agent(
        DraftRequest(TOPIC, "python", "Python", "stdin", "en", 3, 1000, 64),
        Tools(),
        llm,
    )

    assert "JSON" in llm.prompts[0].system + llm.prompts[0].user


def test_a_draft_refuses_extra_or_missing_fields() -> None:
    fields = {
        "title": "Zbir",
        "description_md": "Saberi.",
        "cases_yaml": STUB_CASES_YAML,
        "reference_solution": STUB_SOLUTION,
        "time_limit_ms": 1000,
        "memory_limit_mb": 64,
    }
    assert Draft.model_validate(fields).title == "Zbir"
    with pytest.raises(ValidationError):
        Draft.model_validate({**fields, "verified": True})
    with pytest.raises(ValidationError):
        Draft.model_validate({k: v for k, v in fields.items() if k != "title"})


def test_a_spent_budget_is_an_llm_error() -> None:
    assert issubclass(DraftBudgetExceeded, LLMError)


def test_an_unknown_agent_name_is_refused_with_the_known_ones() -> None:
    assert agent_by_name("stub") is stub_agent
    with pytest.raises(ValueError, match="stub"):
        agent_by_name("graf")


def test_the_configured_agent_is_registered() -> None:
    settings = load_settings(REPO_CONFIG)

    # The real agent since his step 6 runs (ticket 100).
    assert settings.drafts.agent == "graph"
    assert agent_by_name(settings.drafts.agent) is graph_agent


# --- the queue ----------------------------------------------------------------------


def test_queueing_stores_the_request_as_queued(conn: psycopg.Connection) -> None:
    draft_id = new_draft(conn, ui_language="en")

    row = draft_row(conn, draft_id)
    assert (row["topic"], row["language"], row["ui_language"]) == (
        TOPIC,
        "python",
        "en",
    )
    assert (row["status"], row["attempts"], row["verified"]) == ("queued", 0, False)
    assert row["total_cost"] == 0 and row["outcome"] is None


@pytest.mark.parametrize(
    "topic", ["", "  \n ", "x" * (TOPIC_MAX_CHARS + 1), "zbir\x00 brojeva"]
)
def test_a_blank_or_too_long_topic_is_not_queued(
    conn: psycopg.Connection, topic: str
) -> None:
    with pytest.raises(ValueError, match="topic"):
        new_draft(conn, topic)


def test_a_topic_of_the_longest_allowed_length_is_queued(
    conn: psycopg.Connection,
) -> None:
    assert new_draft(conn, "x" * TOPIC_MAX_CHARS) > 0


def test_a_claimed_draft_is_skipped_by_another_claim(conn: psycopg.Connection) -> None:
    new_draft(conn)
    claimed(conn)

    assert claim_draft(conn, LEASE_S, MAX_ATTEMPTS) is None


def test_drafts_are_claimed_oldest_first(conn: psycopg.Connection) -> None:
    first = new_draft(conn)
    new_draft(conn)

    assert claimed(conn).id == first


def test_a_draft_whose_lease_expired_is_claimed_again(
    conn: psycopg.Connection,
) -> None:
    draft_id = new_draft(conn)
    first = claimed(conn)
    conn.execute(
        "UPDATE assignment_drafts SET locked_until = NOW() - interval '1 second'"
    )
    conn.commit()

    again = claimed(conn)

    assert again.id == first.id == draft_id
    assert again.attempts == first.attempts + 1


def test_a_draft_out_of_attempts_fails_abandoned_and_is_logged(
    conn: psycopg.Connection,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)
    conn.execute(
        """UPDATE assignment_drafts SET status = 'running', attempts = %s,
        locked_until = NOW() - interval '1 second'""",
        (settings.drafts.max_attempts,),
    )
    conn.commit()
    caplog.set_level(logging.INFO)

    run_round(conn, settings)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", ABANDONED_REASON)
    assert event_fields(caplog, "draft_abandoned") == {
        "draft_id": draft_id,
        "teacher_id": row["teacher_id"],
        "attempts": settings.drafts.max_attempts,
        "reason": "max_attempts",
    }


def test_abandoning_leaves_drafts_with_attempts_left(conn: psycopg.Connection) -> None:
    new_draft(conn)
    claimed(conn)
    conn.execute(
        "UPDATE assignment_drafts SET locked_until = NOW() - interval '1 second'"
    )
    conn.commit()

    assert abandon_exhausted_drafts(conn, MAX_ATTEMPTS) == []


def test_a_waiting_submission_is_claimed_before_a_draft(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    draft_id = new_draft(conn)  # queued first, so it is older
    submission_id = queue_submission(conn)
    conn.commit()

    run_round(conn, settings)

    status = conn.execute(
        "SELECT status FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert status == ("done",)
    assert draft_row(conn, draft_id)["status"] == "queued"

    run_round(conn, settings)

    assert draft_row(conn, draft_id)["status"] == "done"


def test_a_waiting_reference_check_is_claimed_before_a_draft(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    draft_id = new_draft(conn)
    record = new_assignment(conn)

    run_round(conn, settings)

    row = check_row(conn, record.id)
    assert row is not None and row["status"] == "done"
    assert draft_row(conn, draft_id)["status"] == "queued"


def test_a_submission_arriving_while_a_draft_runs_is_claimed_by_another_thread(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: FakeSandbox,
    db_url: str,
    use_agent: Any,
) -> None:
    draft_id = new_draft(conn)
    seen: list[tuple[str, ...] | None] = []

    def agent_that_lets_a_student_submit(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        other = psycopg.connect(db_url)
        try:
            submission_id = queue_submission(other)
            other.commit()
            thread = threading.Thread(
                target=claim_and_run_one, args=(other, chosen, RunnerGuard([], ""))
            )
            thread.start()
            thread.join()
            seen.append(
                other.execute(
                    "SELECT status FROM submissions WHERE id = %s", (submission_id,)
                ).fetchone()
            )
        finally:
            other.close()
        return DraftOutcome(draft=None, note="")

    chosen = use_agent(agent_that_lets_a_student_submit)

    run_round(conn, chosen)

    assert seen == [("done",)]
    assert draft_row(conn, draft_id)["status"] == "done"


def test_a_second_thread_claims_no_draft_while_max_running_are_in_flight(
    conn: psycopg.Connection, settings: Settings, db_url: str, use_agent: Any
) -> None:
    first = new_draft(conn)
    second = new_draft(conn)
    seen: list[str] = []

    def agent_that_lets_another_thread_try(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        other = psycopg.connect(db_url)
        try:
            thread = threading.Thread(
                target=claim_and_run_one, args=(other, chosen, RunnerGuard([], ""))
            )
            thread.start()
            thread.join()
            seen.append(draft_row(other, second)["status"])
        finally:
            other.close()
        return DraftOutcome(draft=None, note="")

    chosen = use_agent(agent_that_lets_another_thread_try)
    assert chosen.drafts.max_running == 1

    run_round(conn, chosen)

    assert seen == ["queued"]
    assert draft_row(conn, first)["status"] == "done"
    # Once the first has ended, the next round takes the second.
    run_round(conn, with_agent(chosen, "stub"))
    assert draft_row(conn, second)["status"] == "done"


def test_with_two_slots_a_second_thread_claims_the_next_draft(
    conn: psycopg.Connection, settings: Settings, db_url: str, use_agent: Any
) -> None:
    new_draft(conn)
    second = new_draft(conn)
    seen: list[str] = []
    depth = threading.local()

    def agent_that_lets_another_thread_try(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        if getattr(depth, "inner", False):
            return DraftOutcome(draft=None, note="")
        other = psycopg.connect(db_url)
        try:

            def inner_round() -> None:
                depth.inner = True
                run_round(other, chosen)

            thread = threading.Thread(target=inner_round)
            thread.start()
            thread.join()
            seen.append(draft_row(other, second)["status"])
        finally:
            other.close()
        return DraftOutcome(draft=None, note="")

    chosen = use_agent(agent_that_lets_another_thread_try)
    chosen = chosen.model_copy(
        update={"drafts": chosen.drafts.model_copy(update={"max_running": 2})}
    )

    run_round(conn, chosen)

    assert seen == ["done"]


def test_a_thread_with_nothing_to_claim_holds_no_draft_slot(
    conn: psycopg.Connection, settings: Settings
) -> None:
    run_round(conn, settings)

    assert worker.DRAFT_SLOTS.try_take(1)
    worker.DRAFT_SLOTS.give_back()
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


# --- running ------------------------------------------------------------------------


def test_the_stub_agent_draft_is_stored_done_and_verified_by_the_job(
    conn: psycopg.Connection, settings: Settings
) -> None:
    draft_id = new_draft(conn, ui_language="sr")

    run_round(conn, settings)

    row = draft_row(conn, draft_id)
    # The fake sandbox answers the stub's cases right, so the final check passes.
    assert (row["status"], row["verified"], row["error_reason"]) == (
        "done",
        True,
        None,
    )
    title, description, note = STUB_TEXTS["sr"]
    assert row["outcome"] == {
        "draft": {
            "title": title,
            "description_md": description,
            "cases_yaml": STUB_CASES_YAML,
            "reference_solution": STUB_SOLUTION,
            "time_limit_ms": 1000,
            "memory_limit_mb": 64,
        },
        "note": note,
        "prompt_version": "",
    }
    assert row["finished_at"] is not None


def test_every_step_is_stored_in_order_and_the_total_is_their_sum(
    conn: psycopg.Connection, settings: Settings
) -> None:
    draft_id = new_draft(conn)

    run_round(conn, settings)

    steps = step_rows(conn, draft_id)
    assert [(s["step_no"], s["kind"], s["name"]) for s in steps] == [
        (1, "llm", "generate"),
        (2, "tool", "check_cases"),
        (3, "tool", "run_cases"),
        (4, "tool", "final_check"),
    ]
    llm_step = steps[0]
    assert (llm_step["model"], llm_step["input_tokens"], llm_step["output_tokens"]) == (
        OK_MODEL,
        120,
        80,
    )
    assert llm_step["cost"] > 0 and llm_step["summary"] is None
    assert [s["answer"] for s in steps] == ["OK", None, None, None]
    assert [s["summary"] for s in steps[1:]] == [
        "valid, 3 cases",
        "3 of 3 passed",
        "3 of 3 passed",
    ]
    for tool_step in steps[1:]:
        assert tool_step["model"] is None and tool_step["cost"] is None
    for step in steps:
        assert step["started_at"] is not None and step["duration_ms"] >= 0
    assert draft_row(conn, draft_id)["total_cost"] == sum(
        (s["cost"] for s in steps if s["cost"] is not None), Decimal(0)
    )


def test_steps_keep_the_order_the_agent_made_them_in(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    draft_id = new_draft(conn)

    def chatty_agent(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        tools.run_cases("print(1)", "cases: []")
        llm.generate(Prompt(system="s", user="u"))
        llm.generate(Prompt(system="s", user="u"))
        tools.check_cases("cases: []")
        return DraftOutcome(draft=None, note="Nisam uspeo.")

    run_round(conn, use_agent(chatty_agent))

    steps = step_rows(conn, draft_id)
    assert [s["name"] for s in steps] == [
        "run_cases",
        "generate",
        "generate",
        "check_cases",
    ]
    assert [s["step_no"] for s in steps] == [1, 2, 3, 4]
    assert draft_row(conn, draft_id)["total_cost"] == steps[1]["cost"] * 2


def test_an_agent_that_gives_up_ends_done_with_its_note_and_no_draft(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    draft_id = new_draft(conn)

    def giving_up(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        return DraftOutcome(draft=None, note="Tema je preširoka.")

    run_round(conn, use_agent(giving_up))

    row = draft_row(conn, draft_id)
    assert row["status"] == "done"
    assert row["outcome"] == {
        "draft": None,
        "note": "Tema je preširoka.",
        "prompt_version": "",
    }


class GeneratedTextError(Exception):
    pass


def test_an_agent_that_raises_fails_the_draft_with_the_class_name_only(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)

    def raising(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        llm.generate(Prompt(system="s", user="u"))
        raise GeneratedTextError("SECRET_GENERATED print('solution')")

    caplog.set_level(logging.INFO)

    run_round(conn, use_agent(raising))

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "GeneratedTextError")
    assert row["outcome"] is None and row["verified"] is False
    # What it spent before it raised stays counted.
    steps = step_rows(conn, draft_id)
    assert len(steps) == 1 and row["total_cost"] == steps[0]["cost"]
    fields = event_fields(caplog, "draft_finished")
    assert (fields["status"], fields["reason"], fields["steps"]) == (
        "failed",
        "GeneratedTextError",
        1,
    )
    assert "SECRET_GENERATED" not in caplog.text
    assert not [r for r in caplog.records if getattr(r, "event", "") == "job_error"]


def test_a_spent_budget_that_escapes_the_agent_fails_the_draft(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    draft_id = new_draft(conn)

    def over_budget(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        raise DraftBudgetExceeded()

    run_round(conn, use_agent(over_budget))

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "DraftBudgetExceeded")


@pytest.mark.parametrize(
    "outcome",
    [
        DraftOutcome(draft=None, note=None),  # type: ignore[arg-type]
        DraftOutcome(draft={"title": "Zbir"}, note=""),  # type: ignore[arg-type]
    ],
)
def test_an_outcome_with_fields_of_the_wrong_type_fails_the_draft_at_once(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    outcome: DraftOutcome,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)

    def untyped(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        return outcome

    caplog.set_level(logging.INFO)

    run_round(conn, use_agent(untyped))

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "AttributeError")
    assert not [r for r in caplog.records if getattr(r, "event", "") == "job_error"]


def test_each_step_renews_the_lease(
    conn: psycopg.Connection, settings: Settings
) -> None:
    draft_id = new_draft(conn)
    draft = claimed(conn)  # a lease of LEASE_S (60 s)
    lease = DraftLease.of(draft)
    steps = StepLog(conn, lease, 600, ANSWER_MAX_CHARS)

    priced_llm(conn, settings, steps, draft_id).generate(Prompt(system="s", user="u"))

    row = conn.execute(
        "SELECT locked_until - NOW() > interval '500 seconds', locked_until "
        "FROM assignment_drafts WHERE id = %s",
        (draft_id,),
    ).fetchone()
    conn.commit()
    assert row is not None and row[0] is True
    # The run keeps owning it: its next step is its own again.
    assert lease.token == row[1]
    priced_llm(conn, settings, steps, draft_id).generate(Prompt(system="s", user="u"))
    assert draft_row(conn, draft_id)["attempts"] == 1


def test_an_agent_returning_something_else_fails_the_draft(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    draft_id = new_draft(conn)

    def wrong_type(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        return {"draft": None}  # type: ignore[return-value]

    run_round(conn, use_agent(wrong_type))

    assert draft_row(conn, draft_id)["error_reason"] == "TypeError"


def test_the_agent_gets_only_the_topic_languages_and_round_limit(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    new_draft(conn, ui_language="en")
    received: list[DraftRequest] = []

    def recording(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        received.append(request)
        return DraftOutcome(draft=None, note="")

    run_round(conn, use_agent(recording))

    assert received == [
        DraftRequest(
            TOPIC,
            "python",
            "Python",
            "stdin",
            "en",
            max_rounds=settings.drafts.max_rounds,
            # The profile's limits for a new assignment (Python sets none: the
            # sandbox's).
            default_time_limit_ms=settings.sandbox.timeout_s * 1000,
            default_memory_limit_mb=settings.sandbox.memory_mb,
        )
    ]
    # FR-98: no story and no bans, what every draft got before the choices existed.
    assert (received[0].story, received[0].forbidden) == (False, ())


def test_the_agent_gets_the_story_choice_and_the_banned_names(
    conn: psycopg.Connection, use_agent: Any
) -> None:
    queue_draft(
        conn,
        teacher(conn),
        TOPIC,
        language="python",
        ui_language="sr",
        topic_max_chars=TOPIC_MAX_CHARS,
        story=True,
        forbidden=["sorted", "itertools", "os.path"],
    )
    conn.commit()
    received: list[DraftRequest] = []

    run_round(conn, use_agent(recording_agent(received)))

    assert received[0].story is True
    assert received[0].forbidden == ("sorted", "itertools", "os.path")


def test_a_draft_stored_before_the_choices_reads_as_no_story_and_no_bans(
    conn: psycopg.Connection, use_agent: Any
) -> None:
    # A row as ticket 097's columns wrote it: the migration's defaults fill the rest.
    row = conn.execute(
        "INSERT INTO assignment_drafts (teacher_id, topic, language, ui_language) "
        "VALUES (%s, %s, 'python', 'sr') RETURNING id",
        (teacher(conn), TOPIC),
    ).fetchone()
    conn.commit()
    assert row is not None
    received: list[DraftRequest] = []

    run_round(conn, use_agent(recording_agent(received)))

    assert (received[0].story, received[0].forbidden) == (False, ())
    stored = get_draft(conn, int(row[0]))
    assert stored is not None and (stored.story, stored.forbidden) == (False, [])


@pytest.mark.parametrize(
    "bad", ["sorted()", "import os", "os..path", "1max", "x" * 65, "ime učenika"]
)
def test_queueing_refuses_a_banned_name_that_is_not_an_identifier(
    conn: psycopg.Connection, bad: str
) -> None:
    with pytest.raises(ValueError):
        queue_draft(
            conn,
            teacher(conn),
            TOPIC,
            language="python",
            ui_language="sr",
            topic_max_chars=TOPIC_MAX_CHARS,
            story=False,
            forbidden=["sorted", bad],
        )
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM assignment_drafts").fetchone() == (0,)


def test_banned_names_split_on_separators_once_each_in_order() -> None:
    text = "sorted, max\nitertools,,  sorted\r\n\tos.path max,; max;sum"

    assert forbidden_names(text) == ["sorted", "max", "itertools", "os.path", "sum"]
    assert forbidden_names("") == [] and forbidden_names(" ,\n ") == []


def test_a_name_of_64_characters_is_allowed_and_65_is_not() -> None:
    assert forbidden_problem(["a" * 64, "_x.y_2"], 20) is None
    assert forbidden_problem(["a" * 65], 20) == ForbiddenProblem("name", "a" * 65)


def test_more_names_than_the_limit_are_refused() -> None:
    names = [f"f{i}" for i in range(3)]

    assert forbidden_problem(names, 3) is None
    assert forbidden_problem(names, 2) == ForbiddenProblem("too_many")


def recording_agent(received: list[DraftRequest]) -> DraftAgent:
    def recording(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        received.append(request)
        return DraftOutcome(draft=None, note="")

    return recording


def queue_in(conn: psycopg.Connection, language: str) -> int:
    draft_id = queue_draft(
        conn,
        teacher(conn),
        TOPIC,
        language=language,
        ui_language="sr",
        topic_max_chars=TOPIC_MAX_CHARS,
        story=False,
        forbidden=(),
    )
    conn.commit()
    return draft_id


@pytest.mark.parametrize(
    ("language", "label"), [("nasm", "NASM"), ("c", "C"), ("cpp", "C++")]
)
def test_a_draft_in_another_stdin_language_reaches_the_agent_with_its_label(
    conn: psycopg.Connection, use_agent: Any, language: str, label: str
) -> None:
    queue_in(conn, language)
    received: list[DraftRequest] = []

    run_round(conn, use_agent(recording_agent(received)))

    assert [(r.language, r.language_label, r.test_kind) for r in received] == [
        (language, label, "stdin")
    ]


def test_a_flask_draft_reaches_the_agent_as_a_web_request_with_its_limits(
    conn: psycopg.Connection, use_agent: Any
) -> None:
    draft_id = queue_in(conn, "flask")
    received: list[DraftRequest] = []

    run_round(conn, use_agent(recording_agent(received)))

    assert [
        (
            r.language,
            r.language_label,
            r.test_kind,
            r.default_time_limit_ms,
            r.default_memory_limit_mb,
        )
        for r in received
    ] == [("flask", "Flask", "http", 2000, 64)]
    assert draft_row(conn, draft_id)["status"] == "done"


def test_a_flask_draft_without_prompt_notes_fails_unknown_language_not_keyerror(
    conn: psycopg.Connection, use_agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delitem(LANGUAGE_NOTES, "flask", raising=False)
    draft_id = queue_in(conn, "flask")
    received: list[DraftRequest] = []

    run_round(conn, use_agent(recording_agent(received)))

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "unknown_language")
    assert received == []


def test_a_web_profile_no_longer_configured_fails_and_is_never_drafted(
    conn: psycopg.Connection, use_agent: Any
) -> None:
    draft_id = queue_in(conn, "flask")
    received: list[DraftRequest] = []
    settings = use_agent(recording_agent(received))
    languages = {k: v for k, v in settings.languages.items() if k != "flask"}

    run_round(conn, settings.model_copy(update={"languages": languages}))

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "unknown_language")
    assert received == []


def test_a_stdin_language_without_prompt_notes_fails_and_is_never_drafted(
    conn: psycopg.Connection, use_agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A stdin profile added to config.toml before its notes: drafted without them it
    # would come back as a program in another language.
    monkeypatch.delitem(LANGUAGE_NOTES, "nasm")
    draft_id = queue_in(conn, "nasm")
    received: list[DraftRequest] = []

    run_round(conn, use_agent(recording_agent(received)))

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "unknown_language")
    assert received == []


def test_a_language_with_no_profile_fails_and_is_never_drafted(
    conn: psycopg.Connection, use_agent: Any
) -> None:
    draft_id = queue_in(conn, "nasm")
    received: list[DraftRequest] = []
    settings = use_agent(recording_agent(received))
    languages = {k: v for k, v in settings.languages.items() if k != "nasm"}

    run_round(conn, settings.model_copy(update={"languages": languages}))

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("failed", "unknown_language")
    assert received == []


def test_a_nul_in_generated_text_is_stored_as_the_nul_symbol(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    draft_id = new_draft(conn)

    def nul_writer(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        draft = Draft(
            title="a\x00b",
            description_md="",
            cases_yaml="",
            reference_solution="print('\x00')",
            time_limit_ms=1000,
            memory_limit_mb=64,
        )
        return DraftOutcome(draft=draft, note="\x00")

    run_round(conn, use_agent(nul_writer))

    row = draft_row(conn, draft_id)
    assert row["status"] == "done"
    assert row["outcome"]["draft"]["title"] == f"a{NUL_SYMBOL}b"
    # Then the final check's sentence: an empty test file verifies nothing (126).
    assert row["outcome"]["note"].startswith(f"{NUL_SYMBOL} ")


def test_a_run_that_lost_its_draft_stores_its_paid_step_then_stops(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)
    after_loss: list[str] = []

    def agent_whose_lease_is_taken(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        llm.generate(Prompt(system="s", user="u"))
        # Another run re-claimed the draft after this one's lease ran out.
        conn.execute(
            "UPDATE assignment_drafts SET attempts = attempts + 1 WHERE id = %s",
            (draft_id,),
        )
        conn.commit()
        try:
            llm.generate(Prompt(system="s", user="u"))
        except Exception:  # noqa: BLE001 - an agent that catches broadly
            after_loss.append("swallowed")
        after_loss.append("went on")
        return DraftOutcome(draft=None, note="")

    caplog.set_level(logging.INFO)

    run_round(conn, use_agent(agent_whose_lease_is_taken))

    assert after_loss == []  # DraftLost passed through `except Exception`
    row = draft_row(conn, draft_id)
    assert (row["status"], row["outcome"]) == ("running", None)
    steps = step_rows(conn, draft_id)
    # The call after the loss was paid for: stored, and counted in the total.
    assert [s["name"] for s in steps] == ["generate", "generate"]
    assert row["total_cost"] == steps[0]["cost"] + steps[1]["cost"]
    assert event_fields(caplog, "draft_discarded")["reason"] == "lease_lost"
    assert not [
        r for r in caplog.records if getattr(r, "event", "") == "draft_finished"
    ]


def test_an_outcome_after_a_lost_lease_is_discarded(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)

    def agent_whose_lease_is_taken(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        conn.execute(
            "UPDATE assignment_drafts SET attempts = attempts + 1 WHERE id = %s",
            (draft_id,),
        )
        conn.commit()
        return DraftOutcome(draft=None, note="")

    caplog.set_level(logging.INFO)

    run_round(conn, use_agent(agent_whose_lease_is_taken))

    assert draft_row(conn, draft_id)["status"] == "running"
    assert event_fields(caplog, "draft_discarded")["draft_id"] == draft_id


def test_steps_of_an_earlier_attempt_stay_and_numbering_goes_on(
    conn: psycopg.Connection, settings: Settings
) -> None:
    draft_id = new_draft(conn)
    first = claimed(conn)
    first_steps = StepLog(conn, DraftLease.of(first), LEASE_S, ANSWER_MAX_CHARS)
    priced_llm(conn, settings, first_steps, first.id).generate(
        Prompt(system="s", user="u")
    )
    conn.execute(
        "UPDATE assignment_drafts SET locked_until = NOW() - interval '1 second'"
    )
    conn.commit()

    run_round(conn, settings)

    steps = step_rows(conn, draft_id)
    assert [s["step_no"] for s in steps] == [1, 2, 3, 4, 5]
    row = draft_row(conn, draft_id)
    assert (row["status"], row["attempts"]) == ("done", 2)
    assert row["total_cost"] == sum(
        (s["cost"] for s in steps if s["cost"] is not None), Decimal(0)
    )


def test_a_long_summary_is_cut_to_what_the_schema_holds(
    conn: psycopg.Connection,
) -> None:
    draft_id = new_draft(conn)
    draft = claimed(conn)
    StepLog(conn, DraftLease.of(draft), LEASE_S, ANSWER_MAX_CHARS).record(
        DraftStep(
            kind="tool",
            name="run_cases",
            started_at=draft_row(conn, draft_id)["created_at"],
            duration_ms=5,
            summary="x" * (SUMMARY_MAX_CHARS + 50),
        )
    )

    assert len(step_rows(conn, draft_id)[0]["summary"]) == SUMMARY_MAX_CHARS


def test_an_outcome_the_database_cannot_store_fails_the_draft_at_once(
    conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)
    # As if the cleaning missed something: jsonb refuses a lone surrogate.
    monkeypatch.setattr(
        job, "outcome_as_json", lambda outcome: {"draft": None, "note": "\ud800"}
    )
    caplog.set_level(logging.INFO)

    run_round(conn, settings)

    row = draft_row(conn, draft_id)
    assert row["status"] == "failed"
    assert issubclass(getattr(psycopg.errors, row["error_reason"]), psycopg.DataError)
    assert event_fields(caplog, "draft_finished")["status"] == "failed"
    assert not [r for r in caplog.records if getattr(r, "event", "") == "job_error"]


def test_a_lone_surrogate_in_generated_text_is_stored_as_the_replacement_character(
    conn: psycopg.Connection, settings: Settings, use_agent: Any
) -> None:
    draft_id = new_draft(conn)

    def surrogate_writer(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        return DraftOutcome(draft=None, note="a\ud800b")

    run_round(conn, use_agent(surrogate_writer))

    row = draft_row(conn, draft_id)
    assert row["status"] == "done"
    assert row["outcome"]["note"] == f"a{REPLACEMENT_CHARACTER}b"


def test_a_handed_back_lease_never_owns_the_draft_again(
    conn: psycopg.Connection,
) -> None:
    draft_id = new_draft(conn)
    old = DraftLease.of(claimed(conn))
    assert release_draft(conn, old)
    conn.commit()
    row = draft_row(conn, draft_id)
    assert (row["status"], row["attempts"]) == ("queued", 0)

    new = DraftLease.of(claimed(conn))

    assert new.attempts == old.attempts  # the attempt was given back
    assert finish_draft(conn, old, {"draft": None, "note": ""}, verified=False) is None
    assert fail_draft(conn, old, "ValueError") is None
    assert not release_draft(conn, old)
    conn.commit()
    with pytest.raises(DraftLost):
        StepLog(conn, old, LEASE_S, ANSWER_MAX_CHARS).record(
            DraftStep(
                kind="tool",
                name="run_cases",
                started_at=row["created_at"],
                duration_ms=1,
                summary="late",
            )
        )
    ended = finish_draft(conn, new, {"draft": None, "note": ""}, verified=False)
    conn.commit()
    assert ended is not None and ended.steps == 1  # the late step was still stored
    assert draft_row(conn, draft_id)["status"] == "done"


def test_a_stop_hands_a_running_draft_back_and_its_run_ends(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    db_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)
    seen: dict[str, Any] = {}

    def agent_during_a_stop(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        llm.generate(Prompt(system="s", user="u"))
        seen["released"] = release_running_drafts(lambda: psycopg.connect(db_url))
        other = psycopg.connect(db_url)
        try:
            row = draft_row(other, draft_id)
            seen["after_stop"] = (row["status"], row["attempts"])
            # The restarted worker claims it again, with the same attempts number.
            seen["new"] = DraftLease.of(claimed(other))
        finally:
            other.close()
        llm.generate(Prompt(system="s", user="u"))
        seen["went_on"] = True
        return DraftOutcome(draft=None, note="")

    caplog.set_level(logging.INFO)

    run_round(conn, use_agent(agent_during_a_stop))

    assert seen["released"] == 1
    assert seen["after_stop"] == ("queued", 0)
    assert "went_on" not in seen
    assert event_fields(caplog, "draft_released") == {
        "draft_id": draft_id,
        "attempts": 1,
        "reason": "worker_stopping",
    }
    row = draft_row(conn, draft_id)
    # Still the new claim's: the old run stored no outcome.
    assert (row["status"], row["attempts"], row["outcome"]) == ("running", 1, None)
    assert (
        finish_draft(conn, seen["new"], {"draft": None, "note": ""}, verified=False)
        is not None
    )
    conn.commit()
    # Nothing is left to hand back once the run has ended; no connection is opened.
    assert release_running_drafts(refuse_to_connect) == 0


def refuse_to_connect() -> psycopg.Connection:
    raise AssertionError("connected with nothing to hand back")


def test_a_draft_claimed_during_a_stop_is_handed_back_by_its_own_run(
    conn: psycopg.Connection,
    settings: Settings,
    use_agent: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)
    called: list[str] = []

    def agent(
        request: DraftRequest, tools: DraftTools, llm: LLMProvider
    ) -> DraftOutcome:
        called.append("agent")
        return DraftOutcome(draft=None, note="")

    # The stop's snapshot came before this run registered its draft.
    assert release_running_drafts(refuse_to_connect) == 0
    caplog.set_level(logging.INFO)

    run_round(conn, use_agent(agent))

    assert called == []
    row = draft_row(conn, draft_id)
    assert (row["status"], row["attempts"]) == ("queued", 0)
    assert event_fields(caplog, "draft_released")["draft_id"] == draft_id


def held_lease(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> DraftLease:
    """A claimed draft registered as running in this process, as run_draft does."""
    lease = DraftLease.of(claimed(conn))
    monkeypatch.setitem(job._LEASES, lease.draft_id, lease)
    return lease


def test_a_busy_draft_is_left_to_its_lease_and_the_others_are_handed_back(
    conn: psycopg.Connection,
    db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    busy_id = new_draft(conn)
    free_id = new_draft(conn)
    busy = held_lease(conn, monkeypatch)
    held_lease(conn, monkeypatch)
    monkeypatch.setattr(job, "RELEASE_WAIT_S", 0.01)
    caplog.set_level(logging.INFO)

    with busy.lock:  # its run is in the middle of a write
        released = release_running_drafts(lambda: psycopg.connect(db_url))

    assert released == 1
    assert draft_row(conn, busy_id)["status"] == "running"
    assert draft_row(conn, free_id)["status"] == "queued"
    assert event_fields(caplog, "draft_release_failed") == {
        "draft_id": busy_id,
        "attempts": 1,
        "reason": "busy",
    }


def test_a_second_hand_back_during_one_returns_at_once(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    new_draft(conn)
    held_lease(conn, monkeypatch)

    with job._RELEASING:  # a hand-back in progress on this thread
        assert release_running_drafts(refuse_to_connect) == 0


def test_a_draft_its_run_already_ended_is_not_reported_as_handed_back(
    conn: psycopg.Connection,
    db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)
    lease = held_lease(conn, monkeypatch)
    finish_draft(conn, lease, {"draft": None, "note": ""}, verified=False)
    conn.commit()
    caplog.set_level(logging.INFO)

    assert release_running_drafts(lambda: psycopg.connect(db_url)) == 0

    assert draft_row(conn, draft_id)["status"] == "done"
    assert event_fields(caplog, "draft_not_released")["reason"] == "not_owned"


def test_a_step_with_a_bad_value_leaves_no_transaction_open(
    conn: psycopg.Connection,
) -> None:
    draft_id = new_draft(conn)
    steps = StepLog(conn, DraftLease.of(claimed(conn)), LEASE_S, ANSWER_MAX_CHARS)

    with pytest.raises(TypeError):
        steps.record(
            DraftStep(
                kind="tool",
                name=None,  # type: ignore[arg-type]
                started_at=draft_row(conn, draft_id)["created_at"],
                duration_ms=1,
                summary="x",
            )
        )

    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_stopping_the_worker_hands_its_drafts_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def release(connect: Any) -> int:
        calls.append("drafts")
        return 0

    monkeypatch.setattr(worker, "STOPPING", threading.Event())
    monkeypatch.setattr(worker, "remove_ready_containers", lambda: 2)
    monkeypatch.setattr(worker, "release_running_drafts", release)

    assert worker.stop_job_threads() == 2
    assert calls == ["drafts"]


def test_a_failed_hand_back_does_not_stop_the_stop(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def unreachable(connect: Any) -> int:
        raise psycopg.OperationalError("no database")

    monkeypatch.setattr(worker, "STOPPING", threading.Event())
    monkeypatch.setattr(worker, "remove_ready_containers", lambda: 0)
    monkeypatch.setattr(worker, "release_running_drafts", unreachable)
    caplog.set_level(logging.INFO)

    assert worker.stop_job_threads() == 0
    assert event_fields(caplog, "draft_release_failed") == {
        "reason": "OperationalError"
    }


class ToolsThatCannotRecord:
    """Records a step the schema refuses, as a broken tool of ticket 098 might."""

    def __init__(self, steps: StepLog) -> None:
        self._steps = steps

    def check_cases(self, cases_yaml: str) -> list[str]:
        self._steps.record(
            DraftStep(
                kind="tool",
                name="check_cases",
                started_at=datetime.datetime.now(datetime.UTC),
                duration_ms=-1,
                summary="x",
            )
        )
        return []

    def run_cases(
        self,
        solution: str,
        cases_yaml: str,
        time_limit_ms: int | None = None,
        memory_limit_mb: int | None = None,
    ) -> RunReport:
        raise AssertionError("not called")


def test_a_database_error_recording_a_step_leaves_the_draft_to_run_again(
    conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    draft_id = new_draft(conn)
    monkeypatch.setattr(
        job,
        "tools_and_llm",
        lambda settings, profile, runner, budget, provider, steps: (
            ToolsThatCannotRecord(steps),
            priced_llm(conn, settings, steps, draft_id),
        ),
    )
    caplog.set_level(logging.INFO)

    run_round(conn, settings)

    row = draft_row(conn, draft_id)
    assert (row["status"], row["error_reason"]) == ("running", None)
    assert event_fields(caplog, "job_error")["draft_id"] == draft_id
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


# --- the log ------------------------------------------------------------------------


def test_claim_and_finish_are_logged_with_ids_counts_and_cost_only(
    conn: psycopg.Connection, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    draft_id = new_draft(conn)
    caplog.set_level(logging.INFO)

    run_round(conn, settings)

    row = draft_row(conn, draft_id)
    claimed_fields = event_fields(caplog, "draft_claimed")
    assert claimed_fields["draft_id"] == draft_id
    assert claimed_fields["teacher_id"] == row["teacher_id"]
    assert claimed_fields["attempts"] == 1
    assert "queue_wait_ms" in claimed_fields
    finished = event_fields(caplog, "draft_finished")
    assert finished["draft_id"] == draft_id
    assert finished["teacher_id"] == row["teacher_id"]
    assert (finished["status"], finished["steps"], finished["verified"]) == (
        "done",
        4,
        True,
    )
    assert Decimal(finished["cost"]) == row["total_cost"]
    assert finished["duration_ms"] >= 0
    assert "reason" not in finished
    assert not [r for r in caplog.records if getattr(r, "dropped", None)]
    for secret in ("SECRET_TOPIC", STUB_TEXTS["sr"][0], "map(int"):
        assert secret not in caplog.text


# --- config -------------------------------------------------------------------------


@pytest.mark.parametrize("threads_left", [0, 1, 2])
def test_drafts_a_check_and_an_ai_run_may_not_take_every_job_thread(
    threads_left: int,
) -> None:
    data = load_settings(REPO_CONFIG).model_dump()
    # With the check slot's and the AI run slot's threads (FR-115), no thread (or less
    # than none) is left.
    data["drafts"]["max_running"] = data["worker"]["concurrency"] - threads_left

    with pytest.raises(ValidationError, match="max_running"):
        Settings.model_validate(data)


def test_a_draft_lease_shorter_than_the_longest_step_is_refused() -> None:
    data = load_settings(REPO_CONFIG).model_dump()
    longest = max(data["drafts"]["timeout_s"], data["worker"]["job_timeout_s"])
    data["drafts"]["lease_s"] = longest + data["worker"]["lease_margin_s"] - 1

    with pytest.raises(ValidationError, match="lease_s"):
        Settings.model_validate(data)

    data["drafts"]["lease_s"] += 1
    assert Settings.model_validate(data).drafts.lease_s == data["drafts"]["lease_s"]


def test_a_draft_timeout_the_lease_does_not_cover_is_refused() -> None:
    data = load_settings(REPO_CONFIG).model_dump()
    data["worker"]["job_timeout_s"] = 1
    data["drafts"]["timeout_s"] = data["drafts"]["lease_s"]

    with pytest.raises(ValidationError, match=r"drafts\.timeout_s"):
        Settings.model_validate(data)


def test_draft_lost_passes_through_except_exception() -> None:
    assert not issubclass(DraftLost, Exception)
    assert issubclass(DraftLost, BaseException)


def test_drafts_leaving_a_thread_for_submissions_are_allowed() -> None:
    data = load_settings(REPO_CONFIG).model_dump()
    # One thread each for a check and an AI run, and one for submissions.
    data["drafts"]["max_running"] = data["worker"]["concurrency"] - 3

    assert Settings.model_validate(data).drafts.max_running > 0
