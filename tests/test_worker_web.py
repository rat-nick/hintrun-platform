"""The worker on web assignments (FR-74, FR-75, ticket 058), with a fake sandbox.

The real image runs the same files in test_sandbox_flask.py.
"""

import json
import logging
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from db_helpers import insert_submission
from flask_apps import SHOP_TEST_FILE
from test_worker_hints import llm_answer, run_and_ask

from hintrun.config import Settings, load_settings
from hintrun.db_queue import INVALID_TEST_FILE, ClaimedJob, claim_job
from hintrun.fake_llm import FakeLLM
from hintrun.prompt_builder import load_templates
from hintrun.runner import RunRequest, RunResult
from hintrun.testcases import SQL_RECHECK_TIMEOUT_S, SqlCheckUnconfirmedError
from hintrun.worker import TEST_KIND_MISMATCH_REASON, run_job

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"
STDIN_TEST_FILE = """cases:
  - {name: small, input: "1 2\\n", expected_output: "3\\n"}
"""
# What the shop's cases expect and never send: none of it may enter the sandbox.
EXPECTED_ONLY = ["registrovan", "nedostaje kljuc", "expect", "rows", "application/json"]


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


def _answer(status: int, text: str = "", **headers: list[str]) -> dict[str, object]:
    return {"status": status, "headers": headers, "text": text}


def _line(*responses: dict[str, object], db_rows: object = None) -> str:
    return (
        json.dumps(
            {
                "responses": list(responses),
                "db_rows": db_rows,
                "db_error": None,
                "truncated": False,
            }
        )
        + "\n"
    )


# What a correct shop app answers, case by case (tests/flask_apps.py SHOP_APP).
JSON = {"Content-Type": ["application/json"]}
RIGHT_ANSWERS = {
    "prijava pa profil": _line(
        _answer(302, Location=["/me"]),
        _answer(200, '{"admin": false, "username": "ana"}'),
    ),
    "profil bez prijave": _line(_answer(401)),
    "bez kljuca": _line(_answer(401, '{"error": "nedostaje kljuc"}')),
    "kljuc i limit": _line(
        {
            "status": 200,
            "headers": JSON,
            "text": '[{"name": "olovka", "price": 50.0},'
            ' {"name": "sveska", "price": 120.5}]',
        }
    ),
    "registracija": _line(
        _answer(201, "registrovan"),
        db_rows=[["ana", "tajna123"], ["maja", "lozinka1"]],
    ),
    "kratka lozinka": _line(_answer(400), db_rows=[["ana"]]),
}


class FakeSandbox:
    """Answers every case from a table by name, records the requests."""

    def __init__(self, outputs: dict[str, str], exit_code: int = 0) -> None:
        self.outputs = outputs
        self.exit_code = exit_code
        self.stderr_tail = ""
        self.requests: list[RunRequest] = []

    def __call__(
        self, settings: object, image: str, request: RunRequest, ready: object = None
    ) -> list[RunResult]:
        self.requests.append(request)
        return [
            RunResult(
                name=case.name,
                output=self.outputs.get(case.name, ""),
                stderr_tail=self.stderr_tail,
                exit_code=self.exit_code,
                duration_ms=190,
                killed_by=None,
            )
            for case in request.cases
        ]


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> FakeSandbox:
    fake = FakeSandbox(RIGHT_ANSWERS)
    monkeypatch.setattr("hintrun.worker.run_submission", fake)
    return fake


def _claim(conn: psycopg.Connection) -> ClaimedJob:
    job = claim_job(conn, 60, 3)
    conn.commit()
    assert job is not None
    return job


def _submit(conn: psycopg.Connection, test_file: str, language: str) -> ClaimedJob:
    insert_submission(
        conn, test_file, code="from flask import Flask", language=language
    )
    conn.commit()
    return _claim(conn)


def _status(conn: psycopg.Connection, submission_id: int) -> tuple[str, str | None]:
    row = conn.execute(
        "SELECT status, error_reason FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def _outcomes(conn: psycopg.Connection, submission_id: int) -> dict[str, str]:
    rows = conn.execute(
        "SELECT test_name, outcome FROM test_results WHERE submission_id = %s",
        (submission_id,),
    ).fetchall()
    return {name: outcome for name, outcome in rows}


def test_each_web_case_sends_its_requests_and_never_what_it_expects(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    job = _submit(conn, SHOP_TEST_FILE, "flask")

    run_job(conn, settings, job)

    [request] = sandbox.requests
    assert request.program == settings.languages["flask"].program()
    assert [case.name for case in request.cases] == list(RIGHT_ANSWERS)
    for case in request.cases:
        sent = json.loads(case.input)
        assert set(sent) == {
            "database_sql",
            "steps",
            "db_check_query",
            "output_limit_kb",
        }
        # One budget: the runner's own output limit for this request (ticket 057).
        assert sent["output_limit_kb"] == request.output_limit_kb
        assert "CREATE TABLE users" in sent["database_sql"]
        for hidden_value in EXPECTED_ONLY:
            assert hidden_value not in case.input
    by_name = {case.name: json.loads(case.input) for case in request.cases}
    assert by_name["kljuc i limit"]["steps"] == [
        {
            "method": "GET",
            "path": "/api/items",
            "query": {"limit": "2"},
            "headers": {"X-Api-Key": "tajni-kljuc"},
            "form": None,
            "json": None,
        }
    ]
    assert (
        by_name["registracija"]["db_check_query"]
        == "SELECT username, password FROM users ORDER BY id"
    )


def test_a_web_submission_is_judged_and_stored(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    sandbox.outputs = {**RIGHT_ANSWERS, "bez kljuca": _line(_answer(200, "[]"))}
    job = _submit(conn, SHOP_TEST_FILE, "flask")

    run_job(conn, settings, job)

    assert _status(conn, job.id) == ("done", None)
    assert _outcomes(conn, job.id) == {
        "prijava pa profil": "passed",
        "profil bez prijave": "passed",
        "bez kljuca": "failed",
        "kljuc i limit": "passed",
        "registracija": "passed",
        "kratka lozinka": "passed",
    }
    output = conn.execute(
        "SELECT output FROM test_results WHERE submission_id = %s AND test_name = %s",
        (job.id, "registracija"),
    ).fetchone()
    # The harness's answer as it came, for ticket 060's result page.
    assert output == (RIGHT_ANSWERS["registracija"],)


def test_a_nul_in_a_web_answer_or_its_stderr_is_judged_and_stored(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    """Ticket 067: the harness escapes a NUL in the body; one the student's own print
    leaves in the stderr tail is stored as the NUL symbol."""
    nul_answer = _line(_answer(401, '{"error": "nedostaje kljuc"}\x00'))
    sandbox.outputs = {**RIGHT_ANSWERS, "bez kljuca": nul_answer}
    sandbox.stderr_tail = "ispis\x00\n"
    job = _submit(conn, SHOP_TEST_FILE, "flask")

    run_job(conn, settings, job)

    assert _status(conn, job.id) == ("done", None)
    assert _outcomes(conn, job.id)["bez kljuca"] == "failed"
    stored = conn.execute(
        "SELECT output, stderr_tail FROM test_results "
        "WHERE submission_id = %s AND test_name = %s",
        (job.id, "bez kljuca"),
    ).fetchone()
    # The line as it came: the page judges it again and must reach the same verdict.
    assert stored == (nul_answer, "ispis␀\n")


@pytest.mark.parametrize(
    ("test_file", "language"),
    [
        pytest.param(SHOP_TEST_FILE, "python", id="program-for-a-web-assignment"),
        pytest.param(STDIN_TEST_FILE, "flask", id="web-app-for-a-stdin-assignment"),
    ],
)
def test_a_language_of_the_other_kind_fails_without_running(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: FakeSandbox,
    caplog: pytest.LogCaptureFixture,
    test_file: str,
    language: str,
) -> None:
    job = _submit(conn, test_file, language)

    with caplog.at_level(logging.WARNING, logger="hintrun.worker"):
        run_job(conn, settings, job)

    assert _status(conn, job.id) == ("failed", TEST_KIND_MISMATCH_REASON)
    assert sandbox.requests == []
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "job_failed"]
    assert record.fields["reason"] == "test_kind_mismatch"  # type: ignore[attr-defined]
    assert record.fields["language"] == language  # type: ignore[attr-defined]


def test_exit_3_with_sql_that_runs_on_the_host_is_the_students_error(
    conn: psycopg.Connection, settings: Settings, sandbox: FakeSandbox
) -> None:
    # The student's code can call os._exit(3): the SQL ran at upload and runs now.
    sandbox.exit_code = 3
    job = _submit(conn, SHOP_TEST_FILE, "flask")

    run_job(conn, settings, job)

    assert _status(conn, job.id) == ("done", None)
    assert set(_outcomes(conn, job.id).values()) == {"error"}


def test_exit_3_confirmed_on_the_host_fails_the_job_as_the_test_files(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: FakeSandbox,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Stands in for a SQLite on the host that now refuses what it accepted at upload.
    timeouts: list[float] = []

    def refuse(test_file: object, *, timeout_s: float) -> None:
        timeouts.append(timeout_s)
        raise ValueError("The database SQL failed: no such function")

    monkeypatch.setattr("hintrun.worker.check_database_sql", refuse)
    sandbox.exit_code = 3
    job = _submit(conn, SHOP_TEST_FILE, "flask")

    with caplog.at_level(logging.INFO, logger="hintrun.worker"):
        run_job(conn, settings, job)

    assert _status(conn, job.id) == ("failed", INVALID_TEST_FILE)
    assert _outcomes(conn, job.id) == {}
    assert timeouts == [SQL_RECHECK_TIMEOUT_S]
    # No test_results row is stored, so the run is in the log: each case by position
    # (never its name, D39) and a summary.
    events = [r for r in caplog.records if getattr(r, "event", None) == "case_ran"]
    assert [r.fields for r in events] == [  # type: ignore[attr-defined]
        {"submission_id": job.id, "case_index": i, "exit_code": 3, "duration_ms": 190}
        for i in range(len(RIGHT_ANSWERS))
    ]
    [failed] = [r for r in caplog.records if getattr(r, "event", None) == "job_failed"]
    assert failed.fields["reason"] == "invalid_test_file"  # type: ignore[attr-defined]
    assert failed.fields["total"] == len(RIGHT_ANSWERS)  # type: ignore[attr-defined]
    assert isinstance(failed.fields["run_ms"], int)  # type: ignore[attr-defined]
    assert not any(getattr(r, "dropped", None) for r in caplog.records)


def test_a_recheck_that_cannot_finish_leaves_the_exit_to_the_student(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: FakeSandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A busy host ran out of time: that proves nothing against the teacher's file.
    def out_of_time(test_file: object, *, timeout_s: float) -> None:
        raise SqlCheckUnconfirmedError("the database must build in under 5 s")

    monkeypatch.setattr("hintrun.worker.check_database_sql", out_of_time)
    sandbox.exit_code = 3
    job = _submit(conn, SHOP_TEST_FILE, "flask")

    run_job(conn, settings, job)

    assert _status(conn, job.id) == ("done", None)
    assert set(_outcomes(conn, job.id).values()) == {"error"}


def test_the_host_sql_is_checked_only_after_an_exit_3(
    conn: psycopg.Connection,
    settings: Settings,
    sandbox: FakeSandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(test_file: object, *, timeout_s: float) -> None:
        raise AssertionError("checked without an exit 3")

    monkeypatch.setattr("hintrun.worker.check_database_sql", refuse)
    job = _submit(conn, SHOP_TEST_FILE, "flask")

    run_job(conn, settings, job)

    assert _status(conn, job.id) == ("done", None)


def test_a_flask_hint_is_built_from_the_flask_prompt_without_hidden_details(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # FR-78 with D39, the worker's whole path: the visible failing case's steps and the
    # database reach the model, the hidden case only as an alias and its outcome.
    wrong = RIGHT_ANSWERS | {
        "prijava pa profil": _line(
            _answer(302, Location=["/me"]), _answer(401, "nije prijavljen")
        ),
        "bez kljuca": _line(_answer(200, '{"tajno": "skriveni-odgovor"}')),
    }
    monkeypatch.setattr("hintrun.worker.run_submission", FakeSandbox(wrong))
    llm_config = settings.llm.model_copy(update={"monthly_cost_cap": Decimal(10)})
    config = settings.model_copy(update={"llm": llm_config})
    job = _submit(conn, SHOP_TEST_FILE, "flask")
    llm = FakeLLM([llm_answer(related="prijava pa profil", hint="Pogledaj session.")])

    run_and_ask(conn, config, job, llm)

    (prompt,) = llm.prompts
    assert prompt.system == load_templates("flask-v2").system
    assert "CREATE TABLE items" in prompt.user
    assert "Step 2 of 2: GET /me\nExpected status: 200\n" in prompt.user
    assert "nije prijavljen" in prompt.user
    assert "skriveni test 1: the app answered" in prompt.user
    for hidden in ("bez kljuca", "/api/items", "nedostaje kljuc", "skriveni-odgovor"):
        assert hidden not in prompt.user
    row = conn.execute(
        "SELECT prompt_version FROM hints WHERE submission_id = %s", (job.id,)
    ).fetchone()
    assert row == ("flask-v2",)
