import os
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import argon2
import psycopg
import pytest
from env_file import load_env_file
from flask import Flask
from flask.testing import FlaskClient
from fresh_db import fresh_database, worker_database_url
from web_helpers import (
    EMAIL,
    PASSWORD,
    USERNAME,
    post_form,
    seed_class,
    seed_student,
    seed_teacher,
)

from hintrun import passwords
from hintrun.app import create_app
from hintrun.config import load_settings

REPO_ROOT = Path(__file__).parent.parent
REPO_CONFIG = REPO_ROOT / "config.toml"

# Plain `uv run pytest ...` works: no shell has to source .env first, which worktree
# agents are not allowed to do. CI has no .env and sets its variables itself.
load_env_file(REPO_ROOT / ".env")
# Draft settings in .env are local trials (the `graph` agent, another draft model while
# he tries ticket 100's agent), not something tests should follow: they get
# config.toml's, and a test that needs other values sets them itself.
for name in [name for name in os.environ if name.startswith("HINTRUN_DRAFTS__")]:
    os.environ.pop(name)

# argon2 is slow on purpose, and the seed helpers hash a password in most tests: with the
# real cost, two thirds of the suite's time went into it. Not the cost test_auth.py and
# test_passwords.py call weak, which must still count as outdated. test_passwords.py
# checks the real cost; `make e2e` runs the app in its own process, with the real one.
passwords._hasher = argon2.PasswordHasher(time_cost=1, memory_cost=64, parallelism=1)


def say_outside_capture(config: pytest.Config) -> Callable[[str], None]:
    """A printer that reaches the terminal from a session fixture.

    pytest captures file descriptor 1 and 2 around fixtures, so print alone would only
    show the message once a test failed: too late to explain a run that seems stuck.
    """

    def say(message: str) -> None:
        capture = config.pluginmanager.getplugin("capturemanager")
        if capture is None:
            print(message)
            return
        with capture.global_and_fixture_disabled():
            print(f"\n{message}", flush=True)

    return say


# Modules whose tests start real processes and measure time or memory against limits.
# With `--dist loadgroup` (make check) all of them run on one xdist worker, so they do
# not compete with each other for CPU and memory and push a run over its time limit.
# Docker tests (`-m malicious`, `make e2e`) are never run in parallel at all.
TIMING_SENSITIVE_MODULES = frozenset(
    {"test_runner_run.py", "test_sandbox.py", "test_worker_threads.py"}
)
TIMING_GROUP = "timing"


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.path.name in TIMING_SENSITIVE_MODULES:
            item.add_marker(pytest.mark.xdist_group(TIMING_GROUP))


@pytest.fixture(scope="session")
def db_url(pytestconfig: pytest.Config) -> Iterator[str]:
    # Not DATABASE_URL: that one points at the dev database, which we must never drop.
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        raise RuntimeError("TEST_DATABASE_URL is not set.")
    # Under pytest-xdist every worker gets its own database, so workers never share
    # rows; PYTEST_XDIST_WORKER is unset in a serial run (PYTEST_WORKERS=0), which
    # keeps the plain name. fresh_database waits while another run uses the database.
    url = worker_database_url(url, os.environ.get("PYTEST_XDIST_WORKER"))
    with fresh_database(url, say_outside_capture(pytestconfig)) as fresh_url:
        yield fresh_url


@pytest.fixture(scope="session")
def sandbox_owner_label() -> str:
    """Put on every sandbox container this run starts (sandbox.owner_label).

    Its checks and cleanups then touch only its own containers, never those of the
    real worker or of a run in another worktree.
    """
    return f"test-{uuid.uuid4().hex[:12]}"


@pytest.fixture(scope="function")
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    connection = psycopg.connect(db_url)
    try:
        yield connection
    finally:
        connection.rollback()  # Rollback any changes made during the test
        connection.close()


@pytest.fixture(autouse=True)
def session_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # create_app refuses to start without a key. Secure is off because the test client
    # talks plain http and would never send a Secure cookie back.
    monkeypatch.setenv("FLASK_SECRET_KEY", "x" * 32)
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")


# --- Flask app fixtures -----------------------------------------------------------
#
# Routes commit, so their rows outlive the test and the `conn` fixture cannot roll them
# back. `db` seeds data through its own connection and truncates afterwards.


@pytest.fixture
def app(db_url: str, monkeypatch: pytest.MonkeyPatch) -> Flask:
    # connect() reads DATABASE_URL, which in a real run points at the dev database.
    monkeypatch.setenv("DATABASE_URL", db_url)
    return create_app(load_settings(REPO_CONFIG))


@pytest.fixture
def db(db_url: str) -> Iterator[psycopg.Connection]:
    connection = psycopg.connect(db_url)
    try:
        yield connection
    finally:
        connection.rollback()  # leave any aborted transaction first
        connection.execute("TRUNCATE teachers, students CASCADE")
        connection.commit()
        connection.close()


@pytest.fixture
def anon_client(app: Flask) -> FlaskClient:
    """
    Anonymous client talking to the app.
    """
    return app.test_client()


@pytest.fixture
def logged_in_teacher(
    anon_client: FlaskClient, db: psycopg.Connection
) -> Iterator[FlaskClient]:
    """
    Logged-in teacher client.
    """
    seed_teacher(db)
    response = post_form(
        anon_client, "/login", {"username": EMAIL, "password": PASSWORD}
    )
    assert response.status_code == 302, f"Login failed: {response.data.decode()}"
    yield anon_client


@pytest.fixture
def student_id(db: psycopg.Connection) -> int:
    """
    Returns the ID of a seeded student.
    """
    return seed_student(db)


@pytest.fixture
def logged_in_student(
    anon_client: FlaskClient, student_id: int
) -> Iterator[FlaskClient]:
    """
    Logged-in student client.
    """
    response = post_form(
        anon_client, "/login", {"username": USERNAME, "password": PASSWORD}
    )
    assert response.status_code == 302, f"Login failed: {response.data.decode()}"
    yield anon_client


@pytest.fixture
def valid_class_code(db: psycopg.Connection) -> str:
    """
    A valid class code that a student can join. Seeds a teacher and a class in the database.
    """
    teacher_id = seed_teacher(db, email=EMAIL, password=PASSWORD)
    seed_class(db, teacher_id=teacher_id)  # The class code is the default "JOINCODE01"
    return "JOINCODE01"
