"""Reference checks (FR-82): a save queues one, the worker runs the teacher's solution
against every case after the waiting submissions, and nothing of it reaches the
student-side tables."""

import itertools
import logging
import threading
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from db_helpers import insert_student, insert_teacher
from flask_apps import SHOP_TEST_FILE
from psycopg.types.json import Jsonb
from sandbox_helpers import REPO_CONFIG
from test_runner_version import GuardWithFakeCheck, event_fields, rejecting_sandbox
from test_worker import TEST_FILE, FakeSandbox, RecordingReady, _ran
from test_worker_web import RIGHT_ANSWERS as WEB_ANSWERS
from test_worker_web import FakeSandbox as WebSandbox
from test_worker_web import _answer as web_answer
from test_worker_web import _line as web_line

from hintrun import worker
from hintrun.config import Settings, load_settings
from hintrun.db_assignments import AssignmentRecord, insert_assignment
from hintrun.db_queue import INVALID_TEST_FILE
from hintrun.reference_checks import (
    ClaimedReferenceCheck,
    abandon_exhausted_reference_checks,
    claim_reference_check,
    get_reference_check,
    queue_reference_check,
)
from hintrun.results import NUL_SYMBOL, stored_text
from hintrun.runner import RunRequest, RunResult
from hintrun.sandbox import RunnerMismatch
from hintrun.teacher_db import copy_assignment, update_assignment
from hintrun.worker import (
    MAX_ATTEMPTS_REASON,
    UNKNOWN_LANGUAGE_REASON,
    RunnerGuard,
    claim_and_run_one,
    run_reference_check,
)

REFERENCE = "a, b = map(int, input().split())\nprint(a + b)\n"
LEASE_S = 60
MAX_ATTEMPTS = 3
# The fake sandbox's answers when the solution is right for both cases of TEST_FILE.
RIGHT_ANSWERS = {
    "small": _ran("small", "3\n", 7),
    "negative": _ran("negative", "-3\n", 9),
}


@pytest.fixture
def settings() -> Settings:
    return load_settings(REPO_CONFIG)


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


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> FakeSandbox:
    fake = FakeSandbox(dict(RIGHT_ANSWERS))
    monkeypatch.setattr(worker, "run_submission", fake)
    return fake


def new_assignment(
    conn: psycopg.Connection,
    reference: str | None = REFERENCE,
    *,
    test_file: str = TEST_FILE,
    language: str = "python",
) -> AssignmentRecord:
    record = insert_assignment(
        conn,
        new_class(conn),
        "Zbir",
        "Saberi dva broja.",
        reference,
        test_file,
        1000,
        64,
        reference_language=language,
    )
    conn.commit()
    return record


_class_codes = itertools.count()


def new_class(conn: psycopg.Connection) -> int:
    """A class of the test's one teacher, with a code no other class has."""
    teacher = conn.execute("SELECT id FROM teachers LIMIT 1").fetchone()
    teacher_id = int(teacher[0]) if teacher else insert_teacher(conn)
    row = conn.execute(
        "INSERT INTO classes (teacher_id, name, class_code) VALUES (%s, 'I-1', %s) "
        "RETURNING id",
        (teacher_id, f"{next(_class_codes):010d}"),
    ).fetchone()
    assert row is not None
    return int(row[0])


def queue_submission(conn: psycopg.Connection) -> int:
    """A queued submission to an assignment without a reference solution."""
    assignment = new_assignment(conn, None)
    row = conn.execute(
        "INSERT INTO submissions (assignment_id, student_id, code) "
        "VALUES (%s, %s, 'print(3)') RETURNING id",
        (
            assignment.id,
            insert_student(conn, f"2526-1a-{next(_class_codes) % 100:02d}"),
        ),
    ).fetchone()
    assert row is not None
    return int(row[0])


def check_row(conn: psycopg.Connection, assignment_id: int) -> dict[str, Any] | None:
    cur = conn.execute(
        """
        SELECT id, status, attempts, error_reason, code, language, test_file,
               time_limit_ms, memory_limit_mb, results
        FROM reference_checks WHERE assignment_id = %s
        """,
        (assignment_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    assert cur.description is not None
    return dict(zip([c.name for c in cur.description], row, strict=True))


def claimed_check(conn: psycopg.Connection) -> ClaimedReferenceCheck:
    check = claim_reference_check(conn, LEASE_S, MAX_ATTEMPTS)
    conn.commit()
    assert check is not None
    return check


def save(conn: psycopg.Connection, assignment_id: int, reference: str | None) -> None:
    assert update_assignment(
        conn,
        assignment_id,
        title="Zbir",
        description="Saberi dva broja.",
        reference_solution=reference,
        time_limit_ms=2000,
        memory_limit_mb=32,
        test_file=None,
        editor_completion=False,
        hints_enabled=True,
        lesson_date=None,
    )
    conn.commit()


# --- queued with the save --------------------------------------------------------------


def test_creating_an_assignment_with_a_reference_solution_queues_a_check_of_it(
    conn: psycopg.Connection,
) -> None:
    record = new_assignment(conn)

    row = check_row(conn, record.id)
    assert row is not None
    assert row["status"] == "queued" and row["attempts"] == 0
    assert (row["code"], row["language"], row["test_file"]) == (
        REFERENCE,
        "python",
        TEST_FILE,
    )
    assert (row["time_limit_ms"], row["memory_limit_mb"]) == (1000, 64)
    assert row["results"] is None


@pytest.mark.parametrize("reference", [None, "", "  \n\t"])
def test_an_assignment_without_a_reference_solution_gets_no_check(
    conn: psycopg.Connection, reference: str | None
) -> None:
    record = new_assignment(conn, reference)

    assert check_row(conn, record.id) is None


def test_a_check_is_queued_in_the_transaction_of_the_save(
    conn: psycopg.Connection,
) -> None:
    class_id = new_class(conn)
    conn.commit()
    record = insert_assignment(
        conn, class_id, "Zbir", "", REFERENCE, TEST_FILE, 1000, 64
    )
    conn.rollback()

    assert check_row(conn, record.id) is None


def test_a_new_save_replaces_the_check_with_a_queued_one_of_the_saved_values(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    record = new_assignment(conn)
    run_reference_check(conn, settings, claimed_check(conn))
    first = check_row(conn, record.id)
    assert first is not None and first["status"] == "done"

    save(conn, record.id, "print(3)\n")

    row = check_row(conn, record.id)
    assert row is not None
    assert row["id"] != first["id"]
    assert (row["status"], row["attempts"], row["results"]) == ("queued", 0, None)
    assert (row["code"], row["time_limit_ms"], row["memory_limit_mb"]) == (
        "print(3)\n",
        2000,
        32,
    )


def test_saving_without_a_reference_solution_deletes_the_check(
    conn: psycopg.Connection,
) -> None:
    record = new_assignment(conn)

    save(conn, record.id, "   ")

    assert check_row(conn, record.id) is None


def test_a_copy_gets_its_own_queued_check_and_the_source_keeps_its_own(
    conn: psycopg.Connection,
) -> None:
    record = new_assignment(conn)
    source_check = check_row(conn, record.id)
    target_class = new_class(conn)

    copy_id = copy_assignment(conn, record.id, target_class)
    conn.commit()

    assert copy_id is not None
    copied = check_row(conn, copy_id)
    assert copied is not None and copied["status"] == "queued"
    assert copied["code"] == REFERENCE
    assert check_row(conn, record.id) == source_check


def test_a_copy_without_a_reference_solution_gets_no_check(
    conn: psycopg.Connection,
) -> None:
    record = new_assignment(conn, None)
    copy_id = copy_assignment(conn, record.id, new_class(conn))
    conn.commit()

    assert copy_id is not None and check_row(conn, copy_id) is None


def test_deleting_the_assignment_deletes_its_check(conn: psycopg.Connection) -> None:
    record = new_assignment(conn)

    conn.execute("DELETE FROM assignments WHERE id = %s", (record.id,))
    conn.commit()

    assert check_row(conn, record.id) is None


# --- claiming -----------------------------------------------------------------------


def test_a_waiting_submission_is_claimed_before_a_check(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    record = new_assignment(conn)  # its check is queued first, so it is older
    submission_id = queue_submission(conn)
    conn.commit()
    guard = RunnerGuard([], "")

    claim_and_run_one(conn, settings, guard)

    status = conn.execute(
        "SELECT status FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert status == ("done",)
    row = check_row(conn, record.id)
    assert row is not None and row["status"] == "queued"

    claim_and_run_one(conn, settings, guard)

    row = check_row(conn, record.id)
    assert row is not None and row["status"] == "done"


def test_a_claimed_check_is_skipped_by_another_claim(conn: psycopg.Connection) -> None:
    new_assignment(conn)
    claimed_check(conn)

    assert claim_reference_check(conn, LEASE_S, MAX_ATTEMPTS) is None


def test_a_check_whose_lease_expired_is_claimed_again(
    conn: psycopg.Connection,
) -> None:
    record = new_assignment(conn)
    first = claimed_check(conn)
    conn.execute(
        "UPDATE reference_checks SET locked_until = NOW() - interval '1 second'"
    )
    conn.commit()

    again = claimed_check(conn)

    assert (again.id, again.assignment_id) == (first.id, record.id)
    assert again.attempts == first.attempts + 1


def test_a_check_out_of_attempts_is_failed_not_claimed(
    conn: psycopg.Connection,
) -> None:
    record = new_assignment(conn)
    conn.execute(
        """UPDATE reference_checks SET status = 'running', attempts = %s,
        locked_until = NOW() - interval '1 second'""",
        (MAX_ATTEMPTS,),
    )
    conn.commit()

    abandoned = abandon_exhausted_reference_checks(
        conn, MAX_ATTEMPTS_REASON, MAX_ATTEMPTS
    )
    conn.commit()

    assert [(a.assignment_id, a.attempts) for a in abandoned] == [
        (record.id, MAX_ATTEMPTS)
    ]
    assert claim_reference_check(conn, LEASE_S, MAX_ATTEMPTS) is None
    row = check_row(conn, record.id)
    assert row is not None
    assert (row["status"], row["error_reason"]) == ("failed", MAX_ATTEMPTS_REASON)


def test_an_abandoned_check_is_logged(
    conn: psycopg.Connection, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    record = new_assignment(conn)
    conn.execute(
        """UPDATE reference_checks SET status = 'running', attempts = 3,
        locked_until = NOW() - interval '1 second'"""
    )
    conn.commit()
    caplog.set_level(logging.INFO)
    quick = settings.model_copy(
        update={"worker": settings.worker.model_copy(update={"poll_interval_s": 0.01})}
    )

    claim_and_run_one(conn, quick, RunnerGuard([], ""))

    row = check_row(conn, record.id)
    assert row is not None
    assert event_fields(caplog, "reference_check_abandoned") == {
        "check_id": row["id"],
        "assignment_id": record.id,
        "attempts": 3,
        "reason": "max_attempts",
    }


def test_a_check_found_with_a_sandbox_mismatch_goes_back_uncharged(
    conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(worker, "run_submission", rejecting_sandbox)
    guard = GuardWithFakeCheck(RunnerMismatch("label_differs", "0" * 12))
    record = new_assignment(conn)
    caplog.set_level(logging.INFO)

    claim_and_run_one(conn, settings, guard)

    row = check_row(conn, record.id)
    assert row is not None and (row["status"], row["attempts"]) == ("queued", 0)
    assert event_fields(caplog, "reference_check_released") == {
        "check_id": row["id"],
        "assignment_id": record.id,
        "reason": "sandbox_image_mismatch",
    }
    assert not [r for r in caplog.records if getattr(r, "event", "") == "job_released"]


def test_a_second_thread_claims_no_check_while_one_is_in_flight(
    conn: psycopg.Connection, settings: Settings, db_url: str
) -> None:
    first = new_assignment(conn)
    second = new_assignment(conn)
    quick = settings.model_copy(
        update={"worker": settings.worker.model_copy(update={"poll_interval_s": 0.01})}
    )
    seen_during_run: list[str | None] = []

    def sandbox_that_lets_another_thread_try(
        sandbox_settings: object, image: str, request: RunRequest, ready: object = None
    ) -> list[RunResult]:
        other = psycopg.connect(db_url)
        try:
            thread = threading.Thread(
                target=claim_and_run_one, args=(other, quick, RunnerGuard([], ""))
            )
            thread.start()
            thread.join()
            row = check_row(other, second.id)
            seen_during_run.append(None if row is None else row["status"])
        finally:
            other.close()
        return [RIGHT_ANSWERS[case.name] for case in request.cases]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(worker, "run_submission", sandbox_that_lets_another_thread_try)
        claim_and_run_one(conn, quick, RunnerGuard([], ""))

    assert seen_during_run == ["queued"]
    done = check_row(conn, first.id)
    assert done is not None and done["status"] == "done"
    # Once the first check has ended, the next round takes the second.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(worker, "run_submission", FakeSandbox(dict(RIGHT_ANSWERS)))
        claim_and_run_one(conn, quick, RunnerGuard([], ""))
    row = check_row(conn, second.id)
    assert row is not None and row["status"] == "done"


def test_a_thread_with_nothing_to_claim_leaves_no_transaction_open(
    conn: psycopg.Connection, settings: Settings
) -> None:
    quick = settings.model_copy(
        update={"worker": settings.worker.model_copy(update={"poll_interval_s": 0.01})}
    )

    claim_and_run_one(conn, quick, RunnerGuard([], ""))

    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


# --- running ------------------------------------------------------------------------


def test_a_right_solution_stores_every_case_as_passed(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    record = new_assignment(conn)

    run_reference_check(conn, settings, claimed_check(conn))

    check = get_reference_check(conn, record.id)
    assert check is not None and check.status == "done"
    assert [(r.name, r.outcome) for r in check.results] == [
        ("small", "passed"),
        ("negative", "passed"),
    ]
    # The check's own limits and the profile of its language, like a submission.
    (request,) = sandbox.requests
    assert (request.time_limit_ms, request.memory_limit_mb) == (1000, 64)
    assert request.code == REFERENCE
    assert sandbox.images == [settings.languages["python"].image]


def test_a_wrong_expected_output_fails_that_case_with_the_actual_output(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    sandbox.results_by_name["negative"] = _ran("negative", "-4\n", 11)
    record = new_assignment(conn)

    run_reference_check(conn, settings, claimed_check(conn))

    check = get_reference_check(conn, record.id)
    assert check is not None
    failed = check.results[1]
    assert (failed.name, failed.outcome, failed.output) == (
        "negative",
        "failed",
        "-4\n",
    )
    assert (failed.hidden, failed.duration_ms) == (False, 11)


def test_a_killed_case_keeps_its_kill_outcome(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    sandbox.results_by_name["small"] = _ran(
        "small", "", 1000, exit_code=None, killed_by="time"
    )
    record = new_assignment(conn)

    run_reference_check(conn, settings, claimed_check(conn))

    check = get_reference_check(conn, record.id)
    assert check is not None
    assert [r.outcome for r in check.results] == ["tle", "passed"]


def test_a_solution_that_prints_a_nul_character_finishes_done(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    sandbox.results_by_name["small"] = RunResult(
        name="small",
        output="a\0b\n",
        stderr_tail="x\0y\n",
        exit_code=0,
        duration_ms=7,
        killed_by=None,
    )
    record = new_assignment(conn)

    run_reference_check(conn, settings, claimed_check(conn))

    check = get_reference_check(conn, record.id)
    assert check is not None and check.status == "done"
    small = check.results[0]
    assert (small.outcome, small.output) == ("failed", f"a{NUL_SYMBOL}b\n")
    assert small.stderr_tail == f"x{NUL_SYMBOL}y\n"


def test_stored_text_shows_each_nul_as_the_nul_symbol() -> None:
    assert stored_text("a\0b\0") == "a␀b␀"
    assert stored_text("plain") == "plain"


def test_outputs_are_stored_cut_to_the_page_limit_and_marked(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    limit = settings.submissions.result_output_max_chars
    sandbox.results_by_name["small"] = RunResult(
        name="small",
        output="o" * (limit + 500),
        stderr_tail="s" * (limit + 10) + "END\n",
        exit_code=0,
        duration_ms=7,
        killed_by=None,
    )
    record = new_assignment(conn)

    run_reference_check(conn, settings, claimed_check(conn))

    check = get_reference_check(conn, record.id)
    assert check is not None
    small, negative = check.results
    assert (small.output, small.output_cut) == ("o" * limit, True)
    assert small.stderr_tail is not None and len(small.stderr_tail) == limit
    assert small.stderr_tail.endswith("END\n")  # a tail keeps its end
    assert (negative.output, negative.output_cut) == ("-3\n", False)


def test_a_web_answer_line_is_cut_only_past_its_own_cap(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = settings.reference_checks.http_answer_max_chars
    assert cap > settings.submissions.result_output_max_chars
    long_answer = web_line(web_answer(200, "x" * cap))
    answers = {**WEB_ANSWERS, "bez kljuca": long_answer}
    monkeypatch.setattr(worker, "run_submission", WebSandbox(answers))
    record = new_assignment(
        conn, "from flask import Flask", test_file=SHOP_TEST_FILE, language="flask"
    )

    run_reference_check(conn, settings, claimed_check(conn))

    check = get_reference_check(conn, record.id)
    assert check is not None
    by_name = {r.name: r for r in check.results}
    assert by_name["bez kljuca"].output == long_answer[:cap]
    assert by_name["bez kljuca"].output_cut
    assert not by_name["registracija"].output_cut


def test_a_stored_case_without_optional_keys_still_loads(
    conn: psycopg.Connection,
) -> None:
    record = new_assignment(conn)
    case = {"name": "small", "outcome": "passed", "output": "3\n", "duration_ms": 7}
    conn.execute(
        "UPDATE reference_checks SET status = 'done', results = %s",
        (Jsonb([case]),),
    )
    conn.commit()

    check = get_reference_check(conn, record.id)

    assert check is not None
    (loaded,) = check.results
    assert (loaded.stderr_tail, loaded.hidden, loaded.output_cut) == (
        None,
        False,
        False,
    )
    assert loaded.peak_memory_kb is None


def test_a_web_reference_solution_is_judged_by_its_requests(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {**WEB_ANSWERS, "bez kljuca": web_line(web_answer(200, "[]"))}
    web_sandbox = WebSandbox(answers)
    monkeypatch.setattr(worker, "run_submission", web_sandbox)
    record = new_assignment(
        conn, "from flask import Flask", test_file=SHOP_TEST_FILE, language="flask"
    )

    run_reference_check(conn, settings, claimed_check(conn))

    check = get_reference_check(conn, record.id)
    assert check is not None and check.status == "done"
    outcomes = {r.name: r.outcome for r in check.results}
    assert outcomes.pop("bez kljuca") == "failed"
    assert set(outcomes.values()) == {"passed"}
    # The harness's answer is kept whole, so a page can show the responses.
    by_name = {r.name: r.output for r in check.results}
    assert by_name["registracija"] == WEB_ANSWERS["registracija"]
    assert len(web_sandbox.requests) == 1


def test_database_sql_confirmed_broken_on_the_host_fails_the_check(
    conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(worker, "run_submission", WebSandbox({}, exit_code=3))

    def sql_fails(*args: object, **kwargs: object) -> None:
        raise ValueError("no such table")

    monkeypatch.setattr(worker, "check_database_sql", sql_fails)
    record = new_assignment(
        conn, "from flask import Flask", test_file=SHOP_TEST_FILE, language="flask"
    )
    caplog.set_level(logging.INFO)

    run_reference_check(conn, settings, claimed_check(conn))

    row = check_row(conn, record.id)
    assert row is not None
    assert (row["status"], row["error_reason"]) == ("failed", INVALID_TEST_FILE)
    fields = event_fields(caplog, "reference_check_failed")
    assert fields["reason"] == "invalid_test_file"
    assert fields["case_durations_ms"] == [190] * 6


def test_a_run_of_an_outdated_version_is_discarded_and_the_new_check_stays(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    record = new_assignment(conn)
    outdated = claimed_check(conn)
    save(conn, record.id, "print(3)\n")  # saved again while the check runs
    caplog.set_level(logging.INFO)

    run_reference_check(conn, settings, outdated)

    # The run happened, so the log keeps its cases even though the row does not.
    fields = event_fields(caplog, "reference_check_discarded")
    assert fields["reason"] == "replaced_or_lease_lost"
    assert fields["case_outcomes"] == ["passed", "passed"]
    assert fields["case_durations_ms"] == [7, 9]

    row = check_row(conn, record.id)
    assert row is not None
    assert row["id"] != outdated.id
    assert (row["status"], row["results"], row["code"]) == (
        "queued",
        None,
        "print(3)\n",
    )


def test_a_language_without_a_profile_fails_the_check_and_not_the_worker(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    record = new_assignment(conn, language="cobol")
    guard = RunnerGuard([], "")

    claim_and_run_one(conn, settings, guard)

    row = check_row(conn, record.id)
    assert row is not None
    assert (row["status"], row["error_reason"]) == ("failed", UNKNOWN_LANGUAGE_REASON)
    assert sandbox.requests == []
    # The next submission still runs.
    submission_id = queue_submission(conn)
    conn.commit()
    claim_and_run_one(conn, settings, guard)
    status = conn.execute(
        "SELECT status FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert status == ("done",)


def test_a_broken_test_file_fails_the_check_without_running(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    record = new_assignment(conn, test_file="cases: [")
    caplog.set_level(logging.INFO)

    claim_and_run_one(conn, settings, RunnerGuard([], ""))

    row = check_row(conn, record.id)
    assert row is not None
    assert (row["status"], row["error_reason"]) == ("failed", INVALID_TEST_FILE)
    assert sandbox.requests == []
    fields = event_fields(caplog, "reference_check_failed")
    assert (fields["reason"], fields["attempts"]) == ("invalid_test_file", 1)
    assert isinstance(fields["queue_wait_ms"], int)


STUDENT_SIDE_TABLES = ("submissions", "test_results", "hints", "hint_ratings")


def row_counts(conn: psycopg.Connection) -> dict[str, int]:
    counts = {}
    for table in STUDENT_SIDE_TABLES:
        row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608 - fixed names
        assert row is not None
        counts[table] = int(row[0])
    return counts


def test_a_finished_check_leaves_the_student_side_tables_unchanged(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    queue_submission(conn)  # one row of each, so a change would show
    conn.commit()
    claim_and_run_one(conn, settings, RunnerGuard([], ""))
    record = new_assignment(conn)
    before = row_counts(conn)

    claim_and_run_one(conn, settings, RunnerGuard([], ""))

    check = check_row(conn, record.id)
    assert check is not None and check["status"] == "done"
    assert row_counts(conn) == before


def test_a_finished_check_logs_every_case_without_code_or_outputs(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sandbox.results_by_name["negative"] = _ran("negative", "SECRET_OUTPUT\n", 11)
    record = new_assignment(conn, "print('SECRET_CODE')\n")
    caplog.set_level(logging.INFO)

    claim_and_run_one(conn, settings, RunnerGuard([], ""))

    fields = event_fields(caplog, "reference_check_finished")
    check = check_row(conn, record.id)
    assert check is not None
    assert fields["check_id"] == check["id"]
    assert fields["assignment_id"] == record.id
    assert fields["case_outcomes"] == ["passed", "failed"]
    assert fields["case_durations_ms"] == [7, 11]
    assert (fields["passed"], fields["total"]) == (1, 2)
    assert {"queue_wait_ms", "run_ms", "total_ms"} <= fields.keys()
    assert not [r for r in caplog.records if getattr(r, "dropped", None)]
    for secret in ("SECRET_CODE", "SECRET_OUTPUT", "small", "negative", "-3"):
        assert secret not in caplog.text
    assert fields["ready_container"] is False  # no ready containers given


def test_a_check_run_in_a_ready_container_says_so_with_its_run_ms(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    new_assignment(conn)
    caplog.set_level(logging.INFO)
    ready = RecordingReady(conn, settings)
    ready.last_take_was_ready = True  # what take() said inside run_submission

    claim_and_run_one(conn, settings, RunnerGuard([], ""), ready)

    fields = event_fields(caplog, "reference_check_finished")
    assert fields["ready_container"] is True
    assert "run_ms" in fields


# --- the real sandbox ---------------------------------------------------------------


@pytest.mark.malicious
def test_the_sandbox_judges_a_reference_solution_like_a_submission(
    conn: psycopg.Connection, settings: Settings, sandbox_owner_label: str
) -> None:
    wrong_expectation = TEST_FILE.replace('"-3\\n"', '"-4\\n"')
    assert wrong_expectation != TEST_FILE
    sandbox_settings = settings.sandbox.model_copy(
        update={"owner_label": sandbox_owner_label}
    )
    real = settings.model_copy(update={"sandbox": sandbox_settings})
    right = new_assignment(conn)
    wrong = new_assignment_in_new_class(conn, wrong_expectation)

    run_reference_check(conn, real, claimed_check(conn))
    run_reference_check(conn, real, claimed_check(conn))

    right_check = get_reference_check(conn, right.id)
    assert right_check is not None
    assert [r.outcome for r in right_check.results] == ["passed", "passed"]
    wrong_check = get_reference_check(conn, wrong.id)
    assert wrong_check is not None
    assert [(r.outcome, r.output) for r in wrong_check.results] == [
        ("passed", "3\n"),
        ("failed", "-3\n"),
    ]


def new_assignment_in_new_class(
    conn: psycopg.Connection, test_file: str
) -> AssignmentRecord:
    record = insert_assignment(
        conn,
        new_class(conn),
        "Zbir",
        "",
        REFERENCE,
        test_file,
        1000,
        64,
    )
    conn.commit()
    return record


def test_queueing_twice_keeps_one_check(conn: psycopg.Connection) -> None:
    record = new_assignment(conn)

    assert queue_reference_check(conn, record.id)
    conn.commit()

    count = conn.execute(
        "SELECT count(*) FROM reference_checks WHERE assignment_id = %s", (record.id,)
    ).fetchone()
    assert count == (1,)
