"""Assignment AI runs (FR-115, ticket 174): the queue, the worker job kind, the budget
and the log. No real action exists yet (175, 178, 179): the tests register their own."""

import logging
import threading
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import psycopg
import psycopg.errors
import pytest
from fresh_db import DOWN_MARKER, MIGRATIONS_DIR, read_up_sql
from pydantic import ValidationError
from sandbox_helpers import REPO_CONFIG
from test_reference_checks import (
    REFERENCE,
    RIGHT_ANSWERS,
    check_row,
    new_assignment,
    queue_submission,
)
from test_runner_version import (
    IMAGE_HASH,
    GuardWithFakeCheck,
    event_fields,
    rejecting_sandbox,
)
from test_worker import TEST_FILE, FakeSandbox

from hintrun import worker
from hintrun.assignment_ai import job
from hintrun.assignment_ai import tools as tools_module
from hintrun.assignment_ai.actions import ACTIONS, AiAction
from hintrun.assignment_ai.budget import assignment_ai_spending
from hintrun.assignment_ai.job import release_running_ai_runs
from hintrun.assignment_ai.queue import (
    AiRunLease,
    AiRunRefused,
    StoredAiRun,
    claim_ai_run,
    get_ai_run,
    queue_ai_run,
)
from hintrun.assignment_ai.tools import ActionTools, RunRefusedError
from hintrun.config import Settings, draft_llm_config, load_settings
from hintrun.drafts.budget import draft_spending_this_month
from hintrun.drafts.pages import drafts_off_reason
from hintrun.drafts.queue import queue_draft
from hintrun.drafts.tools import parse_cases
from hintrun.fake_llm import FakeLLM
from hintrun.llm import LLMError, LLMProvider, LLMResult, Prompt, compute_cost
from hintrun.results import NUL_SYMBOL
from hintrun.sandbox import RunnerMismatch
from hintrun.worker import RunnerGuard, claim_and_run_one

MIGRATION = MIGRATIONS_DIR / "20261222120000_add_assignment_ai_runs.sql"
LEASE_S = 60
PROMPT_VERSION = "test-v1"
MODEL = "fake-model"
# Never in a log line: the request, a prompt, code or a result.
SECRET = "SECRET_TEXT_of_the_assignment"


@pytest.fixture
def settings() -> Settings:
    loaded = load_settings(REPO_CONFIG)
    fast = loaded.model_copy(
        update={"worker": loaded.worker.model_copy(update={"poll_interval_s": 0.01})}
    )
    # A draft claimed by one of these rounds gets the stub agent, not the graph one.
    return with_drafts(fast, agent="stub")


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
    fake = FakeSandbox(dict(RIGHT_ANSWERS))
    monkeypatch.setattr(worker, "run_submission", fake)
    return fake


@pytest.fixture(autouse=True)
def not_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hand-back marks the process as stopping; each test starts with a fresh one."""
    monkeypatch.setattr(job, "_STOPPING", threading.Event())


@pytest.fixture
def register(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Register a test action as `tests`."""

    def add(run: Any) -> None:
        monkeypatch.setitem(ACTIONS, "tests", AiAction(run, PROMPT_VERSION))

    return add


def with_drafts(settings: Settings, **changes: Any) -> Settings:
    drafts = settings.drafts.model_copy(update=changes)
    return settings.model_copy(update={"drafts": drafts})


def with_ai(settings: Settings, **changes: Any) -> Settings:
    ai = settings.assignment_ai.model_copy(update=changes)
    return settings.model_copy(update={"assignment_ai": ai})


def teacher_of(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT id FROM teachers LIMIT 1").fetchone()
    assert row is not None
    return int(row[0])


def new_run(
    conn: psycopg.Connection,
    settings: Settings,
    assignment_id: int | None = None,
    action: Any = "tests",
) -> int:
    if assignment_id is None:
        assignment_id = new_assignment_without_check(conn)
    run_id = queue_ai_run(
        conn,
        assignment_id,
        teacher_of(conn),
        action,
        {"description": SECRET, "language": "python"},
        settings=settings,
    )
    conn.commit()
    return run_id


def new_assignment_without_check(conn: psycopg.Connection) -> int:
    """An assignment whose reference check (queued with it) is gone, so a worker round
    has no check to claim before an AI run."""
    record = new_assignment(conn)
    conn.execute("DELETE FROM reference_checks")
    conn.commit()
    return record.id


def run_of(conn: psycopg.Connection, run_id: int) -> StoredAiRun:
    stored = get_ai_run(conn, run_id)
    conn.commit()
    assert stored is not None
    return stored


def refusal(conn: psycopg.Connection, settings: Settings, assignment_id: int) -> str:
    with pytest.raises(AiRunRefused) as refused:
        new_run(conn, settings, assignment_id)
    conn.rollback()
    return refused.value.reason


def set_cost(conn: psycopg.Connection, run_id: int, cost: str) -> None:
    conn.execute(
        "UPDATE assignment_ai_runs SET cost = %s, status = 'done', result = '{}', "
        "finished_at = NOW() WHERE id = %s",
        (Decimal(cost), run_id),
    )
    conn.commit()


def priced(input_tokens: int, output_tokens: int = 0) -> LLMResult:
    return LLMResult(
        text=SECRET,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        model=MODEL,
        latency_ms=1,
    )


def run_round(
    conn: psycopg.Connection,
    settings: Settings,
    llm: LLMProvider | None = None,
    guard: RunnerGuard | None = None,
) -> None:
    claim_and_run_one(
        conn,
        settings,
        guard or RunnerGuard([], ""),
        draft_llm=llm if llm is not None else FakeLLM([]),
    )


def claimed_lease(conn: psycopg.Connection) -> AiRunLease:
    run = claim_ai_run(conn, LEASE_S, 2)
    conn.commit()
    assert run is not None
    return AiRunLease.of(run)


def returns_ok(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
    return {"ok": True}


# --- the queue ----------------------------------------------------------------------


def test_queueing_stores_the_run_with_its_request_as_queued(
    conn: psycopg.Connection, settings: Settings
) -> None:
    record = new_assignment(conn)
    run_id = queue_ai_run(
        conn,
        record.id,
        teacher_of(conn),
        "clarity",
        {"description": "a\x00b", "cases": ["x"]},
        settings=settings,
    )
    conn.commit()

    run = run_of(conn, run_id)
    assert (run.assignment_id, run.action, run.status, run.attempts) == (
        record.id,
        "clarity",
        "queued",
        0,
    )
    # jsonb cannot hold a NUL; it is stored as its symbol, as in program output.
    assert run.request == {"description": f"a{NUL_SYMBOL}b", "cases": ["x"]}
    assert (run.input_tokens, run.output_tokens, run.cost) == (0, 0, Decimal(0))


@pytest.mark.parametrize(
    "change",
    [{"monthly_cost_cap": Decimal(0)}, {"provider": ""}],
    ids=["no_budget", "no_provider"],
)
def test_a_run_is_refused_while_drafts_are_off(
    conn: psycopg.Connection, settings: Settings, change: dict[str, Any]
) -> None:
    record = new_assignment(conn)
    if "provider" in change:
        off = settings.model_copy(
            update={"llm": settings.llm.model_copy(update=change)}
        )
    else:
        off = with_drafts(settings, **change)

    assert refusal(conn, off, record.id) == "drafts_off"


def test_a_run_is_refused_while_one_of_the_same_action_is_queued_or_running(
    conn: psycopg.Connection, settings: Settings
) -> None:
    record = new_assignment(conn)
    first = new_run(conn, settings, record.id)

    assert refusal(conn, settings, record.id) == "busy"
    # Another action, or the same one on another assignment, is not held up.
    assert new_run(conn, settings, record.id, action="clarity") > first
    assert new_run(conn, settings) > first

    claimed_lease(conn)  # the oldest: the first run, now running
    assert run_of(conn, first).status == "running"
    assert refusal(conn, settings, record.id) == "busy"

    set_cost(conn, first, "0")  # done
    assert new_run(conn, settings, record.id) > first


def test_a_run_is_refused_once_the_assignment_spent_its_max_cost(
    conn: psycopg.Connection, settings: Settings
) -> None:
    record = new_assignment(conn)
    run_id = new_run(conn, settings, record.id)
    max_cost = settings.assignment_ai.max_cost
    assert max_cost == Decimal("0.05")  # the default, config.toml
    set_cost(conn, run_id, str(max_cost - Decimal("0.0000001")))

    # Just below: allowed (another action, as the first is done anyway).
    second = new_run(conn, settings, record.id, action="clarity")
    set_cost(conn, second, "0.0000001")

    assert refusal(conn, settings, record.id) == "assignment_budget"
    # Every run of the assignment counts, and only its own.
    assert new_run(conn, settings) > second


def test_a_run_is_refused_once_the_months_draft_budget_is_spent(
    conn: psycopg.Connection, settings: Settings
) -> None:
    record = new_assignment(conn)
    run_id = new_run(conn, settings, record.id)
    set_cost(conn, run_id, "0.01")
    capped = with_drafts(settings, monthly_cost_cap=Decimal("0.01"))

    assert refusal(conn, capped, new_assignment(conn).id) == "monthly_budget"


def test_an_unknown_action_or_assignment_is_not_queued(
    conn: psycopg.Connection, settings: Settings
) -> None:
    record = new_assignment(conn)
    with pytest.raises(ValueError, match="unknown AI action"):
        new_run(conn, settings, record.id, action="rewrite")
    conn.rollback()
    with pytest.raises(LookupError):
        new_run(conn, settings, record.id + 1000)


# --- spending -----------------------------------------------------------------------


def test_an_assignments_spending_counts_every_run_and_never_goes_below_zero(
    conn: psycopg.Connection, settings: Settings
) -> None:
    record = new_assignment(conn)
    max_cost = settings.assignment_ai.max_cost
    assert assignment_ai_spending(conn, record.id, max_cost).remaining == max_cost

    set_cost(conn, new_run(conn, settings, record.id), "0.02")
    set_cost(conn, new_run(conn, settings, record.id), "0.01")
    other = new_assignment(conn)
    set_cost(conn, new_run(conn, settings, other.id), "0.04")

    spending = assignment_ai_spending(conn, record.id, max_cost)
    assert (spending.spent, spending.remaining) == (Decimal("0.03"), Decimal("0.02"))
    assert not spending.exhausted
    set_cost(conn, new_run(conn, settings, record.id), "0.04")
    spending = assignment_ai_spending(conn, record.id, max_cost)
    assert (spending.remaining, spending.exhausted) == (Decimal(0), True)


def test_the_months_draft_spending_counts_ai_runs_ended_this_month_or_running(
    conn: psycopg.Connection, settings: Settings
) -> None:
    tz = settings.llm.budget_timezone
    set_cost(conn, new_run(conn, settings), "0.25")
    last_month = new_run(conn, settings)
    set_cost(conn, last_month, "1.5")
    # Still running: counts now, whenever it was queued.
    running = new_run(conn, settings)
    conn.execute(
        "UPDATE assignment_ai_runs SET cost = 0.125, status = 'running' WHERE id = %s",
        (running,),
    )
    # Computed by the database in the school's timezone, so it holds at any hour. A
    # run counts in the month it ended.
    month_start = "date_trunc('month', NOW() AT TIME ZONE %s) AT TIME ZONE %s"
    conn.execute(
        f"UPDATE assignment_ai_runs SET created_at = {month_start} - interval '1 day', "  # noqa: S608 - constants only
        f"finished_at = {month_start} - interval '1 second' WHERE id = %s",
        (tz, tz, tz, tz, last_month),
    )
    conn.execute(
        f"UPDATE assignment_ai_runs SET created_at = {month_start} - interval '1 day' "  # noqa: S608 - constants only
        "WHERE id = %s",
        (tz, tz, running),
    )
    conn.commit()

    assert draft_spending_this_month(conn, tz) == Decimal("0.375")
    # The draft pages see the same: AI runs can spend the drafts' month.
    capped = with_drafts(settings, monthly_cost_cap=Decimal("0.375"))
    assert drafts_off_reason(conn, capped) == "spent"


# --- the worker ---------------------------------------------------------------------


def test_a_waiting_submission_is_claimed_before_an_ai_run(
    conn: psycopg.Connection, settings: Settings, register: Any
) -> None:
    register(returns_ok)
    run_id = new_run(conn, settings)  # queued first, so it is older
    submission_id = queue_submission(conn)
    conn.commit()

    run_round(conn, settings)

    status = conn.execute(
        "SELECT status FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert status == ("done",)
    assert run_of(conn, run_id).status == "queued"

    run_round(conn, settings)

    assert run_of(conn, run_id).status == "done"


def test_a_waiting_reference_check_is_claimed_before_an_ai_run(
    conn: psycopg.Connection, settings: Settings, register: Any
) -> None:
    register(returns_ok)
    run_id = new_run(conn, settings)
    record = new_assignment(conn)  # queues its check

    run_round(conn, settings)

    row = check_row(conn, record.id)
    assert row is not None and row["status"] == "done"
    assert run_of(conn, run_id).status == "queued"


def test_an_ai_run_is_claimed_before_a_draft(
    conn: psycopg.Connection, settings: Settings, register: Any
) -> None:
    register(returns_ok)
    assignment_id = new_assignment_without_check(conn)
    draft_id = queue_draft(
        conn,
        teacher_of(conn),
        "petlje",
        language="python",
        ui_language="sr",
        topic_max_chars=100,
        story=False,
        forbidden=(),
    )
    conn.commit()
    run_id = new_run(conn, settings, assignment_id)  # queued after the draft

    run_round(conn, settings)

    assert run_of(conn, run_id).status == "done"
    draft = conn.execute(
        "SELECT status FROM assignment_drafts WHERE id = %s", (draft_id,)
    ).fetchone()
    assert draft == ("queued",)


def test_one_ai_run_at_a_time_and_another_thread_takes_a_submission(
    conn: psycopg.Connection, settings: Settings, register: Any, db_url: str
) -> None:
    first = new_run(conn, settings)
    second = new_run(conn, settings)
    seen: list[tuple[str, str]] = []

    def action_that_lets_another_thread_try(
        request: dict[str, Any], tools: ActionTools
    ) -> dict[str, Any]:
        other = psycopg.connect(db_url)
        try:
            submission_id = queue_submission(other)
            other.commit()
            for _ in range(2):  # the submission, then nothing: no second AI run
                thread = threading.Thread(
                    target=claim_and_run_one,
                    args=(other, settings, RunnerGuard([], "")),
                )
                thread.start()
                thread.join()
            row = other.execute(
                "SELECT status FROM submissions WHERE id = %s", (submission_id,)
            ).fetchone()
            assert row is not None
            seen.append((row[0], run_of(other, second).status))
        finally:
            other.close()
        return {}

    register(action_that_lets_another_thread_try)

    run_round(conn, settings)

    assert seen == [("done", "queued")]
    assert run_of(conn, first).status == "done"


def test_an_ai_run_whose_lease_expired_is_claimed_again_up_to_max_attempts(
    conn: psycopg.Connection, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    run_id = new_run(conn, settings)
    max_attempts = settings.assignment_ai.max_attempts
    assert max_attempts == 2  # the default, config.toml
    for attempt in range(1, max_attempts + 1):
        run = claim_ai_run(conn, -1, max_attempts)  # a lease already over
        conn.commit()
        assert run is not None and run.attempts == attempt
    assert claim_ai_run(conn, LEASE_S, max_attempts) is None
    # What its attempts paid for before they lost their leases.
    conn.execute(
        "UPDATE assignment_ai_runs SET input_tokens = 300, output_tokens = 40, "
        "cost = 0.0001840 WHERE id = %s",
        (run_id,),
    )
    conn.commit()
    caplog.set_level(logging.INFO)

    run_round(conn, settings)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "abandoned")
    assert event_fields(caplog, "ai_run_abandoned") == {
        "run_id": run_id,
        "assignment_id": stored.assignment_id,
        "teacher_id": stored.teacher_id,
        "action": "tests",
        "attempts": 2,
        "input_tokens": 300,
        "output_tokens": 40,
        "cost": "0.0001840",
        "currency": "USD",
        "reason": "max_attempts",
    }
    assert not [r for r in caplog.records if getattr(r, "dropped", None)]


def test_a_run_that_lost_its_lease_adds_its_paid_call_then_stops(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    db_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = new_run(conn, settings)
    seen: dict[str, Any] = {}

    def action_overtaken(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        other = psycopg.connect(db_url)
        try:
            other.execute(
                "UPDATE assignment_ai_runs SET locked_until = NOW() - interval '1 s'"
            )
            other.commit()
            seen["new"] = claimed_lease(other)
        finally:
            other.close()
        try:
            tools.llm.generate(Prompt(system="s", user="u"))
        except Exception:  # noqa: BLE001 - what an action may do: it cannot catch this
            seen["caught"] = True
        seen["went_on"] = True
        return {}

    register(action_overtaken)
    caplog.set_level(logging.INFO)

    run_round(conn, settings, FakeLLM([priced(1000)]))

    assert "caught" not in seen and "went_on" not in seen
    stored = run_of(conn, run_id)
    # Still the new claim's, with the old run's paid call counted.
    assert (stored.status, stored.attempts, stored.result) == ("running", 2, None)
    assert stored.input_tokens == 1000 and stored.cost > 0
    assert seen["new"].owns(stored.attempts, stored.status, _locked_until(conn, run_id))
    # The log says what the discarded claim paid for.
    discarded = event_fields(caplog, "ai_run_discarded")
    assert discarded == {
        "run_id": run_id,
        "assignment_id": stored.assignment_id,
        "teacher_id": stored.teacher_id,
        "action": "tests",
        "attempts": 1,
        "input_tokens": 1000,
        "output_tokens": 0,
        "cost": f"{stored.cost:f}",
        "currency": "USD",
        "duration_ms": discarded["duration_ms"],
        "reason": "lease_lost",
    }


def _locked_until(conn: psycopg.Connection, run_id: int) -> object:
    row = conn.execute(
        "SELECT locked_until FROM assignment_ai_runs WHERE id = %s", (run_id,)
    ).fetchone()
    conn.commit()
    assert row is not None
    return row[0]


def test_a_failing_action_ends_failed_with_its_class_name_only(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = new_run(conn, settings)

    def broken(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        raise ValueError(request["description"])

    register(broken)
    caplog.set_level(logging.INFO)

    run_round(conn, settings)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason, stored.prompt_version) == (
        "failed",
        "ValueError",
        PROMPT_VERSION,
    )
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    "result", [["not", "an", "object"], {"x": object()}], ids=["list", "not_json"]
)
def test_a_result_that_is_not_a_json_object_fails_the_run(
    conn: psycopg.Connection, settings: Settings, register: Any, result: Any
) -> None:
    run_id = new_run(conn, settings)
    register(lambda request, tools: result)

    run_round(conn, settings)

    assert run_of(conn, run_id).reason == "TypeError"


def test_an_action_with_no_registered_function_fails_unknown_action(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every action the table allows has an entry since 179: take one out.
    monkeypatch.delitem(ACTIONS, "own_check")
    run_id = new_run(conn, settings, action="own_check")

    run_round(conn, settings)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "unknown_action")


def test_without_a_provider_a_claimed_run_fails_drafts_off(
    conn: psycopg.Connection, settings: Settings, register: Any
) -> None:
    register(returns_ok)
    run_id = new_run(conn, settings)

    claim_and_run_one(conn, settings, RunnerGuard([], ""), draft_llm=None)

    assert run_of(conn, run_id).reason == "drafts_off"


# --- the action's tools -------------------------------------------------------------


def test_an_action_gets_its_request_a_priced_llm_the_sandbox_and_progress(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    sandbox: FakeSandbox,
    db_url: str,
) -> None:
    run_id = new_run(conn, settings)
    seen: dict[str, Any] = {}

    def action(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        seen["request"] = request
        answer = tools.llm.generate(Prompt(system="s", user=request["description"]))
        tools.progress({"step": "running", "text": "a\x00b"})
        other = psycopg.connect(db_url)
        try:
            seen["progress"] = run_of(other, run_id).progress
        finally:
            other.close()
        judged = tools.sandbox.run(
            language=request["language"],
            code=REFERENCE,
            cases_yaml=TEST_FILE,
            time_limit_ms=1000,
            memory_limit_mb=64,
        )
        tools.llm.generate(Prompt(system="s", user="again"))
        return {"answer": answer.text, "outcomes": [r.outcome for r in judged]}

    register(action)
    llm = FakeLLM([priced(1000, 200), priced(3000, 400)])

    run_round(conn, settings, llm)

    stored = run_of(conn, run_id)
    assert seen["request"] == {"description": SECRET, "language": "python"}
    assert seen["progress"] == {"step": "running", "text": f"a{NUL_SYMBOL}b"}
    assert [p.user for p in llm.prompts] == [SECRET, "again"]
    assert len(sandbox.requests) == 1
    assert stored.status == "done"
    assert stored.result == {"answer": SECRET, "outcomes": ["passed", "passed"]}
    assert (stored.model, stored.prompt_version) == (MODEL, PROMPT_VERSION)
    assert (stored.input_tokens, stored.output_tokens) == (4000, 600)
    # At the drafts' model's prices (here llm's, as drafts.model is empty).
    prices = draft_llm_config(settings)
    expected = sum(
        compute_cost(
            priced(*tokens),
            input_price_per_1m_tokens=prices.input_price_per_1m_tokens,
            output_price_per_1m_tokens=prices.output_price_per_1m_tokens,
        )
        for tokens in ((1000, 200), (3000, 400))
    )
    assert stored.cost == expected > 0


@pytest.mark.parametrize("limit", ["assignment", "month"])
def test_the_llm_stops_the_run_with_reason_budget_once_a_budget_is_spent(
    conn: psycopg.Connection, settings: Settings, register: Any, limit: str
) -> None:
    run_id = new_run(conn, settings)
    # The first call alone crosses the limit (1M input tokens at 0.40).
    tight = Decimal("0.10")
    if limit == "assignment":
        chosen = with_ai(settings, max_cost=tight)
    else:
        chosen = with_drafts(settings, monthly_cost_cap=tight)
    calls: list[str] = []

    def keeps_asking(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        for _ in range(3):
            try:
                tools.llm.generate(Prompt(system="s", user="u"))
                calls.append("answered")
            except Exception:  # noqa: BLE001 - an action cannot swallow the stop
                calls.append("caught")
        return {}

    register(keeps_asking)
    llm = FakeLLM([priced(1_000_000), priced(1)])

    run_round(conn, chosen, llm)

    assert calls == ["answered"]
    assert len(llm.prompts) == 1  # the provider was not called again
    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "budget")
    assert stored.cost == Decimal("0.4")


def test_a_provider_failure_reaches_the_action(
    conn: psycopg.Connection, settings: Settings, register: Any
) -> None:
    run_id = new_run(conn, settings)

    def retries_once(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        try:
            tools.llm.generate(Prompt(system="s", user="u"))
        except LLMError as e:
            first = type(e).__name__
        answer = tools.llm.generate(Prompt(system="s", user="u"))
        return {"first": first, "then": answer.text}

    register(retries_once)

    run_round(conn, settings, FakeLLM([LLMError("down"), priced(10)]))

    stored = run_of(conn, run_id)
    assert stored.result == {"first": "LLMError", "then": SECRET}
    assert stored.input_tokens == 10


def test_an_action_retrying_through_a_provider_outage_stops_at_max_llm_calls(
    conn: psycopg.Connection, settings: Settings, register: Any
) -> None:
    run_id = new_run(conn, settings)
    max_calls = settings.assignment_ai.max_llm_calls
    assert max_calls == 10  # the default, config.toml

    def retries_for_ever(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        while True:
            try:
                return {"text": tools.llm.generate(Prompt(system="s", user="u")).text}
            except LLMError:
                continue

    register(retries_for_ever)
    llm = FakeLLM([LLMError("down")] * (max_calls + 1))

    run_round(conn, settings, llm)

    assert len(llm.prompts) == max_calls
    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason, stored.cost) == (
        "failed",
        "budget",
        Decimal(0),
    )


def run_with(tools: ActionTools, **changes: Any) -> list[str]:
    """Run the reference with `changes` to its arguments; the refusal's problems."""
    arguments: dict[str, Any] = {
        "language": "python",
        "code": REFERENCE,
        "cases_yaml": TEST_FILE,
        "time_limit_ms": 1000,
        "memory_limit_mb": 64,
    }
    try:
        tools.sandbox.run(**{**arguments, **changes})
    except RunRefusedError as e:
        return e.problems
    return []


def test_the_sandbox_refuses_what_a_save_would_refuse_and_runs_nothing(
    conn: psycopg.Connection, settings: Settings, register: Any, sandbox: FakeSandbox
) -> None:
    run_id = new_run(conn, settings)
    max_chars = settings.submissions.max_code_chars

    def action(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        return {
            "yaml": run_with(tools, cases_yaml="cases: [")[:1] != [],
            "web": run_with(tools, cases_yaml=TEST_FILE, language="flask") != [],
            "limits": run_with(tools, time_limit_ms=0, memory_limit_mb=100_000),
            "code": run_with(tools, code="x" * (max_chars + 1)),
            "nul": run_with(tools, code="print(1)\x00"),
            # Half a surrogate pair, as an LLM's JSON "\ud800" decodes to: the sandbox
            # request could not be encoded.
            "surrogate_code": run_with(tools, code="print('\ud800')"),
            "surrogate_cases": run_with(tools, cases_yaml=TEST_FILE + "#\ud800\n"),
        }

    register(action)

    run_round(conn, settings)

    stored = run_of(conn, run_id)
    assert stored.result == {
        "yaml": True,
        "web": True,
        "limits": ["time_too_low", "memory_too_high"],
        "code": ["code_too_long"],
        "nul": ["nul"],
        "surrogate_code": ["lone_surrogate"],
        "surrogate_cases": ["lone_surrogate"],
    }
    assert sandbox.requests == []


def test_the_sandbox_retries_a_slow_sql_check_as_the_drafts_tools_do(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = new_run(conn, settings)
    retries: list[bool] = []
    real_parse = parse_cases

    def recording_parse(
        cases_yaml: str, test_kind: Any, *, retry_slow_sql: bool
    ) -> Any:
        retries.append(retry_slow_sql)
        return real_parse(cases_yaml, test_kind, retry_slow_sql=retry_slow_sql)

    monkeypatch.setattr(tools_module, "parse_cases", recording_parse)
    register(lambda request, tools: {"problems": run_with(tools)})

    run_round(conn, settings)

    assert run_of(conn, run_id).result == {"problems": []}
    assert retries == [True]


def test_progress_jsonb_cannot_hold_fails_the_action_not_the_job(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = new_run(conn, settings)

    def reports_nan(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        tools.progress({"score": float("nan")})
        return {}

    register(reports_nan)
    caplog.set_level(logging.INFO)

    run_round(conn, settings)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "ValueError")
    assert not [r for r in caplog.records if getattr(r, "event", None) == "job_error"]


def test_a_sandbox_image_of_another_runner_hands_the_run_back(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = new_run(conn, settings)

    def runs_code(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        tools.sandbox.run(
            language="python",
            code=REFERENCE,
            cases_yaml=TEST_FILE,
            time_limit_ms=1000,
            memory_limit_mb=64,
        )
        return {}

    register(runs_code)
    monkeypatch.setattr(worker, "run_submission", rejecting_sandbox)
    guard = GuardWithFakeCheck(RunnerMismatch("label_differs", IMAGE_HASH))
    caplog.set_level(logging.INFO)

    run_round(conn, settings, guard=guard)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.attempts) == ("queued", 0)
    assert event_fields(caplog, "ai_run_released")["reason"] == "sandbox_image_mismatch"


def test_a_broken_sandbox_leaves_the_run_to_its_lease(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = new_run(conn, settings)
    register(
        lambda request, tools: tools.sandbox.run(
            language="python",
            code=REFERENCE,
            cases_yaml=TEST_FILE,
            time_limit_ms=1000,
            memory_limit_mb=64,
        )
    )
    monkeypatch.setattr(worker, "run_submission", rejecting_sandbox)
    caplog.set_level(logging.INFO)

    run_round(conn, settings, guard=GuardWithFakeCheck(None))

    assert run_of(conn, run_id).status == "running"
    fields = event_fields(caplog, "job_error")
    assert (fields["run_id"], fields["reason"]) == (run_id, "SandboxError")


# --- a stop -------------------------------------------------------------------------


def test_a_stop_hands_a_running_ai_run_back_and_its_run_ends(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    db_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = new_run(conn, settings)
    seen: dict[str, Any] = {}

    def action_during_a_stop(
        request: dict[str, Any], tools: ActionTools
    ) -> dict[str, Any]:
        tools.progress({"step": "before the stop"})
        seen["released"] = release_running_ai_runs(lambda: psycopg.connect(db_url))
        other = psycopg.connect(db_url)
        try:
            stored = run_of(other, run_id)
            seen["after_stop"] = (stored.status, stored.attempts)
        finally:
            other.close()
        tools.progress({"step": "after the stop"})
        seen["went_on"] = True
        return {}

    register(action_during_a_stop)
    caplog.set_level(logging.INFO)

    run_round(conn, settings)

    assert seen["released"] == 1
    assert seen["after_stop"] == ("queued", 0)
    assert "went_on" not in seen
    assert event_fields(caplog, "ai_run_released") == {
        "run_id": run_id,
        "attempts": 1,
        "reason": "worker_stopping",
    }
    stored = run_of(conn, run_id)
    # The dead attempt's progress is not shown for the queued run.
    assert (stored.status, stored.progress, stored.result) == ("queued", None, None)


def refuse_to_connect() -> psycopg.Connection:
    raise AssertionError("connected with nothing to hand back")


def test_a_run_claimed_during_a_stop_is_handed_back_by_its_own_run(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = new_run(conn, settings)
    called: list[str] = []

    def action(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        called.append("action")
        return {}

    register(action)
    assert release_running_ai_runs(refuse_to_connect) == 0
    caplog.set_level(logging.INFO)

    run_round(conn, settings)

    assert called == []
    stored = run_of(conn, run_id)
    assert (stored.status, stored.attempts) == ("queued", 0)
    assert event_fields(caplog, "ai_run_released")["run_id"] == run_id


def test_a_busy_run_is_left_to_its_lease(
    conn: psycopg.Connection,
    settings: Settings,
    db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = new_run(conn, settings)
    lease = claimed_lease(conn)
    monkeypatch.setitem(job._LEASES, lease.run_id, lease)
    monkeypatch.setattr(job, "RELEASE_WAIT_S", 0.01)
    caplog.set_level(logging.INFO)

    with lease.lock:  # its run is in the middle of a write
        assert release_running_ai_runs(lambda: psycopg.connect(db_url)) == 0

    assert run_of(conn, run_id).status == "running"
    assert event_fields(caplog, "ai_run_release_failed")["reason"] == "busy"


def test_stopping_the_worker_hands_its_ai_runs_back(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []

    def release(connect: Any) -> int:
        calls.append("ai_runs")
        return 0

    def unreachable(connect: Any) -> int:
        raise psycopg.OperationalError("no database")

    monkeypatch.setattr(worker, "STOPPING", threading.Event())
    monkeypatch.setattr(worker, "remove_ready_containers", lambda: 0)
    monkeypatch.setattr(worker, "release_running_drafts", lambda connect: 0)
    monkeypatch.setattr(worker, "release_running_ai_runs", release)

    assert worker.stop_job_threads() == 0
    assert calls == ["ai_runs"]

    # A database it cannot reach does not stop the stop.
    monkeypatch.setattr(worker, "release_running_ai_runs", unreachable)
    caplog.set_level(logging.INFO)
    assert worker.stop_job_threads() == 0
    assert event_fields(caplog, "ai_run_release_failed") == {
        "reason": "OperationalError"
    }


# --- the log ------------------------------------------------------------------------


def test_queue_claim_and_finish_are_logged_with_ids_counts_and_cost_only(
    conn: psycopg.Connection,
    settings: Settings,
    register: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def action(request: dict[str, Any], tools: ActionTools) -> dict[str, Any]:
        answer = tools.llm.generate(Prompt(system=SECRET, user=request["description"]))
        tools.progress({"seen": SECRET})
        return {"proposal": answer.text}

    register(action)
    caplog.set_level(logging.INFO)

    run_id = new_run(conn, settings)
    run_round(conn, settings, FakeLLM([priced(1000, 100)]))

    stored = run_of(conn, run_id)
    who = {
        "run_id": run_id,
        "assignment_id": stored.assignment_id,
        "teacher_id": stored.teacher_id,
        "action": "tests",
    }
    assert event_fields(caplog, "ai_run_queued") == who
    claimed = event_fields(caplog, "ai_run_claimed")
    assert claimed == {**who, "attempts": 1, "queue_wait_ms": claimed["queue_wait_ms"]}
    assert claimed["queue_wait_ms"] >= 0
    finished = event_fields(caplog, "ai_run_finished")
    assert finished == {
        **who,
        "status": "done",
        "reason": None,
        "attempts": 1,
        "input_tokens": 1000,
        "output_tokens": 100,
        "cost": f"{stored.cost:f}",
        "currency": "USD",
        "duration_ms": finished["duration_ms"],
    }
    assert finished["duration_ms"] >= 0
    assert not [r for r in caplog.records if getattr(r, "dropped", None)]
    assert SECRET not in caplog.text


def test_a_refused_run_is_logged_with_its_reason(
    conn: psycopg.Connection, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    record = new_assignment(conn)
    new_run(conn, settings, record.id)
    caplog.set_level(logging.INFO)

    refusal(conn, settings, record.id)

    assert event_fields(caplog, "ai_run_refused")["reason"] == "busy"


# --- schema and config --------------------------------------------------------------


def test_rolling_back_drops_both_tables_and_reapplying_restores_them(
    conn: psycopg.Connection,
) -> None:
    def tables() -> set[str]:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE tablename IN "
            "('assignment_ai_runs', 'assignment_changes')"
        ).fetchall()
        return {row[0] for row in rows}

    assert tables() == {"assignment_ai_runs", "assignment_changes"}
    # Inside the test's transaction, which is rolled back: DDL is transactional.
    conn.execute(MIGRATION.read_text().split(DOWN_MARKER, 1)[1])
    assert tables() == set()
    conn.execute(read_up_sql(MIGRATION))
    assert tables() == {"assignment_ai_runs", "assignment_changes"}
    conn.rollback()


def test_the_schema_refuses_an_unknown_action_or_step(
    conn: psycopg.Connection, settings: Settings
) -> None:
    run_id = new_run(conn, settings)
    stored = run_of(conn, run_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO assignment_ai_runs (assignment_id, teacher_id, action, "
            "request) VALUES (%s, %s, 'rewrite', '{}')",
            (stored.assignment_id, stored.teacher_id),
        )
    conn.rollback()
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO assignment_changes (assignment_id, run_id, step, action, "
            "before, after, teacher_id) VALUES (%s, %s, 'testovi', 'tests_added', "
            "'{}', '{}', %s)",
            (stored.assignment_id, run_id, stored.teacher_id),
        )
    conn.rollback()


def test_an_ai_lease_shorter_than_the_longest_step_is_refused() -> None:
    data = load_settings(REPO_CONFIG).model_dump()
    longest = max(data["drafts"]["timeout_s"], data["worker"]["job_timeout_s"])
    data["assignment_ai"]["lease_s"] = longest + data["worker"]["lease_margin_s"] - 1

    with pytest.raises(ValidationError, match=r"assignment_ai\.lease_s"):
        Settings.model_validate(data)

    data["assignment_ai"]["lease_s"] += 1
    assert Settings.model_validate(data).assignment_ai.lease_s > 0
