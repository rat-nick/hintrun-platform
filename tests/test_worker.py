import dataclasses
import json
import logging
import signal
import threading
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from db_helpers import insert_submission

from hintrun import worker
from hintrun.config import Settings, load_settings
from hintrun.db_queue import ClaimedJob, claim_job
from hintrun.runner import KillReason, RunRequest, RunResult
from hintrun.sandbox import ReadyContainers, SandboxError
from hintrun.worker import (
    UNKNOWN_LANGUAGE_REASON,
    RunnerGuard,
    claim_and_run_one,
    remove_ready_containers_on_stop,
    run_job,
)

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"
TEST_FILE = r"""
cases:
  - name: small
    input: "1 2\n"
    expected_output: "3\n"
  - name: negative
    input: "-5 2\n"
    expected_output: "-3\n"
"""
HIDDEN_TEST_FILE = r"""
cases:
  - name: small
    input: "1 2\n"
    expected_output: "3\n"
  - name: secret
    hidden: true
    input: "0 0\n"
    expected_output: "0\n"
"""


@pytest.fixture
def settings() -> Settings:
    return load_settings(REPO_CONFIG)


@pytest.fixture
def commited_conn(db_url: str) -> Iterator[psycopg.Connection]:
    conn = psycopg.connect(db_url)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.execute("TRUNCATE teachers, students CASCADE")
        conn.commit()
        conn.close()


def _ran(
    name: str,
    output: str,
    duration_ms: int,
    *,
    exit_code: int | None = 0,
    killed_by: KillReason | None = None,
) -> RunResult:
    return RunResult(
        name=name,
        output=output,
        stderr_tail="",
        exit_code=exit_code,
        duration_ms=duration_ms,
        killed_by=killed_by,
    )


class FakeSandbox:
    """Stands in for run_submission: answers every case by name, records the requests."""

    def __init__(self, results_by_name: dict[str, RunResult]):
        self.results_by_name = results_by_name
        self.requests: list[RunRequest] = []
        self.images: list[str] = []
        self.readies: list[object] = []

    def __call__(
        self, settings: object, image: str, request: RunRequest, ready: object = None
    ) -> list[RunResult]:
        self.requests.append(request)
        self.images.append(image)
        self.readies.append(ready)
        return [self.results_by_name[case.name] for case in request.cases]


def _default_results() -> dict[str, RunResult]:
    return {
        "small": _ran("small", "3\n", 7),
        "negative": _ran("negative", "-4\n", 11),  # the test file expects -3
    }


@pytest.fixture
def fake_sandbox(monkeypatch: pytest.MonkeyPatch) -> FakeSandbox:
    fake = FakeSandbox(_default_results())
    # Patched where the worker looks the name up.
    monkeypatch.setattr("hintrun.worker.run_submission", fake)
    return fake


def _claim(conn: psycopg.Connection) -> ClaimedJob:
    job = claim_job(conn, 60, 3)
    conn.commit()
    assert job is not None
    return job


def _submission(conn: psycopg.Connection, submission_id: int) -> tuple[str, str | None]:
    row = conn.execute(
        """
        SELECT status, error_reason
        FROM submissions
        WHERE id = %s
        """,
        (submission_id,),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def _results(
    conn: psycopg.Connection, submission_id: int
) -> list[tuple[str, str, int]]:
    rows = conn.execute(
        """
        SELECT test_name, outcome, duration_ms
        FROM test_results
        WHERE submission_id = %s
        ORDER BY test_name
        """,
        (submission_id,),
    ).fetchall()
    return [(row[0], row[1], row[2]) for row in rows]


def test_run_job_stores_judged_results_and_marks_done(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    run_job(commited_conn, settings, job)
    assert _submission(commited_conn, job.id) == ("done", None)
    assert _results(commited_conn, job.id) == [
        ("negative", "failed", 11),
        ("small", "passed", 7),
    ]


def test_run_job_stores_the_hidden_flag_and_stderr_of_each_case(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    insert_submission(commited_conn, HIDDEN_TEST_FILE)
    commited_conn.commit()
    fake_sandbox.results_by_name["secret"] = RunResult(
        name="secret",
        output="",
        stderr_tail="ValueError: bad input",
        exit_code=1,
        duration_ms=3,
        killed_by=None,
    )
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    rows = commited_conn.execute(
        """
        SELECT test_name, hidden, stderr_tail
        FROM test_results
        WHERE submission_id = %s
        ORDER BY test_name
        """,
        (job.id,),
    ).fetchall()
    assert rows == [
        ("secret", True, "ValueError: bad input"),
        ("small", False, ""),
    ]


def test_run_job_judges_a_nul_in_the_output_raw_and_stores_it_as_the_nul_symbol(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    """Ticket 067: storing a NUL raised psycopg.DataError, so the job failed for good."""
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    # Right apart from the NUL (a NASM write of the buffer with its terminator).
    fake_sandbox.results_by_name["small"] = RunResult(
        name="small",
        output="3\x00\n",
        stderr_tail="x\x00y\n",
        exit_code=0,
        duration_ms=7,
        killed_by=None,
    )
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    assert _submission(commited_conn, job.id) == ("done", None)
    rows = commited_conn.execute(
        """
        SELECT test_name, outcome, output, stderr_tail
        FROM test_results
        WHERE submission_id = %s
        ORDER BY test_name
        """,
        (job.id,),
    ).fetchall()
    assert rows == [
        ("negative", "failed", "-4\n", ""),
        ("small", "failed", "3␀\n", "x␀y\n"),
    ]


def test_run_job_stores_a_killed_case_with_its_kill_outcome(
    commited_conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSandbox(
        {
            "small": _ran("small", "", 1000, exit_code=None, killed_by="time"),
            "negative": _ran("negative", "-3\n", 5),
        }
    )
    monkeypatch.setattr("hintrun.worker.run_submission", fake)
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    assert _results(commited_conn, job.id) == [
        ("negative", "passed", 5),
        ("small", "tle", 1000),
    ]


def test_run_job_judges_the_measured_peak_against_the_assignments_limit(
    commited_conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # D49: the helper's assignment allows 128 MB. Right output over it is correct_mle,
    # wrong output over it stays failed; the peak is stored either way (FR-42).
    over_kb = 128 * 1024 + 1
    fake = FakeSandbox(
        {
            "small": dataclasses.replace(
                _ran("small", "3\n", 7), peak_memory_kb=over_kb
            ),
            "negative": dataclasses.replace(
                _ran("negative", "-4\n", 9), peak_memory_kb=over_kb
            ),
        }
    )
    monkeypatch.setattr("hintrun.worker.run_submission", fake)
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    rows = commited_conn.execute(
        "SELECT test_name, outcome, peak_memory_kb FROM test_results "
        "WHERE submission_id = %s ORDER BY test_name",
        (job.id,),
    ).fetchall()
    assert rows == [("negative", "failed", over_kb), ("small", "correct_mle", over_kb)]


def test_run_job_stores_the_limits_the_submission_ran_with(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    # FR-42: a later edit of the assignment must not change what this run was judged by.
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.execute("UPDATE assignments SET time_limit_ms = 1500")
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)
    commited_conn.execute(
        "UPDATE assignments SET time_limit_ms = 5000, memory_limit_mb = 16"
    )

    row = commited_conn.execute(
        "SELECT time_limit_ms, memory_limit_mb FROM submissions WHERE id = %s",
        (job.id,),
    ).fetchone()
    assert row == (1500, 128)


def test_run_job_runs_the_whole_submission_in_one_sandbox_call(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    [request] = fake_sandbox.requests
    # "print(1)" is the code insert_submission stores. Order follows the YAML.
    assert request.code == "print(1)"
    assert [(case.name, case.input) for case in request.cases] == [
        ("small", "1 2\n"),
        ("negative", "-5 2\n"),
    ]


def test_run_job_takes_the_limits_from_the_assignment_and_the_settings(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    insert_submission(commited_conn, TEST_FILE)  # the helper stores 1000 ms and 128 MB
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    [request] = fake_sandbox.requests
    assert request.time_limit_ms == 1000
    assert request.memory_limit_mb == 128
    assert request.output_limit_kb == settings.sandbox.output_limit_kb


def test_run_job_runs_each_submission_with_the_profile_of_its_language(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    # FR-51, FR-53: the submission's language picks the profile; the worker's code
    # names no language.
    nasm = settings.languages["nasm"].model_copy(update={"image": "img-nasm"})
    python = settings.languages["python"].model_copy(update={"image": "img-python"})
    settings = settings.model_copy(
        update={"languages": {"python": python, "nasm": nasm}}
    )
    nasm_id, _ = insert_submission(commited_conn, TEST_FILE, "; asm", "nasm")
    # A second attempt by the same student, in Python.
    commited_conn.execute(
        """
        INSERT INTO submissions (assignment_id, student_id, code, language)
        SELECT assignment_id, student_id, 'print(3)', 'python'
        FROM submissions WHERE id = %s
        """,
        (nasm_id,),
    )
    commited_conn.commit()

    first = _claim(commited_conn)
    run_job(commited_conn, settings, first)
    second = _claim(commited_conn)
    run_job(commited_conn, settings, second)

    assert (first.language, second.language) == ("nasm", "python")
    assert fake_sandbox.images == ["img-nasm", "img-python"]
    nasm_request, python_request = fake_sandbox.requests
    assert nasm_request.program == nasm.program()
    assert nasm_request.program.build_command is not None
    assert python_request.program == python.program()


def test_a_submission_in_a_language_without_a_profile_fails_without_running(
    commited_conn: psycopg.Connection,
    settings: Settings,
    fake_sandbox: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The profile was removed after the submission was made: a retry cannot help.
    submission_id, _ = insert_submission(commited_conn, TEST_FILE, language="fortran")
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    assert _submission(commited_conn, submission_id) == (
        "failed",
        UNKNOWN_LANGUAGE_REASON,
    )
    assert fake_sandbox.requests == []
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "job_failed"]
    assert record.fields["reason"] == "unknown_language"  # type: ignore[attr-defined]
    assert record.fields["language"] == "fortran"  # type: ignore[attr-defined]


@pytest.mark.parametrize("time_limit_ms", [300, 1000, 1500])
def test_run_job_sends_the_time_limit_in_milliseconds_unrounded(
    commited_conn: psycopg.Connection,
    settings: Settings,
    fake_sandbox: FakeSandbox,
    time_limit_ms: int,
) -> None:
    # The sandbox enforces exactly what the teacher set, so a page can show it (016).
    submission_id, _ = insert_submission(commited_conn, TEST_FILE)
    commited_conn.execute("UPDATE assignments SET time_limit_ms = %s", (time_limit_ms,))
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    [request] = fake_sandbox.requests
    assert request.time_limit_ms == time_limit_ms
    assert _submission(commited_conn, submission_id) == ("done", None)


def test_run_job_never_sends_expected_outputs_to_the_sandbox(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    # D23: expected outputs, like hidden flags, must never enter the container.
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    [request] = fake_sandbox.requests
    for case in request.cases:
        assert {field.name for field in dataclasses.fields(case)} == {"name", "input"}
    assert "expected" not in json.dumps(dataclasses.asdict(request))


@pytest.mark.usefixtures("fake_sandbox")
def test_run_job_fails_job_on_invalid_test_file(
    commited_conn: psycopg.Connection, settings: Settings
) -> None:
    # The helper's default test file, "cases: []", has no cases and is invalid.
    submission_id, _ = insert_submission(commited_conn)
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    # Fixed reason text: the parser's message would quote the teacher's test data.
    assert _submission(commited_conn, submission_id) == ("failed", "invalid test file")
    assert _results(commited_conn, submission_id) == []


def test_run_job_does_not_run_the_sandbox_for_an_invalid_test_file(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    insert_submission(commited_conn)
    commited_conn.commit()
    job = _claim(commited_conn)

    run_job(commited_conn, settings, job)

    assert fake_sandbox.requests == []


def test_run_job_leaves_job_running_when_sandbox_fails(
    commited_conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_sandbox(
        settings: object, image: str, request: RunRequest, ready: object = None
    ) -> list[RunResult]:
        raise SandboxError("docker is gone")

    monkeypatch.setattr("hintrun.worker.run_submission", failing_sandbox)
    submission_id, _ = insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)

    with pytest.raises(SandboxError):
        run_job(commited_conn, settings, job)
    commited_conn.rollback()  # what main's except block does

    # Neither done nor failed: the lease expires and the job is retried.
    assert _submission(commited_conn, submission_id) == ("running", None)
    assert _results(commited_conn, submission_id) == []


def test_run_job_discards_result_when_another_worker_reclaimed_the_job(
    commited_conn: psycopg.Connection,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    db_url: str,
) -> None:
    submission_id, _ = insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    fake = FakeSandbox(
        {
            "small": _ran("small", "3\n", 7),
            "negative": _ran("negative", "-3\n", 11),
        }
    )

    def sandbox_that_loses_the_lease(
        settings: object, image: str, request: RunRequest, ready: object = None
    ) -> list[RunResult]:
        # While this run is "in the sandbox", the lease expires and a second worker
        # claims the job: attempts goes up in the database (D25).
        other_worker = psycopg.connect(db_url)
        try:
            other_worker.execute(
                "UPDATE submissions SET attempts = attempts + 1 WHERE id = %s",
                (submission_id,),
            )
            other_worker.commit()
        finally:
            other_worker.close()
        return fake(settings, image, request)

    monkeypatch.setattr("hintrun.worker.run_submission", sandbox_that_loses_the_lease)

    run_job(commited_conn, settings, job)

    # The late result is dropped: the newer run owns the job.
    assert _submission(commited_conn, submission_id) == ("running", None)
    assert _results(commited_conn, submission_id) == []


# --- The thread's next container (NFR-18) ----------------------------------------------


class RecordingReady(ReadyContainers):
    """A thread's ready containers that start nothing: notes each call, and the
    submission's status at the moment the next container would be started."""

    def __init__(self, conn: psycopg.Connection, settings: Settings) -> None:
        super().__init__(settings.sandbox)
        self.conn = conn
        self.calls: list[str] = []
        self.statuses: list[str | None] = []

    def prepare(self) -> None:
        self.calls.append("prepare")
        row = self.conn.execute("SELECT status FROM submissions").fetchone()
        self.statuses.append(row[0] if row else None)

    def close(self) -> None:
        self.calls.append("close")


def quick_polling(settings: Settings) -> Settings:
    worker_settings = settings.worker.model_copy(update={"poll_interval_s": 0.01})
    return settings.model_copy(update={"worker": worker_settings})


def test_a_job_gets_the_threads_ready_container_and_the_next_starts_once_stored(
    commited_conn: psycopg.Connection, settings: Settings, fake_sandbox: FakeSandbox
) -> None:
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    ready = RecordingReady(commited_conn, settings)

    claim_and_run_one(commited_conn, settings, RunnerGuard([], ""), ready)

    assert fake_sandbox.readies == [ready]
    # Started once the results are stored, so it is never part of this job's wait.
    assert ready.calls == ["prepare"]
    assert ready.statuses == ["done"]


def test_an_idle_round_lets_an_old_ready_container_be_replaced(
    commited_conn: psycopg.Connection, settings: Settings
) -> None:
    ready = RecordingReady(commited_conn, settings)

    claim_and_run_one(
        commited_conn, quick_polling(settings), RunnerGuard([], ""), ready
    )

    assert ready.calls == ["prepare"]


def test_no_container_is_started_once_another_thread_found_a_stale_image(
    commited_conn: psycopg.Connection, settings: Settings
) -> None:
    ready = RecordingReady(commited_conn, settings)
    guard = RunnerGuard([], "")
    guard.stopped.set()  # another job thread's run found a runner mismatch

    claim_and_run_one(commited_conn, quick_polling(settings), guard, ready)

    assert ready.calls == []


def test_stopping_the_worker_removes_its_ready_containers_then_dies_of_the_signal(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    removed: list[str] = []
    killed: list[int] = []
    stopping = threading.Event()
    monkeypatch.setattr(worker, "STOPPING", stopping)

    def remove() -> int:
        # The threads were told first: none claims a job the process would cut off.
        removed.append("ready" if stopping.is_set() else "before the stop event")
        return 2

    monkeypatch.setattr("hintrun.worker.remove_ready_containers", remove)
    monkeypatch.setattr(
        "hintrun.worker.os.kill", lambda pid, signum: killed.append(signum)
    )
    before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        remove_ready_containers_on_stop()
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)

        handler(signal.SIGTERM, None)

        assert removed == ["ready"]
        [line] = [
            r for r in caplog.records if getattr(r, "event", None) == "worker_stopping"
        ]
        assert line.fields == {"signal": "SIGTERM", "removed": 2}  # type: ignore[attr-defined]
        assert line.dropped == []  # type: ignore[attr-defined]
        assert killed == [signal.SIGTERM]
        # The default action again, for both: the signal sent above ends the process,
        # and a Ctrl-C during the cleanup cannot enter the handler a second time.
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
        assert signal.getsignal(signal.SIGINT) == signal.SIG_DFL
    finally:
        for signum, handler in before.items():
            signal.signal(signum, handler)


def test_a_stopping_worker_claims_no_more_jobs(
    commited_conn: psycopg.Connection,
    settings: Settings,
    fake_sandbox: FakeSandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submission_id, _ = insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    stopping = threading.Event()
    stopping.set()
    monkeypatch.setattr(worker, "STOPPING", stopping)
    ready = RecordingReady(commited_conn, settings)

    claim_and_run_one(commited_conn, settings, RunnerGuard([], ""), ready)

    # Left queued for the next start, not claimed and cut off: no attempt is lost.
    assert _submission(commited_conn, submission_id) == ("queued", None)
    assert fake_sandbox.requests == []
    assert ready.calls == []


@pytest.mark.parametrize("took_ready", [True, False])
def test_run_ms_is_logged_with_whether_the_run_had_a_ready_container(
    commited_conn: psycopg.Connection,
    settings: Settings,
    fake_sandbox: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
    took_ready: bool,
) -> None:
    caplog.set_level(logging.INFO)
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()
    job = _claim(commited_conn)
    ready = RecordingReady(commited_conn, settings)
    ready.last_take_was_ready = took_ready  # what take() said inside run_submission

    run_job(commited_conn, settings, job, ready)

    [line] = [r for r in caplog.records if getattr(r, "event", None) == "job_finished"]
    assert line.fields["ready_container"] is took_ready  # type: ignore[attr-defined]
    assert "run_ms" in line.fields  # type: ignore[attr-defined]
    assert line.dropped == []  # type: ignore[attr-defined]


def test_a_run_without_ready_containers_is_logged_as_cold(
    commited_conn: psycopg.Connection,
    settings: Settings,
    fake_sandbox: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    insert_submission(commited_conn, TEST_FILE)
    commited_conn.commit()

    run_job(commited_conn, settings, _claim(commited_conn))

    [line] = [r for r in caplog.records if getattr(r, "event", None) == "job_finished"]
    assert line.fields["ready_container"] is False  # type: ignore[attr-defined]
