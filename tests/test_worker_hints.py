import logging

"""The hint step of the worker, and the whole path submit -> run -> result -> ask ->
hint (T-2, D47).

The sandbox and the LLM are fakes; the database is real.
"""

import dataclasses
import json
from decimal import Decimal

import psycopg
import psycopg.sql
import pytest
from db_helpers import insert_submission
from flask_apps import NOTES_EXAMPLE
from test_worker import (
    HIDDEN_TEST_FILE,
    TEST_FILE,
    FakeSandbox,
    _claim,
    _ran,
    _submission,
    commited_conn,  # noqa: F401 - fixture
    settings,  # noqa: F401 - fixture
)

from hintrun.config import Settings
from hintrun.db_hints import (
    HintRequestResult,
    get_shown_hint,
    request_hint_for_submission,
)
from hintrun.db_queue import ClaimedHintRequest, ClaimedJob, claim_hint_request
from hintrun.fake_llm import FakeLLM
from hintrun.hint_choice import NO_CHOICE, HintChoice
from hintrun.llm import LLMError, LLMResult
from hintrun.prompt_builder import (
    CHOICE_LEAD,
    HIDDEN_CHOICE_NOTE,
    NUL_NOTE,
    load_templates,
)
from hintrun.results import JudgeResult
from hintrun.worker import (
    request_hint,
    request_hint_safely,
    run_job,
)


@pytest.fixture
def hint_settings(settings: Settings) -> Settings:  # noqa: F811
    """The repo config with a budget, because config.toml ships with a cap of 0."""
    llm = settings.llm.model_copy(update={"monthly_cost_cap": Decimal(10)})
    return settings.model_copy(update={"llm": llm})


@pytest.fixture
def failing_sandbox(monkeypatch: pytest.MonkeyPatch) -> FakeSandbox:
    # "negative" fails: the test file expects -3.
    fake = FakeSandbox(
        {"small": _ran("small", "3\n", 7), "negative": _ran("negative", "-4\n", 11)}
    )
    monkeypatch.setattr("hintrun.worker.run_submission", fake)
    return fake


def llm_answer(
    related: str = "negative", hint: str = "Look at negative numbers."
) -> LLMResult:
    return LLMResult(
        text=json.dumps({"hint": hint, "related_test_case": related}),
        input_tokens=1000,
        output_tokens=100,
        model="fake-model",
        latency_ms=50,
    )


def run_and_ask(
    conn: psycopg.Connection,
    config: Settings,
    job: ClaimedJob,
    llm: FakeLLM | None,
    choice: HintChoice = NO_CHOICE,
) -> HintRequestResult:
    """The whole path of D47: the job runs, the student asks (about `choice`, FR-87),
    a hint thread answers.

    With llm=None the request is made but nobody answers it (hints off)."""
    run_job(conn, config, job)
    row = conn.execute(
        "SELECT student_id FROM submissions WHERE id = %s", (job.id,)
    ).fetchone()
    assert row is not None
    result = request_hint_for_submission(
        conn,
        row[0],
        job.id,
        config.hints.daily_limit_per_student,
        config.llm.budget_timezone,
        choice,
    )
    conn.commit()
    if llm is None:
        return result
    request = claim_hint_request(conn, lease_s=60, window_s=60)
    conn.commit()
    if request is not None:
        request_hint_safely(conn, config, llm, request)
    return result


def hint_rows(conn: psycopg.Connection, submission_id: int) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT text, target_test, leak_check_passed, error_reason, cost, attempts "
        "FROM hints WHERE submission_id = %s",
        (submission_id,),
    ).fetchall()


def test_submit_run_result_hint_end_to_end(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    failing_sandbox: FakeSandbox,
) -> None:
    insert_submission(commited_conn, TEST_FILE, code="print(sum_of_two())")
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([llm_answer()])

    run_and_ask(commited_conn, hint_settings, job, llm)

    assert _submission(commited_conn, job.id) == ("done", None)
    (row,) = hint_rows(commited_conn, job.id)
    assert row[:4] == ("Look at negative numbers.", "negative", True, None)
    assert row[4] == Decimal("0.0005600")  # 1000 x 0.40/1M + 100 x 1.60/1M
    shown = get_shown_hint(commited_conn, job.id)
    assert shown is not None and shown.target_test == "negative"
    (prompt,) = llm.prompts
    assert "print(sum_of_two())" in prompt.user
    assert "-4" in prompt.user  # the student's own wrong output
    # FR-58: the visible failing test's input and expected output, side by side.
    assert "Input:\n-5 2\nExpected output:\n-3\nPrinted output:\n-4" in prompt.user


def test_a_nul_in_the_output_reaches_the_prompt_explained_and_one_in_the_hint_is_stored(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    failing_sandbox: FakeSandbox,
) -> None:
    """Ticket 067: a NASM length that counts the terminator prints a NUL. The model is
    told what the symbol means; a NUL it echoes back must not fail storing the hint."""
    failing_sandbox.results_by_name["negative"] = _ran("negative", "-3\x00\n", 11)
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([llm_answer(hint="Posle broja program ispisuje i bajt \x00.")])

    run_and_ask(commited_conn, hint_settings, job, llm)

    (prompt,) = llm.prompts
    assert "Printed output:\n-3␀" in prompt.user
    assert prompt.user.count(NUL_NOTE) == 1
    (row,) = hint_rows(commited_conn, job.id)
    assert row[0] == "Posle broja program ispisuje i bajt ␀."
    assert row[3] is None


def test_all_tests_passing_makes_no_llm_call(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = FakeSandbox(
        {"small": _ran("small", "3\n", 7), "negative": _ran("negative", "-3\n", 7)}
    )
    monkeypatch.setattr("hintrun.worker.run_submission", sandbox)
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([])  # any call raises

    result = run_and_ask(commited_conn, hint_settings, job, llm)

    assert result == "not_allowed"  # FR-13: nothing to ask about
    assert llm.prompts == []
    assert hint_rows(commited_conn, job.id) == []


def test_correct_output_over_memory_reaches_the_prompt_with_the_limit_it_ran_with(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # FR-43/FR-44: the student may ask about a correct_mle test, and the prompt says
    # how much memory was used against the limit this run was judged by, not the
    # assignment's current one.
    peak_kb = 200 * 1024
    sandbox = FakeSandbox(
        {
            "small": _ran("small", "3\n", 7),
            "negative": dataclasses.replace(
                _ran("negative", "-3\n", 9), peak_memory_kb=peak_kb
            ),
        }
    )
    monkeypatch.setattr("hintrun.worker.run_submission", sandbox)
    insert_submission(commited_conn, TEST_FILE)  # the helper allows 128 MB
    commited_conn.commit()
    job = _claim(commited_conn)
    run_job(commited_conn, hint_settings, job)
    commited_conn.execute(
        "UPDATE assignments SET memory_limit_mb = 512, time_limit_ms = 4321"
    )
    commited_conn.commit()
    llm = FakeLLM([llm_answer(hint="Mozes li da cuvas manje brojeva odjednom.")])

    result = run_and_ask(commited_conn, hint_settings, job, llm)

    assert result == "requested"
    (prompt,) = llm.prompts
    assert (
        "negative: printed the correct output but used more memory than the memory "
        "limit (used 200.0 MB, limit 128 MB)"
    ) in prompt.user
    # The helper's assignment had 1000 ms when it ran; the later 4321 is not this run's.
    assert "Time limit per test: 1000 ms" in prompt.user


def test_hidden_case_reaches_the_prompt_as_an_alias_and_is_stored_by_real_name(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = FakeSandbox(
        {"small": _ran("small", "3\n", 7), "secret": _ran("secret", "HIDDEN_OUT\n", 7)}
    )
    monkeypatch.setattr("hintrun.worker.run_submission", sandbox)
    insert_submission(commited_conn, HIDDEN_TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    # The model only ever sees the alias, so that is what it answers with (D39).
    llm = FakeLLM([llm_answer(related="skriveni test 1")])

    run_and_ask(commited_conn, hint_settings, job, llm)

    (prompt,) = llm.prompts
    assert "secret" not in prompt.user
    assert "skriveni test 1" in prompt.user
    assert "HIDDEN_OUT" not in prompt.user
    (row,) = hint_rows(commited_conn, job.id)
    assert row[1] == "secret"  # mapped back, for the teacher view and evaluation
    shown = get_shown_hint(commited_conn, job.id)
    assert shown is not None and shown.target_test is None


def test_the_prompt_gets_a_visible_tests_input_but_never_a_hidden_ones(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # FR-58 with D39: both cases fail; only the visible one's input reaches the model.
    sandbox = FakeSandbox(
        {"small": _ran("small", "4\n", 7), "secret": _ran("secret", "1\n", 7)}
    )
    monkeypatch.setattr("hintrun.worker.run_submission", sandbox)
    insert_submission(commited_conn, HIDDEN_TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([llm_answer(related="small")])

    run_and_ask(commited_conn, hint_settings, job, llm)

    (prompt,) = llm.prompts
    assert "small:\nInput:\n1 2\nExpected output:\n3\nPrinted output:\n4" in prompt.user
    assert "0 0" not in prompt.user  # the hidden case's input
    assert "skriveni test 1" in prompt.user


REFERENCE = "a, b = map(int, input().split())\nprint(a + b - offset_value)\n"
# Short prose around a quoted reference line: under the long-code-line limit, so only
# the similarity rule (FR-21) can reject it.
HINT_COPYING_REFERENCE = "Vidi: print(a + b - offset_value)"


def with_share(config: Settings, share: float) -> Settings:
    hints = config.hints.model_copy(update={"reference_solution_share": share})
    return config.model_copy(update={"hints": hints})


# At share 0.5, as pinned in test_hint_pipeline: these ids are known, not computed by
# the function under test.
WITH_ARM_ID = 900001
WITHOUT_ARM_ID = 900002


def claim_with_reference(
    conn: psycopg.Connection,
    reference: str | None = REFERENCE,
    submission_id: int | None = None,
    reference_language: str = "python",
    language: str = "python",
) -> ClaimedHintRequest:
    if submission_id is not None:
        # The id is an identity column, so it cannot be set; the next one can.
        conn.execute(
            psycopg.sql.SQL(
                "ALTER TABLE submissions ALTER COLUMN id RESTART WITH {}"
            ).format(psycopg.sql.Literal(submission_id))
        )
    insert_submission(conn, TEST_FILE)
    conn.execute(
        "UPDATE assignments SET reference_solution = %s, reference_language = %s",
        (reference, reference_language),
    )
    conn.execute("UPDATE submissions SET language = %s", (language,))
    conn.commit()
    job = _claim(conn)
    failing = [JudgeResult("negative", "failed", "-4\n", 11)]
    return ClaimedHintRequest(
        job.id, job.assignment_id, job.code, failing, language=language
    )


def stored_arm(conn: psycopg.Connection, submission_id: int) -> object:
    row = conn.execute(
        "SELECT used_reference_solution FROM hints WHERE submission_id = %s",
        (submission_id,),
    ).fetchone()
    assert row is not None
    return row[0]


def test_hint_copying_the_reference_is_rejected_when_the_prompt_lacked_it(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    # FR-21 bug (ticket 027): the "without" arm skipped the similarity rule.
    request = claim_with_reference(commited_conn)
    llm = FakeLLM([llm_answer(hint=HINT_COPYING_REFERENCE)])

    request_hint(commited_conn, with_share(hint_settings, 0.0), llm, request)

    assert "offset_value" not in llm.prompts[0].user
    row = commited_conn.execute(
        "SELECT leak_check_passed, leak_check_reason, used_reference_solution "
        "FROM hints WHERE submission_id = %s",
        (request.submission_id,),
    ).fetchone()
    assert row == (False, "reference_similarity", False)
    assert get_shown_hint(commited_conn, request.submission_id) is None


def test_share_zero_keeps_the_reference_out_of_the_prompt(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    request = claim_with_reference(commited_conn)
    llm = FakeLLM([llm_answer()])

    request_hint(commited_conn, with_share(hint_settings, 0.0), llm, request)

    assert "offset_value" not in llm.prompts[0].user
    assert "<reference_solution>" not in llm.prompts[0].user
    assert stored_arm(commited_conn, request.submission_id) is False


def test_share_one_puts_the_reference_in_the_prompt(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    request = claim_with_reference(commited_conn)
    llm = FakeLLM([llm_answer()])

    request_hint(commited_conn, with_share(hint_settings, 1.0), llm, request)

    assert "print(a + b - offset_value)" in llm.prompts[0].user
    assert stored_arm(commited_conn, request.submission_id) is True


def test_an_assignment_without_a_reference_is_always_without(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    request = claim_with_reference(commited_conn, reference=None)
    llm = FakeLLM([llm_answer()])

    request_hint(commited_conn, with_share(hint_settings, 1.0), llm, request)

    assert "<reference_solution>" not in llm.prompts[0].user
    assert stored_arm(commited_conn, request.submission_id) is False


@pytest.mark.parametrize(
    ("submission_id", "with_reference"),
    [(WITH_ARM_ID, True), (WITHOUT_ARM_ID, False)],
)
def test_a_retry_of_the_hint_keeps_the_arm(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    submission_id: int,
    with_reference: bool,
) -> None:
    # A retried or re-run hint job must not move the submission to the other arm.
    request = claim_with_reference(commited_conn, submission_id=submission_id)
    assert request.submission_id == submission_id
    config = with_share(hint_settings, 0.5)
    for _ in range(2):
        llm = FakeLLM([llm_answer()])

        request_hint(commited_conn, config, llm, request)

        assert ("print(a + b - offset_value)" in llm.prompts[0].user) is with_reference
        assert stored_arm(commited_conn, request.submission_id) is with_reference
        commited_conn.execute("DELETE FROM hints")  # the retry must not be a no-op
        commited_conn.commit()


def test_a_hint_quoting_the_students_own_line_is_shown(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    # The worker passes the student's code to the leak check (ticket 027 review).
    insert_submission(commited_conn, TEST_FILE, code="n = int(input())\nprint(n * n)\n")
    commited_conn.execute(
        "UPDATE assignments SET reference_solution = %s",
        ("n = int(input())\nprint(n * (n + 1) // 2)\n",),
    )
    commited_conn.commit()
    job = _claim(commited_conn)
    failing = [JudgeResult("negative", "failed", "-4\n", 11)]
    request = ClaimedHintRequest(job.id, job.assignment_id, job.code, failing)
    # Short enough for the long-code-line rule, so only the reference rule applies.
    hint = "Red n = int(input()) je dobar."
    llm = FakeLLM([llm_answer(hint=hint)])

    request_hint(commited_conn, with_share(hint_settings, 0.0), llm, request)

    assert get_shown_hint(commited_conn, job.id) is not None


def test_monthly_cap_reached_skips_the_hint_but_keeps_the_results(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    failing_sandbox: FakeSandbox,
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    capped_llm = hint_settings.llm.model_copy(update={"monthly_cost_cap": Decimal(0)})
    llm = FakeLLM([])

    run_and_ask(
        commited_conn, hint_settings.model_copy(update={"llm": capped_llm}), job, llm
    )

    assert _submission(commited_conn, job.id) == ("done", None)
    assert llm.prompts == []
    assert hint_rows(commited_conn, job.id) == []


def test_a_job_alone_never_makes_a_hint(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    failing_sandbox: FakeSandbox,
) -> None:
    # D47: no request, no hint, even with failures.
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, hint_settings, job)

    assert _submission(commited_conn, job.id) == ("done", None)
    assert hint_rows(commited_conn, job.id) == []


def test_provider_errors_are_stored_as_a_failed_hint_and_results_stay(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    failing_sandbox: FakeSandbox,
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    attempts = hint_settings.hints.max_attempts
    llm = FakeLLM([LLMError("down")] * attempts)

    run_and_ask(commited_conn, hint_settings, job, llm)

    assert _submission(commited_conn, job.id) == ("done", None)
    (row,) = hint_rows(commited_conn, job.id)
    assert row[3] == "provider_error"
    assert get_shown_hint(commited_conn, job.id) is None


def test_a_crash_in_the_hint_step_does_not_touch_the_results(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    failing_sandbox: FakeSandbox,
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([])  # raises AssertionError on the first call: an unexpected bug

    run_and_ask(commited_conn, hint_settings, job, llm)  # must not raise

    assert _submission(commited_conn, job.id) == ("done", None)
    count = commited_conn.execute(
        "SELECT count(*) FROM test_results WHERE submission_id = %s", (job.id,)
    ).fetchone()
    assert count == (2,)
    assert hint_rows(commited_conn, job.id) == []


def test_leak_rejected_hint_is_stored_but_never_shown(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    failing_sandbox: FakeSandbox,
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    leaky = llm_answer(hint="Use this:\n```python\nprint(a + b)\n```")
    llm = FakeLLM([leaky])

    run_and_ask(commited_conn, hint_settings, job, llm)

    (row,) = hint_rows(commited_conn, job.id)
    assert row[2] is False
    assert get_shown_hint(commited_conn, job.id) is None


# --- FR-54: the reference only for submissions in its language (ticket 030) ----------


def test_a_reference_in_another_language_stays_out_of_the_prompt(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    request = claim_with_reference(commited_conn, reference_language="fakelang")
    llm = FakeLLM([llm_answer()])

    request_hint(commited_conn, with_share(hint_settings, 1.0), llm, request)

    assert "offset_value" not in llm.prompts[0].user
    assert "<reference_solution>" not in llm.prompts[0].user
    assert stored_arm(commited_conn, request.submission_id) is False


def test_a_reference_in_another_language_is_not_used_by_the_leak_check(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    # The same hint is rejected for "reference_similarity" when the languages match
    # (test_hint_copying_the_reference_is_rejected_when_the_prompt_lacked_it).
    request = claim_with_reference(commited_conn, reference_language="fakelang")
    llm = FakeLLM([llm_answer(hint=HINT_COPYING_REFERENCE)])

    request_hint(commited_conn, with_share(hint_settings, 0.0), llm, request)

    row = commited_conn.execute(
        "SELECT leak_check_reason FROM hints WHERE submission_id = %s",
        (request.submission_id,),
    ).fetchone()
    assert row is not None
    assert row[0] != "reference_similarity"


def test_a_reference_in_the_submission_language_is_used(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    request = claim_with_reference(
        commited_conn, reference_language="fakelang", language="fakelang"
    )
    llm = FakeLLM([llm_answer(hint=HINT_COPYING_REFERENCE)])
    config = with_language(with_share(hint_settings, 1.0), "fakelang", "v4")

    request_hint(commited_conn, config, llm, request)

    assert "print(a + b - offset_value)" in llm.prompts[0].user
    row = commited_conn.execute(
        "SELECT leak_check_reason, used_reference_solution FROM hints "
        "WHERE submission_id = %s",
        (request.submission_id,),
    ).fetchone()
    assert row == ("reference_similarity", True)


def with_language(config: Settings, name: str, hint_prompt: str) -> Settings:
    """config with one more profile, a copy of Python's with this hint prompt."""
    # No English prompt: Python's is for Python code only (FR-56).
    profile = config.languages["python"].model_copy(
        update={"hint_prompt": hint_prompt, "hint_prompt_en": ""}
    )
    return config.model_copy(update={"languages": {**config.languages, name: profile}})


# --- Ticket 031: no hint in a language without a prompt ------------------------------


@pytest.mark.parametrize("language", ["noprompt", "nolongerconfigured"])
def test_a_language_without_a_hint_prompt_never_reaches_the_llm(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    caplog: pytest.LogCaptureFixture,
    language: str,
) -> None:
    # The page shows no hint button for it; a request made anyway must never send its
    # code to another language's prompt.
    request = claim_with_reference(commited_conn, language=language)
    llm = FakeLLM([llm_answer()])
    config = with_language(hint_settings, "noprompt", "")

    with caplog.at_level(logging.INFO):
        request_hint(commited_conn, config, llm, request)

    assert llm.prompts == []
    assert hint_rows(commited_conn, request.submission_id) == []
    [record] = [
        r for r in caplog.records if getattr(r, "event", None) == "hint_skipped"
    ]
    assert record.fields["reason"] == "no_prompt_for_language"  # type: ignore[attr-defined]


# --- Ticket 032: NASM hints from the NASM prompt (FR-56) ------------------------------

NASM_CODE = """%include "io.inc"
section .text
global CMAIN
CMAIN:
    GET_DEC 4, eax
    PRINT_DEC 4, eax
    ret
"""


def claim_nasm(conn: psycopg.Connection) -> ClaimedHintRequest:
    request = claim_with_reference(conn, language="nasm")
    conn.execute(
        "UPDATE submissions SET code = %s WHERE id = %s",
        (NASM_CODE, request.submission_id),
    )
    conn.commit()
    return dataclasses.replace(request, code=NASM_CODE)


def test_a_nasm_hint_uses_the_nasm_prompt_and_stores_its_version(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    request = claim_nasm(commited_conn)
    llm = FakeLLM([llm_answer(hint="Pogledaj šta je u registru eax kad se vraćaš.")])

    with caplog.at_level(logging.INFO):
        request_hint(commited_conn, hint_settings, llm, request)

    [prompt] = llm.prompts
    assert prompt.system == load_templates("nasm-v2").system
    assert "GET_DEC 4, eax" in prompt.user
    # The row stores the full name, and its language through the submission.
    row = commited_conn.execute(
        "SELECT h.prompt_version, h.leak_check_passed, s.language "
        "FROM hints h JOIN submissions s ON s.id = h.submission_id "
        "WHERE h.submission_id = %s",
        (request.submission_id,),
    ).fetchone()
    assert row == ("nasm-v2", True, "nasm")
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "hint_stored"]
    fields = record.fields  # type: ignore[attr-defined]
    assert (fields["prompt_version"], fields["language"]) == ("nasm-v2", "nasm")


def test_a_python_hint_keeps_the_python_prompt(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    request = claim_with_reference(commited_conn)
    llm = FakeLLM([llm_answer()])

    request_hint(commited_conn, hint_settings, llm, request)

    assert llm.prompts[0].system == load_templates("v7").system
    row = commited_conn.execute(
        "SELECT prompt_version FROM hints WHERE submission_id = %s",
        (request.submission_id,),
    ).fetchone()
    assert row == ("v7",)


# --- Ticket 076: English hints in English classes (FR-85, D64) -----------------------


def in_english_class(conn: psycopg.Connection, request: ClaimedHintRequest) -> None:
    conn.execute(
        "UPDATE classes SET ui_language = 'en' "
        "WHERE id = (SELECT class_id FROM assignments WHERE id = %s)",
        (request.assignment_id,),
    )
    conn.commit()


def stored_version(conn: psycopg.Connection, submission_id: int) -> object:
    row = conn.execute(
        "SELECT prompt_version FROM hints WHERE submission_id = %s", (submission_id,)
    ).fetchone()
    assert row is not None
    return row[0]


def test_a_python_hint_in_an_english_class_uses_the_english_prompt(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    request = claim_with_reference(commited_conn)
    in_english_class(commited_conn, request)
    english = "For the input -5 2 the expected output is -3, but yours prints -4."
    llm = FakeLLM([llm_answer(hint=english)])

    with caplog.at_level(logging.INFO):
        request_hint(commited_conn, hint_settings, llm, request)

    [prompt] = llm.prompts
    assert prompt.system == load_templates("python-en-v3").system
    assert "write in English, never in Serbian" in prompt.system
    assert stored_version(commited_conn, request.submission_id) == "python-en-v3"
    # The row has the shape every hint has, and the student sees it.
    assert hint_rows(commited_conn, request.submission_id) == [
        (english, "negative", True, None, Decimal("0.0005600"), 1)
    ]
    shown = get_shown_hint(commited_conn, request.submission_id)
    assert shown is not None and shown.text == english
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "hint_stored"]
    fields = record.fields  # type: ignore[attr-defined]
    assert (fields["prompt_version"], fields["language"]) == ("python-en-v3", "python")


def test_a_python_hint_in_a_serbian_class_keeps_the_serbian_prompt(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    request = claim_with_reference(commited_conn)
    row = commited_conn.execute(
        "SELECT c.ui_language FROM classes c JOIN assignments a ON a.class_id = c.id "
        "WHERE a.id = %s",
        (request.assignment_id,),
    ).fetchone()
    assert row == ("sr",)
    llm = FakeLLM([llm_answer()])

    request_hint(commited_conn, hint_settings, llm, request)

    assert llm.prompts[0].system == load_templates("v7").system
    assert stored_version(commited_conn, request.submission_id) == "v7"


def test_an_english_class_without_an_english_prompt_gets_the_serbian_one(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    # NASM has no English prompt yet (FR-85): its hints stay Serbian.
    request = claim_nasm(commited_conn)
    in_english_class(commited_conn, request)
    llm = FakeLLM([llm_answer(hint="Pogledaj šta je u registru eax kad se vraćaš.")])

    request_hint(commited_conn, hint_settings, llm, request)

    assert llm.prompts[0].system == load_templates("nasm-v2").system
    assert stored_version(commited_conn, request.submission_id) == "nasm-v2"


def test_an_english_hint_with_a_line_of_code_is_stored_but_never_shown(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    request = claim_with_reference(commited_conn)
    in_english_class(commited_conn, request)
    leaky = "Change line 2 to print(a - b) so negative numbers come out right."
    llm = FakeLLM([llm_answer(hint=leaky)])

    request_hint(commited_conn, hint_settings, llm, request)

    row = commited_conn.execute(
        "SELECT prompt_version, leak_check_passed, leak_check_reason FROM hints "
        "WHERE submission_id = %s",
        (request.submission_id,),
    ).fetchone()
    assert row == ("python-en-v3", False, "long_code_line")
    assert get_shown_hint(commited_conn, request.submission_id) is None


def test_a_nasm_hint_with_an_instruction_is_stored_but_never_shown(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
) -> None:
    # FR-20 for assembly: an instruction with its operands is code.
    request = claim_nasm(commited_conn)
    leaky = "Pre nego što se program vrati dodaj xor eax, eax da izlazni kod bude nula."
    llm = FakeLLM([llm_answer(hint=leaky)])

    request_hint(commited_conn, hint_settings, llm, request)

    row = commited_conn.execute(
        "SELECT leak_check_passed, leak_check_reason FROM hints "
        "WHERE submission_id = %s",
        (request.submission_id,),
    ).fetchone()
    assert row == (False, "long_code_line")
    assert get_shown_hint(commited_conn, request.submission_id) is None


# --- Ticket 070: C and C++ hints (FR-84) ------------------------------------------------

C_CODE = """#include <stdio.h>

int main() {
    int n;
    scanf("%d", &n);
    printf("%d\\n", n);
    return 0;
}
"""


def claim_c(conn: psycopg.Connection, language: str) -> ClaimedHintRequest:
    request = claim_with_reference(conn, language=language)
    conn.execute(
        "UPDATE submissions SET code = %s WHERE id = %s",
        (C_CODE, request.submission_id),
    )
    conn.commit()
    return dataclasses.replace(request, code=C_CODE)


@pytest.mark.parametrize(("language", "version"), [("c", "c-v2"), ("cpp", "cpp-v2")])
def test_a_c_or_cpp_hint_uses_its_prompt_and_stores_its_version(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    caplog: pytest.LogCaptureFixture,
    language: str,
    version: str,
) -> None:
    request = claim_c(commited_conn, language)
    llm = FakeLLM([llm_answer(hint="Pogledaj šta program ispisuje u redu 6.")])

    with caplog.at_level(logging.INFO):
        request_hint(commited_conn, hint_settings, llm, request)

    [prompt] = llm.prompts
    assert prompt.system == load_templates(version).system
    # Numbered lines, as gcc's messages name them ("red 5").
    assert '  5 |     scanf("%d", &n);' in prompt.user
    row = commited_conn.execute(
        "SELECT h.prompt_version, h.leak_check_passed, s.language "
        "FROM hints h JOIN submissions s ON s.id = h.submission_id "
        "WHERE h.submission_id = %s",
        (request.submission_id,),
    ).fetchone()
    assert row == (version, True, language)
    assert get_shown_hint(commited_conn, request.submission_id) is not None
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "hint_stored"]
    fields = record.fields  # type: ignore[attr-defined]
    assert (fields["prompt_version"], fields["language"]) == (version, language)


@pytest.mark.parametrize("language", ["c", "cpp"])
@pytest.mark.parametrize("leaky", ["Dodaj i++ na kraj.", "Napiši long long s = 0;"])
def test_a_c_or_cpp_hint_with_code_is_stored_but_never_shown(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    language: str,
    leaky: str,
) -> None:
    # FR-20 for C and C++: a statement is code however short (the "c" leak rules).
    request = claim_c(commited_conn, language)
    llm = FakeLLM([llm_answer(hint=leaky)])

    request_hint(commited_conn, hint_settings, llm, request)

    row = commited_conn.execute(
        "SELECT text, leak_check_passed, leak_check_reason FROM hints "
        "WHERE submission_id = %s",
        (request.submission_id,),
    ).fetchone()
    assert row == (leaky, False, "long_code_line")
    assert get_shown_hint(commited_conn, request.submission_id) is None


def test_a_claimed_hint_request_carries_the_submission_language(
    commited_conn: psycopg.Connection,  # noqa: F811
    settings: Settings,  # noqa: F811
    failing_sandbox: FakeSandbox,
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.execute("UPDATE submissions SET language = 'fakelang'")
    commited_conn.commit()
    job = _claim(commited_conn)

    run_and_ask(commited_conn, with_language(settings, "fakelang", "v4"), job, llm=None)
    request = claim_hint_request(commited_conn, lease_s=60, window_s=60)

    assert request is not None
    assert request.language == "fakelang"


def test_a_stdin_prompt_is_never_built_from_a_web_assignment(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Ticket 058: the worker fails such a run before it has results, but a request
    # for it must still never put web cases into a stdin prompt.
    request = claim_with_reference(commited_conn)
    commited_conn.execute("UPDATE assignments SET test_file = %s", (NOTES_EXAMPLE,))
    commited_conn.commit()
    llm = FakeLLM([llm_answer()])

    with caplog.at_level(logging.INFO):
        request_hint(commited_conn, hint_settings, llm, request)

    assert llm.prompts == []
    assert hint_rows(commited_conn, request.submission_id) == []
    [record] = [
        r for r in caplog.records if getattr(r, "event", None) == "hint_skipped"
    ]
    assert record.fields["reason"] == "test_kind_mismatch"  # type: ignore[attr-defined]


# --- Ticket 081: the hint follows the student's choice (FR-87) ------------------------


@pytest.fixture
def both_failing(monkeypatch: pytest.MonkeyPatch) -> FakeSandbox:
    # Both visible cases of TEST_FILE fail.
    fake = FakeSandbox(
        {"small": _ran("small", "4\n", 7), "negative": _ran("negative", "-4\n", 11)}
    )
    monkeypatch.setattr("hintrun.worker.run_submission", fake)
    return fake


def hint_stored_fields(caplog: pytest.LogCaptureFixture) -> dict[str, object]:
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "hint_stored"]
    fields: dict[str, object] = record.fields  # type: ignore[attr-defined]
    return fields


@pytest.mark.parametrize(
    ("answered", "differs"), [("negative", False), ("small", True)]
)
def test_the_chosen_test_reaches_the_prompt_and_the_log_says_if_the_hint_is_about_it(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    both_failing: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
    answered: str,
    differs: bool,
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([llm_answer(related=answered)])

    with caplog.at_level(logging.INFO):
        run_and_ask(commited_conn, hint_settings, job, llm, HintChoice(test="negative"))

    [prompt] = llm.prompts
    # Every failing test is still listed, as context; the choice ends the prompt.
    assert "Failing test names:\nsmall\nnegative\n\nOutcome" in prompt.user
    assert prompt.user.endswith(f"{CHOICE_LEAD} this test:\nnegative\n")
    assert prompt.system == load_templates("v7").system
    # A hint about another test is still stored, and shown if the leak check passes.
    [row] = hint_rows(commited_conn, job.id)
    assert (row[1], row[2]) == (answered, True)
    fields = hint_stored_fields(caplog)
    assert fields["choice"] == "visible"
    assert fields["target_differs_from_choice"] is differs


@pytest.mark.parametrize(
    ("answered", "stored", "differs"),
    [("skriveni test 1", "secret", False), ("small", "small", True)],
)
def test_hidden_tests_as_the_choice_reach_the_prompt_only_as_aliases(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    answered: str,
    stored: str,
    differs: bool,
) -> None:
    sandbox = FakeSandbox(
        {"small": _ran("small", "4\n", 7), "secret": _ran("secret", "1\n", 7)}
    )
    monkeypatch.setattr("hintrun.worker.run_submission", sandbox)
    insert_submission(commited_conn, HIDDEN_TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([llm_answer(related=answered)])

    with caplog.at_level(logging.INFO):
        run_and_ask(commited_conn, hint_settings, job, llm, HintChoice(hidden=True))

    [prompt] = llm.prompts
    assert prompt.user.endswith(
        f"{CHOICE_LEAD} the hidden tests:\nskriveni test 1\n{HIDDEN_CHOICE_NOTE}\n"
    )
    assert "secret" not in prompt.user  # D39, with a choice too
    [row] = hint_rows(commited_conn, job.id)
    assert row[1] == stored
    fields = hint_stored_fields(caplog)
    assert fields["choice"] == "hidden"
    assert fields["target_differs_from_choice"] is differs


def test_without_a_choice_the_prompt_names_none_and_the_log_says_none(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    both_failing: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([llm_answer(related="small")])

    with caplog.at_level(logging.INFO):
        run_and_ask(commited_conn, hint_settings, job, llm)

    [prompt] = llm.prompts
    assert CHOICE_LEAD not in prompt.user
    assert "Failing test names:\nsmall\nnegative\n\nOutcome" in prompt.user
    fields = hint_stored_fields(caplog)
    assert fields["choice"] == "none"
    assert fields["target_differs_from_choice"] is None


def test_a_claimed_request_carries_the_stored_choice(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    both_failing: FakeSandbox,
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)

    run_and_ask(
        commited_conn, hint_settings, job, llm=None, choice=HintChoice(test="small")
    )
    request = claim_hint_request(commited_conn, lease_s=60, window_s=60)

    assert request is not None
    assert request.choice == HintChoice(test="small")


def test_a_failed_hint_with_a_choice_logs_no_difference(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    both_failing: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([LLMError("down")] * hint_settings.hints.max_attempts)

    with caplog.at_level(logging.INFO):
        run_and_ask(commited_conn, hint_settings, job, llm, HintChoice(test="small"))

    fields = hint_stored_fields(caplog)
    assert (fields["status"], fields["choice"]) == ("failed", "visible")
    assert fields["target_differs_from_choice"] is None


def test_a_prompt_from_before_the_choice_is_built_and_counted_without_it(
    commited_conn: psycopg.Connection,  # noqa: F811
    hint_settings: Settings,
    both_failing: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A rollback to v5: the prompt cannot name the choice, so the model's test is not
    # counted against it.
    rolled_back = with_language(hint_settings, "python", "v5")
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    llm = FakeLLM([llm_answer(related="small")])

    with caplog.at_level(logging.INFO):
        run_and_ask(commited_conn, rolled_back, job, llm, HintChoice(test="negative"))

    [prompt] = llm.prompts
    assert CHOICE_LEAD not in prompt.user
    fields = hint_stored_fields(caplog)
    assert (fields["prompt_version"], fields["choice"]) == ("v5", "visible")
    assert fields["target_differs_from_choice"] is None
