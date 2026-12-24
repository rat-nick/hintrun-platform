"""The worker's log events (D42): what each one carries, and that none can carry student
code, hint text, or the name of a case."""

import logging
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from db_helpers import insert_submission
from test_worker import (
    HIDDEN_TEST_FILE,
    TEST_FILE,
    FakeSandbox,
    _claim,
    _ran,
    commited_conn,  # noqa: F401 - fixture
    settings,  # noqa: F401 - fixture
)
from test_worker_hints import (  # noqa: F401
    claim_with_reference,
    failing_sandbox,
    hint_settings,
    llm_answer,
    run_and_ask,
    with_share,
)

from hintrun.config import Settings
from hintrun.fake_llm import FakeLLM
from hintrun.llm import LLMError
from hintrun.runner import RunRequest, RunResult
from hintrun.worker import request_hint, run_job

STUDENT_CODE = "print('SECRET_STUDENT_CODE')"
# Plain prose on purpose: a colon in a long line would fail the leak check.
HINT_TEXT = "SECRET_HINT_TEXT je u petlji, proveri negativne brojeve."


def events(caplog: pytest.LogCaptureFixture) -> dict[str, dict[str, Any]]:
    """The worker's events by name, with their fields. A name seen twice is a test bug."""
    found: dict[str, dict[str, Any]] = {}
    for record in caplog.records:
        event = getattr(record, "event", None)
        if event is None:
            continue
        assert event not in found, f"event {event} logged twice"
        assert not record.dropped, f"{event} had refused fields: {record.dropped}"  # type: ignore[attr-defined]
        found[event] = record.fields  # type: ignore[attr-defined]
    return found


def assert_no_secrets(caplog: pytest.LogCaptureFixture, *names: str) -> None:
    for secret in ("SECRET_STUDENT_CODE", "SECRET_HINT_TEXT", *names):
        assert secret not in caplog.text, secret


def run(
    conn: psycopg.Connection,
    config: Settings,
    llm: FakeLLM | None,
    test_file: str = TEST_FILE,
) -> int:
    insert_submission(conn, test_file, code=STUDENT_CODE)
    conn.commit()
    job = _claim(conn)
    run_and_ask(conn, config, job, llm)
    return job.id


# --- the job ---


def test_finished_job_logs_a_summary(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    failing_sandbox: FakeSandbox,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        submission_id = run(commited_conn, hint_settings, FakeLLM([llm_answer()]))

    done = events(caplog)["job_finished"]
    assert done["submission_id"] == submission_id
    assert (done["passed"], done["total"]) == (1, 2)
    assert done["slowest_case_ms"] == 11  # the slower of the two fake cases
    assert done["attempts"] == 1
    for timing in ("queue_wait_ms", "run_ms", "total_ms"):
        assert isinstance(done[timing], int) and done[timing] >= 0
    assert done["total_ms"] >= done["run_ms"]
    # The test names are teacher text; only counts and timings are logged.
    assert_no_secrets(caplog, "negative", "small")


def test_invalid_test_file_logs_a_failed_job(
    commited_conn: psycopg.Connection,  # noqa: F811
    settings: Settings,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        run(commited_conn, settings, None, test_file="cases: []")

    failed = events(caplog)["job_failed"]
    assert failed["reason"] == "invalid_test_file"
    assert "job_finished" not in events(caplog)


def test_a_lost_lease_logs_a_discarded_job(
    commited_conn: psycopg.Connection,  # noqa: F811
    settings: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    db_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    submission_id, _ = insert_submission(commited_conn, TEST_FILE, code=STUDENT_CODE)
    commited_conn.commit()
    job = _claim(commited_conn)
    fake = FakeSandbox(
        {"small": _ran("small", "3\n", 7), "negative": _ran("negative", "-3\n", 7)}
    )

    def sandbox_that_loses_the_lease(
        s: object, image: str, request: RunRequest, ready: object = None
    ) -> list[RunResult]:
        other = psycopg.connect(db_url)
        try:
            other.execute(
                "UPDATE submissions SET attempts = attempts + 1 WHERE id = %s",
                (submission_id,),
            )
            other.commit()
        finally:
            other.close()
        return fake(s, image, request)

    monkeypatch.setattr("hintrun.worker.run_submission", sandbox_that_loses_the_lease)

    with caplog.at_level(logging.INFO):
        run_job(commited_conn, settings, job)

    found = events(caplog)
    assert found["job_discarded"]["reason"] == "lease_lost"
    assert "job_finished" not in found


# --- the hint decision: every outcome leaves a record, also the ones with no row ---


def test_a_shown_hint_logs_its_metrics_but_not_its_text_or_test(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    failing_sandbox: FakeSandbox,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = FakeLLM([llm_answer(related="negative", hint=HINT_TEXT)])

    with caplog.at_level(logging.INFO):
        submission_id = run(commited_conn, hint_settings, llm)

    hint = events(caplog)["hint_stored"]
    assert hint == {
        "submission_id": submission_id,
        "status": "shown",
        "reason": None,
        "attempts": 1,
        "latency_ms": 50,
        "input_tokens": 1000,
        "output_tokens": 100,
        "cost": "0.0005600",
        "currency": "USD",
        "model": "fake-model",
        "prompt_version": hint_settings.languages["python"].hint_prompt,
        "temperature": hint_settings.llm.temperature,
        # Which prompt family the version belongs to (FR-56).
        "language": "python",
        "used_reference_solution": False,
        # The choice's kind, never a test name (FR-87).
        "choice": "none",
        "target_differs_from_choice": None,
    }
    assert Decimal(hint["cost"]) == Decimal("0.00056")
    assert_no_secrets(caplog, "negative")


@pytest.mark.parametrize("share", [0.0, 1.0])
def test_the_hint_event_records_the_arm_used_in_the_prompt(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
    share: float,
) -> None:
    request = claim_with_reference(commited_conn)
    llm = FakeLLM([llm_answer(hint=HINT_TEXT)])

    with caplog.at_level(logging.INFO):
        request_hint(commited_conn, with_share(hint_settings, share), llm, request)

    hint = events(caplog)["hint_stored"]
    assert hint["used_reference_solution"] is (share == 1.0)
    assert_no_secrets(caplog, "offset_value")


def test_a_rejected_hint_logs_the_rule_that_fired(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    failing_sandbox: FakeSandbox,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = FakeLLM([llm_answer(hint="SECRET_HINT_TEXT ```python\nx = 1\n```")])

    with caplog.at_level(logging.INFO):
        run(commited_conn, hint_settings, llm)

    hint = events(caplog)["hint_stored"]
    assert (hint["status"], hint["reason"]) == ("rejected", "code_block")
    assert_no_secrets(caplog)


def test_a_failed_hint_logs_the_error_and_what_it_cost(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    failing_sandbox: FakeSandbox,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = FakeLLM([LLMError("boom"), LLMError("boom")])

    with caplog.at_level(logging.INFO):
        run(commited_conn, hint_settings, llm)

    hint = events(caplog)["hint_stored"]
    assert (hint["status"], hint["reason"]) == ("failed", "provider_error")
    assert hint["attempts"] == 2


def test_no_hint_is_logged_with_its_reason_when_all_tests_pass(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sandbox = FakeSandbox(
        {"small": _ran("small", "3\n", 7), "negative": _ran("negative", "-3\n", 7)}
    )
    monkeypatch.setattr("hintrun.worker.run_submission", sandbox)

    with caplog.at_level(logging.INFO):
        run(commited_conn, hint_settings, FakeLLM([]))

    # D47: nothing to ask about, so the worker never sees a request.
    assert not any(name.startswith("hint_") for name in events(caplog))


def test_no_hint_is_logged_with_its_reason_when_the_cap_is_reached(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    failing_sandbox: FakeSandbox,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    capped = hint_settings.model_copy(
        update={
            "llm": hint_settings.llm.model_copy(update={"monthly_cost_cap": Decimal(0)})
        }
    )
    llm = FakeLLM([])

    with caplog.at_level(logging.INFO):
        run(commited_conn, capped, llm)

    assert events(caplog)["hint_skipped"]["reason"] == "cost_cap"
    assert llm.prompts == []


def test_no_hint_is_logged_with_its_reason_when_the_code_is_too_large(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    failing_sandbox: FakeSandbox,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    small = hint_settings.model_copy(
        update={
            "hints": hint_settings.hints.model_copy(update={"max_prompt_code_chars": 5})
        }
    )

    with caplog.at_level(logging.INFO):
        run(commited_conn, small, FakeLLM([]))

    assert events(caplog)["hint_skipped"]["reason"] == "prompt_too_large"
    assert_no_secrets(caplog)


def test_without_a_provider_the_job_logs_nothing_about_hints(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    failing_sandbox: FakeSandbox,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        run(commited_conn, hint_settings, None)

    # No hint threads run, so a request is never answered; main() logs hints_disabled.
    assert not any(name.startswith("hint_") for name in events(caplog))


def test_a_crashing_hint_step_logs_only_the_exception_type(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    failing_sandbox: FakeSandbox,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    # FakeLLM raises AssertionError when it runs out of script, which is not an LLMError.
    with caplog.at_level(logging.INFO):
        run(commited_conn, hint_settings, FakeLLM([]))

    error = events(caplog)["hint_error"]
    assert error["reason"] == "AssertionError"
    assert "job_finished" in events(caplog)  # the results were not lost (NFR-4)
    assert_no_secrets(caplog)


def test_hidden_case_names_never_reach_the_log(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sandbox = FakeSandbox(
        {"small": _ran("small", "3\n", 7), "secret": _ran("secret", "HIDDEN_OUT\n", 7)}
    )
    monkeypatch.setattr("hintrun.worker.run_submission", sandbox)
    llm = FakeLLM([llm_answer(related="skriveni test 1")])

    with caplog.at_level(logging.INFO):
        run(commited_conn, hint_settings, llm, HIDDEN_TEST_FILE)

    assert events(caplog)["hint_stored"]["status"] == "shown"
    assert_no_secrets(caplog, "secret", "HIDDEN_OUT", "skriveni")
