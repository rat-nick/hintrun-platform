"""The Flask harness run directly on the host (FR-73, ticket 057).

Fast checks of the contract with the worker, without Docker: the harness is the
profile's run command, so it is run here as the runner would run it, in a case's
fresh directory with the request on stdin. The same behaviour in the real image is in
test_sandbox_flask.py (`pytest -m malicious`).
"""

import contextlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask_apps import APP, HELLO_APP, harness_input, login_steps, step

from hintrun import flask_harness
from hintrun.flask_harness import (
    EXIT_DATABASE_SQL_FAILED,
    EXIT_INVALID_INPUT,
    EXIT_STUDENT_ERROR,
    Answer,
    DatabaseCheck,
    InvalidHarnessInputError,
    parse_input,
    result_line,
)
from hintrun.tracebacks import clean_error_message

HARNESS = Path(flask_harness.__file__)


def run_harness(
    case_dir: Path, code: str, request: str
) -> subprocess.CompletedProcess[str]:
    # The runner's layout: the source in a fresh directory named like a case's, which
    # is also the working directory. -P: as in the image, where /sandbox holds only
    # the runner, src/hintrun must not shadow anything.
    work = case_dir / "hintrun-case-test"
    work.mkdir(parents=True)
    source = work / "app.py"
    source.write_text(code)
    return subprocess.run(
        [sys.executable, "-P", str(HARNESS), str(source)],
        input=request,
        cwd=work,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def answered(completed: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert completed.returncode == 0, completed.stderr
    [line] = completed.stdout.splitlines()
    result: dict[str, Any] = json.loads(line)
    return result


def test_get_reads_the_query_and_the_headers(tmp_path: Path) -> None:
    request = harness_input(
        [step("GET", "/hello", query={"ime": "Ana"}, headers={"X-Api-Key": "abc"})]
    )

    [response] = answered(run_harness(tmp_path, APP, request))["responses"]

    assert response["status"] == 200
    assert response["text"] == "zdravo Ana abc"
    assert response["headers"]["Content-Type"] == ["text/html; charset=utf-8"]


def test_post_form_and_post_json_reach_the_database(tmp_path: Path) -> None:
    request = harness_input(
        [
            step("POST", "/users", form={"name": "bojan"}),
            step("POST", "/api/users", json={"name": "ceca"}),
            step("GET", "/api/users"),
        ],
        db_check_query="SELECT id, name FROM users ORDER BY id",
    )

    result = answered(run_harness(tmp_path, APP, request))

    statuses = [r["status"] for r in result["responses"]]
    assert statuses == [201, 201, 200]
    assert json.loads(result["responses"][1]["text"]) == {"added": "ceca"}
    assert json.loads(result["responses"][2]["text"]) == ["ana", "bojan", "ceca"]
    assert result["db_rows"] == [[1, "ana"], [2, "bojan"], [3, "ceca"]]
    assert result["db_error"] is None
    assert result["truncated"] is False


def test_a_session_cookie_carries_a_login_without_a_secret_key(tmp_path: Path) -> None:
    # The app sets no secret key; generate_password_hash (scrypt) runs as well.
    result = answered(run_harness(tmp_path, APP, harness_input(login_steps())))

    before, registered, logged_in, after = result["responses"]
    assert before["status"] == 401
    assert registered["status"] == 201
    assert logged_in["status"] == 200
    assert "session=" in logged_in["headers"]["Set-Cookie"][0]
    assert after["status"] == 200
    assert json.loads(after["text"]) == {"user": "ana"}


def test_what_the_student_prints_goes_to_stderr(tmp_path: Path) -> None:
    completed = run_harness(tmp_path, APP, harness_input([step("GET", "/hello")]))

    assert answered(completed)["responses"][0]["text"] == "zdravo svete -"
    assert "ucitavam aplikaciju" in completed.stderr
    assert "u pogledu" in completed.stderr


def test_output_at_the_file_descriptor_cannot_corrupt_the_line(tmp_path: Path) -> None:
    code = HELLO_APP.replace(
        "app = Flask(__name__)",
        "import os\nos.write(1, b'raw\\n')\napp = Flask(__name__)",
    )

    completed = run_harness(tmp_path, code, harness_input([step("GET", "/")]))

    assert answered(completed)["responses"][0]["text"] == "Hello, world!"
    assert "raw" in completed.stderr


def test_without_a_check_query_there_are_no_rows(tmp_path: Path) -> None:
    result = answered(
        run_harness(tmp_path, HELLO_APP, harness_input([step("GET", "/")]))
    )

    assert result["db_rows"] is None
    assert result["db_error"] is None


def test_a_check_query_on_a_dropped_table_reports_the_error(tmp_path: Path) -> None:
    code = HELLO_APP + (
        "\n\n@app.delete('/')\ndef drop():\n"
        "    import sqlite3\n"
        "    sqlite3.connect('app.db').execute('DROP TABLE users')\n"
        "    return ''\n"
    )
    request = harness_input(
        [step("DELETE", "/")], db_check_query="SELECT name FROM users"
    )

    result = answered(run_harness(tmp_path, code, request))

    assert result["db_rows"] is None
    assert result["db_error"] == "no such table: users"


def test_a_view_that_raises_is_an_error_with_only_the_students_lines(
    tmp_path: Path,
) -> None:
    completed = run_harness(tmp_path, APP, harness_input([step("GET", "/boom")]))

    assert completed.returncode == EXIT_STUDENT_ERROR
    assert completed.stdout == ""
    message = clean_error_message(completed.stderr)
    assert message.endswith("ZeroDivisionError: division by zero")
    line = APP.splitlines().index("    return 1 / 0") + 1
    frames = [text for text in message.splitlines() if text.startswith("  File ")]
    assert frames == [f'  File "app.py", line {line}, in boom']
    assert "site-packages" not in message


def test_an_app_that_does_not_import_names_its_own_line(tmp_path: Path) -> None:
    code = "from flask import Flask\n\napp = Flask(__name__)\nprint(nepoznato)\n"

    completed = run_harness(tmp_path, code, harness_input([]))

    assert completed.returncode == EXIT_STUDENT_ERROR
    message = clean_error_message(completed.stderr)
    assert message == (
        "Traceback (most recent call last):\n"
        '  File "app.py", line 4, in <module>\n'
        "    print(nepoznato)\n"
        "          ^^^^^^^^^\n"
        "NameError: name 'nepoznato' is not defined"
    )


def test_a_syntax_error_points_at_the_students_line(tmp_path: Path) -> None:
    completed = run_harness(tmp_path, "def f(:\n    pass\n", harness_input([]))

    assert completed.returncode == EXIT_STUDENT_ERROR
    message = clean_error_message(completed.stderr)
    assert message.startswith('File "app.py", line 1')
    assert message.endswith("SyntaxError: invalid syntax")
    assert "importlib" not in message


def test_an_app_without_a_flask_object_says_so(tmp_path: Path) -> None:
    completed = run_harness(tmp_path, "x = 1\n", harness_input([]))
    not_flask = run_harness(tmp_path / "b", "app = 1\n", harness_input([]))

    assert completed.returncode == EXIT_STUDENT_ERROR
    assert "nema Flask aplikaciju po imenu app" in completed.stderr
    assert "Traceback" not in completed.stderr
    assert not_flask.returncode == EXIT_STUDENT_ERROR
    assert "nije Flask aplikacija nego int" in not_flask.stderr


def test_sys_exit_in_the_app_is_an_error_not_a_silent_success(tmp_path: Path) -> None:
    code = HELLO_APP + "\nimport sys\nsys.exit(0)\n"

    completed = run_harness(tmp_path, code, harness_input([step("GET", "/")]))

    assert completed.returncode == EXIT_STUDENT_ERROR
    assert completed.stdout == ""
    assert "SystemExit: 0" in completed.stderr


def test_an_unguarded_app_run_does_not_open_a_port(tmp_path: Path) -> None:
    code = HELLO_APP + "\napp.run(port=5000)\n"

    result = answered(run_harness(tmp_path, code, harness_input([step("GET", "/")])))

    assert result["responses"][0]["text"] == "Hello, world!"


def test_a_secret_key_the_student_set_is_kept(tmp_path: Path) -> None:
    code = HELLO_APP.replace(
        "app = Flask(__name__)",
        "app = Flask(__name__)\napp.secret_key = 'moj-kljuc'",
    ) + ("\n\n@app.get('/key')\ndef key():\n    return app.secret_key\n")

    result = answered(run_harness(tmp_path, code, harness_input([step("GET", "/key")])))

    assert result["responses"][0]["text"] == "moj-kljuc"


def test_bodies_are_cut_to_the_output_limit_and_the_cut_is_reported(
    tmp_path: Path,
) -> None:
    code = HELLO_APP + (
        "\n\n@app.get('/big')\ndef big():\n    return 'š' * 5000\n"
        "\n\n@app.get('/stream')\ndef stream():\n"
        "    def endless():\n        while True:\n            yield 'x' * 1000\n"
        "    return endless()\n"
    )
    request = harness_input(
        [step("GET", "/big"), step("GET", "/stream"), step("GET", "/")],
        db_check_query="SELECT name FROM users",
        output_limit_kb=4,
    )

    completed = run_harness(tmp_path, code, request)
    result = answered(completed)

    assert len(completed.stdout.encode()) <= 4 * 1024
    assert result["truncated"] is True
    big, stream, small = result["responses"]
    assert 0 < len(big["text"]) < 5000
    assert set(big["text"]) == {"š"}
    assert stream["status"] == 200
    assert small["status"] == 200


def test_a_short_answer_is_not_marked_as_cut(tmp_path: Path) -> None:
    request = harness_input([step("GET", "/")], output_limit_kb=1)

    result = answered(run_harness(tmp_path, HELLO_APP, request))

    assert result["truncated"] is False
    assert result["responses"][0]["text"] == "Hello, world!"


@pytest.mark.parametrize(
    "database_sql", ["CREATE TABLEE users (id);", "CREATE TABLE t (x);\x00"]
)
def test_broken_database_sql_is_the_test_files_fault(
    tmp_path: Path, database_sql: str
) -> None:
    request = harness_input([], database_sql=database_sql)

    completed = run_harness(tmp_path, APP, request)

    assert completed.returncode == EXIT_DATABASE_SQL_FAILED
    assert "database_sql failed" in completed.stderr
    assert "ucitavam aplikaciju" not in completed.stderr  # no student code ran


@pytest.mark.parametrize(
    "query", ["SELECT name FROM user", "SELECT 1; SELECT 2", "SELECT 1\x00"]
)
def test_a_check_query_that_fails_on_the_fresh_database_is_the_test_files_fault(
    tmp_path: Path, query: str
) -> None:
    request = harness_input([step("GET", "/hello")], db_check_query=query)

    completed = run_harness(tmp_path, APP, request)

    assert completed.returncode == EXIT_DATABASE_SQL_FAILED
    assert "db_check_query failed on the fresh database" in completed.stderr
    assert "ucitavam aplikaciju" not in completed.stderr


def test_a_nul_in_a_body_reaches_the_line_escaped_and_comes_back_whole(
    tmp_path: Path,
) -> None:
    """Ticket 067: the line is ASCII, so the worker can store it; the body keeps its
    NUL for the judge."""
    code = HELLO_APP.replace('"Hello, world!"', '"a\\x00b"')

    completed = run_harness(tmp_path, code, harness_input([step("GET", "/")]))

    assert "\x00" not in completed.stdout
    assert answered(completed)["responses"][0]["text"] == "a\x00b"


def test_a_big_body_does_not_push_out_a_later_steps_headers() -> None:
    answers = [
        Answer(200, [("Content-Type", "text/html")], "x" * 5000),
        Answer(302, [("Location", "/me"), ("Set-Cookie", "session=abc")], ""),
    ]

    result = json.loads(result_line(answers, DatabaseCheck(), 2))

    assert result["truncated"] is True
    assert result["responses"][1]["headers"] == {
        "Location": ["/me"],
        "Set-Cookie": ["session=abc"],
    }
    assert 0 < len(result["responses"][0]["text"]) < 5000


def test_input_outside_the_contract_is_refused(tmp_path: Path) -> None:
    both = step("POST", "/", form={"a": "1"}, json={"a": 1})

    completed = run_harness(tmp_path, HELLO_APP, harness_input([both]))

    assert completed.returncode == EXIT_INVALID_INPUT
    assert "mutually exclusive" in completed.stderr


@pytest.mark.parametrize(
    ("bad_step", "reason"),
    [
        (step("get", "/"), "method"),
        (step("GET", "x"), "path"),
        (step("GET", "/?a=1", query={"a": "2"}), "query both"),
        (step("GET", "/", headers={"X-N": 1}), "headers"),
        # A YAML block scalar ends with a newline; the test client would refuse it.
        (step("GET", "/", headers={"X-Api-Key": "abc\n"}), "X-Api-Key"),
        (step("GET", "/", headers={"X-Api-Key": "a\rb"}), "X-Api-Key"),
        (step("GET", "/", headers={"X-Api-Key": "a\x00b"}), "X-Api-Key"),
        (step("GET", "/", headers={"X Key": "abc"}), "X Key"),
        (step("GET", "/a\nb"), "control character"),
        ({**step("GET", "/"), "cookies": {}}, "unknown fields"),
    ],
)
def test_a_step_the_test_client_would_refuse_is_invalid_input(
    bad_step: dict[str, Any], reason: str
) -> None:
    # Refused before the student's code runs, so a host bug is never their error.
    with pytest.raises(InvalidHarnessInputError, match=reason):
        parse_input(harness_input([bad_step]))


def test_the_line_fits_the_limit_whatever_the_app_answers() -> None:
    answers = [
        Answer(200, [("X-Big", "š" * 3000), ("X-Small", "a")], "\u0000" * 3000),
        Answer(500, [("Set-Cookie", "a=1"), ("Set-Cookie", "b=2")], "\U0001f600" * 900),
    ]
    rows: list[list[Any]] = [[n, "ć" * 50, None, 1.5] for n in range(200)]
    encoded = [json.dumps(row) for row in rows]

    for limit_kb in (1, 2, 8):
        line = result_line(answers, DatabaseCheck(rows=encoded), limit_kb)

        assert len(line.encode()) + 1 <= limit_kb * 1024
        assert json.loads(line)["truncated"] is True

    whole = json.loads(result_line(answers, DatabaseCheck(rows=encoded), 512))
    assert whole["truncated"] is False
    assert whole["responses"][1]["headers"] == {"Set-Cookie": ["a=1", "b=2"]}
    assert whole["db_rows"] == rows


def test_a_tab_in_a_header_value_is_sent(tmp_path: Path) -> None:
    code = HELLO_APP + (
        "\n\nfrom flask import request\n\n"
        "@app.get('/echo')\ndef echo():\n    return request.headers['X-Note']\n"
    )
    request = harness_input([step("GET", "/echo", headers={"X-Note": "a\tb"})])

    result = answered(run_harness(tmp_path, code, request))

    assert result["responses"][0]["text"] == "a\tb"


def test_a_big_one_chunk_body_is_not_copied_whole() -> None:
    # The harness's memory is the student's: of a 20 MB body it holds the limit only.
    body = b"x" * (20 * 1024 * 1024)
    tracemalloc.start()
    try:
        read = flask_harness._read_body(iter([body]), 512 * 1024)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert len(read) == 512 * 1024 + 1
    assert peak < 2 * 1024 * 1024


def test_many_rows_are_read_only_up_to_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    flask_harness.build_database(
        "CREATE TABLE t (x INTEGER, y TEXT);"
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 200000)"
        " INSERT INTO t SELECT i, 'redak broj ' || i FROM n;"
    )
    tracemalloc.start()
    try:
        check = flask_harness.check_database("SELECT x, y FROM t", 64 * 1024)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert check.cut is True
    assert check.rows is not None and 0 < len(check.rows) < 5000
    assert json.loads(check.rows[0]) == [1, "redak broj 1"]
    assert peak < 2 * 1024 * 1024
    line = json.loads(result_line([], check, 512))
    assert line["truncated"] is True


# --- Building app.db (ticket 083) --------------------------------------------------------

# S608: the test's own SQL, nothing from outside.
SEED_200 = (
    "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL);\n"  # noqa: S608
    + "".join(
        f"INSERT INTO users (name) VALUES ('korisnik {i}');\n"  # noqa: S608
        for i in range(200)
    )
)
# Everything whose effect inside one transaction could differ, and what is ordinary.
DATABASE_SQLS = {
    "seed": SEED_200,
    "own transaction": "BEGIN;\n" + SEED_200 + "COMMIT;\n",
    "begin without commit": "BEGIN TRANSACTION;\n" + SEED_200,
    "savepoints": (
        "CREATE TABLE t (x INTEGER);\nSAVEPOINT a;\nINSERT INTO t VALUES (1);\n"
        "ROLLBACK TO a;\nINSERT INTO t VALUES (2);\nRELEASE a;\n"
    ),
    "foreign keys cascade": (
        "PRAGMA foreign_keys = ON;\n"
        "CREATE TABLE p (id INTEGER PRIMARY KEY);\n"
        "CREATE TABLE c (id INTEGER PRIMARY KEY,"
        " p INTEGER REFERENCES p(id) ON DELETE CASCADE);\n"
        "INSERT INTO p VALUES (1), (2);\nINSERT INTO c VALUES (10, 1), (20, 2);\n"
        "DELETE FROM p WHERE id = 1;\n"
    ),
    "user_version and page size": (
        "PRAGMA page_size = 1024;\nPRAGMA auto_vacuum = FULL;\n"
        "PRAGMA user_version = 7;\nPRAGMA application_id = 42;\n" + SEED_200
    ),
    "wal": "PRAGMA journal_mode = WAL;\n" + SEED_200,
    "vacuum": SEED_200 + "DELETE FROM users WHERE id > 10;\nVACUUM;\n",  # noqa: S608
    "schema objects": (
        SEED_200  # noqa: S608
        + "CREATE INDEX users_name ON users (name);\n"
        "CREATE VIEW short AS SELECT name FROM users WHERE id < 5;\n"
        "CREATE TABLE log (msg TEXT);\n"
        "CREATE TRIGGER on_insert AFTER INSERT ON users BEGIN\n"
        "  INSERT INTO log VALUES (NEW.name);\nEND;\n"
        "INSERT INTO users (name) VALUES ('posle okidaca');\n"
        "CREATE TEMP TABLE scratch (x);\nINSERT INTO scratch VALUES (1);\n"
    ),
    "trailing comments": SEED_200 + "-- the end\n/* an unclosed comment",
    "raise ignore in a trigger": (
        "CREATE TABLE t (x INTEGER);\n"
        "CREATE TRIGGER no_negative BEFORE INSERT ON t WHEN NEW.x < 0\n"
        "BEGIN SELECT RAISE(IGNORE); END;\n"
        "INSERT INTO t VALUES (1);\nINSERT INTO t VALUES (-1);\n"
    ),
}
FAILING_SQLS = {
    "typo": "CREATE TABLEE users (id);",
    "missing table": "CREATE TABLE t (x);\nINSERT INTO missing VALUES (1);",
    "commit without begin": "CREATE TABLE t (x);\nCOMMIT;",
    "rollback without begin": "CREATE TABLE t (x);\nINSERT INTO t VALUES (1);\nROLLBACK;",
    "rollback in a trigger": (
        "CREATE TABLE t (x INTEGER);\n"
        "CREATE TRIGGER stop BEFORE INSERT ON t BEGIN SELECT RAISE(ROLLBACK, 'ne'); END;\n"
        "INSERT INTO t VALUES (1);\n"
    ),
    "nul": "CREATE TABLE t (x);\x00",
}
# A case's directory in the sandbox is on a tmpfs; on a disk, the statement-by-statement
# build pays a sync per statement and takes seconds.
TMPFS = Path("/dev/shm")  # noqa: S108  each test makes its own directory in it


@pytest.fixture
def case_dir(tmp_path: Path) -> Iterator[Path]:
    if not TMPFS.is_dir():
        yield tmp_path
        return
    with tempfile.TemporaryDirectory(dir=TMPFS, prefix="hintrun-test-") as folder:
        yield Path(folder)


def built_in(folder: Path, build: Any, database_sql: str) -> dict[str, Any]:
    """What a database built by `build` holds: rows, schema objects and the settings
    the file keeps."""
    folder.mkdir()
    with contextlib.chdir(folder):
        build(database_sql)
    connection = sqlite3.connect(folder / flask_harness.DATABASE_FILE)
    try:
        settings = {
            name: connection.execute(f"PRAGMA {name}").fetchone()[0]
            for name in (
                "user_version",
                "application_id",
                "page_size",
                "auto_vacuum",
                "journal_mode",
                "encoding",
            )
        }
        return {"dump": list(connection.iterdump()), **settings}
    finally:
        connection.close()


@pytest.mark.parametrize("name", DATABASE_SQLS)
def test_the_database_is_the_one_the_statement_by_statement_build_makes(
    case_dir: Path, name: str
) -> None:
    sql = DATABASE_SQLS[name]

    before = built_in(
        case_dir / "before", flask_harness._build_statement_by_statement, sql
    )
    now = built_in(case_dir / "now", flask_harness.build_database, sql)

    assert now == before
    assert before["dump"]  # the SQL really made something


@pytest.mark.parametrize("name", FAILING_SQLS)
def test_sql_that_failed_before_fails_with_the_same_message(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    sql = FAILING_SQLS[name]
    errors = []
    for folder, build in (
        ("before", flask_harness._build_statement_by_statement),
        ("now", flask_harness.build_database),
    ):
        (case_dir / folder).mkdir()
        monkeypatch.chdir(case_dir / folder)
        with pytest.raises((sqlite3.Error, ValueError)) as raised:
            build(sql)
        errors.append((type(raised.value), str(raised.value)))

    assert errors[0] == errors[1]


def test_a_plain_seed_is_built_in_one_transaction(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(case_dir)
    slow_builds: list[str] = []
    monkeypatch.setattr(
        flask_harness, "_build_statement_by_statement", slow_builds.append
    )

    flask_harness.build_database(SEED_200)

    assert slow_builds == []
    connection = sqlite3.connect(case_dir / flask_harness.DATABASE_FILE)
    assert connection.execute("SELECT count(*) FROM users").fetchone() == (200,)
    connection.close()


def test_sql_with_its_own_transaction_is_built_statement_by_statement(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(case_dir)
    slow_builds: list[str] = []
    monkeypatch.setattr(
        flask_harness, "_build_statement_by_statement", slow_builds.append
    )

    flask_harness.build_database(DATABASE_SQLS["own transaction"])

    assert slow_builds == [DATABASE_SQLS["own transaction"]]
    # Nothing of the refused attempt is left for the second build to add to.
    assert not (case_dir / flask_harness.DATABASE_FILE).exists()


# The largest seeds a test file can hold: an 8 MB database (DATABASE_MAX_BYTES) from
# one statement, and as many single-row INSERTs as DATABASE_MAX_LENGTH allows.
LARGEST_SEEDS = {
    "8 MB": (
        "CREATE TABLE t (x INTEGER, y TEXT);\n"
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 85000)"
        " INSERT INTO t SELECT i, printf('%.80d', i) FROM n;\n"
    ),
    "20 000 characters of INSERTs": "CREATE TABLE t (x TEXT);\n"
    + "INSERT INTO t VALUES ('redak');\n" * (20_000 // 32),
}
PEAK_PROBE = """
import os, resource, sys
from hintrun import flask_harness
os.chdir(sys.argv[1])
sql = sys.stdin.read()
build = getattr(flask_harness, sys.argv[2])
build(sql)
print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
"""


@pytest.mark.parametrize("name", LARGEST_SEEDS)
def test_the_largest_seed_costs_a_case_no_more_memory_than_before(
    case_dir: Path, name: str
) -> None:
    sql = LARGEST_SEEDS[name]
    peaks = {}
    for build in ("_build_statement_by_statement", "build_database"):
        folder = case_dir / build
        folder.mkdir()
        completed = subprocess.run(
            [sys.executable, "-c", PEAK_PROBE, str(folder), build],
            input=sql,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        peaks[build] = int(completed.stdout)
        assert (folder / flask_harness.DATABASE_FILE).stat().st_size > 0

    assert peaks["build_database"] - peaks["_build_statement_by_statement"] <= 1024


# --- The fork server (D65, ticket 083) ---------------------------------------------------


@pytest.fixture
def fork_server() -> Iterator[socket.socket]:
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    server = subprocess.Popen(
        [sys.executable, str(HARNESS), flask_harness.FORK_SERVER_FLAG],
        stdin=theirs.fileno(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    theirs.close()
    ours.settimeout(30)
    try:
        assert ours.recv(64) == flask_harness.FORK_SERVER_READY
        yield ours
    finally:
        ours.close()
        server.kill()
        server.wait()


def test_a_case_whose_harness_setup_fails_is_refused_before_any_code_runs(
    fork_server: socket.socket, tmp_path: Path
) -> None:
    # Not exit 1 (the student's error): the setup fails before the pid is sent, so the
    # server refuses and the runner starts the case the usual way.
    pipes = [os.pipe() for _ in range(3)]
    theirs = [pipes[0][0], pipes[1][1], pipes[2][1]]
    command = {
        "argv": [sys.orig_argv[0], str(HARNESS), str(tmp_path / "app.py")],
        "cwd": str(tmp_path / "missing"),
        "env": {"TMPDIR": str(tmp_path)},
    }
    socket.send_fds(fork_server, [json.dumps(command).encode()], theirs)
    for fd in theirs:
        os.close(fd)

    reply = json.loads(fork_server.recv(65536))

    assert reply == {"refused": "the process did not start"}
    os.close(pipes[0][1])
    with os.fdopen(pipes[1][0], "rb") as stdout, os.fdopen(pipes[2][0], "rb") as err:
        assert stdout.read() == b""  # nothing ran, and nothing holds the pipe
        assert err.read() == b""
