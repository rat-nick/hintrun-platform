"""The Flask profile's run command (FR-73, D62): one case of a student's `app.py`.

Each case is a new process, in the case's fresh directory, with the case's request as
stdin. Since ticket 083 (D65) it is not a new interpreter: the runner starts this file
once per submission as the profile's fork server (`--fork-server`, see serve), which
imports Flask and then forks one process per case; the runner times, limits and
measures that process as it does any language's program. The student's code never runs
in the server, only in the per-case process, which nothing outlives. In order, a case
  1. builds `app.db` in the working directory from the case's `database_sql`,
  2. imports the student's file (path in argv[1]) and finds its Flask object `app`,
  3. sends each step through one test client (cookies shared within the case; each
     case is its own process, so nothing is shared across cases),
  4. runs `db_check_query` on the database the steps left,
  5. prints one JSON line on stdout.
It never opens a port: requests go through the test client, and `Flask.run` does
nothing, so an unguarded `app.run()` in the student's file cannot block.

The contract with the worker (ticket 057; the
worker builds the input and judges the output in 058). stdin:
  {"database_sql": "CREATE TABLE ...;", "output_limit_kb": 512,
   "steps": [{"method": "POST", "path": "/login", "query": {"next": "/"},
              "headers": {"X-Api-Key": "abc"}, "form": {"user": "ana"}, "json": null}],
   "db_check_query": "SELECT name FROM users ORDER BY id"}
stdout, on exit code 0 only:
  {"responses": [{"status": 200, "headers": {"Content-Type": ["..."]}, "text": "..."}],
   "db_rows": [["ana"]], "db_error": null, "truncated": false}

Exit codes: 0 the line above; 1 the student's app failed (cannot be imported, has no
Flask `app`, a view raised): a traceback of the student's own lines on stderr;
2 the input is not the contract (a host bug); 3 the test file's SQL failed on the
fresh database (`database_sql`, or `db_check_query` before any student code ran).

What the student prints goes to stderr, so a print can never corrupt the line on
stdout. The student's code runs in this process, though, so it can still exit with
any code or write a line of its own: like a Python program's output (D23), all it
can forge is its own result. The host must therefore never let 2 or 3 blame anyone
but the student without checking for itself (parse_input, and the test file's SQL in
an in-memory SQLite, need nothing from the sandbox).
"""

import gc
import importlib.util
import json
import os
import re
import secrets
import signal
import socket
import sqlite3
import sys
import tempfile
import traceback
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, TextIO

import flask

EXIT_STUDENT_ERROR = 1
EXIT_INVALID_INPUT = 2
EXIT_DATABASE_SQL_FAILED = 3  # database_sql, or db_check_query on the fresh database
DATABASE_FILE = "app.db"
STUDENT_MODULE = "app"
BYTES_PER_KB = 1024
# The JSON line's room besides what is cut to fit: the newline and a little slack.
LINE_MARGIN_BYTES = 64
# How long the check query waits for a lock the student's app still holds. The student's
# connections live in this process, so waiting longer cannot help.
DB_CHECK_TIMEOUT_S = 0.5
# How much of a response text is JSON-encoded at once while cutting it to fit.
TEXT_CHUNK_CHARS = 4096
# Rows fetched from the check query at once.
ROW_BATCH = 256
STEP_FIELDS = {"method", "path", "query", "headers", "form", "json"}


class InvalidHarnessInputError(Exception):
    pass


class StudentAppError(Exception):
    """The student's app failed; the message is what the student reads."""


@dataclass(frozen=True)
class Step:
    method: str
    path: str
    query: dict[str, str] | None
    headers: dict[str, str] | None
    form: dict[str, str] | None
    json: Any


@dataclass(frozen=True)
class HarnessInput:
    database_sql: str
    steps: list[Step]
    db_check_query: str | None
    output_limit_kb: int


@dataclass
class Answer:
    status: int
    headers: list[tuple[str, str]]
    text: str


@dataclass
class DatabaseCheck:
    # Each row already encoded as its JSON array: a Python list per row would cost the
    # student's memory several times what the row prints as.
    rows: list[str] | None = None
    error: str | None = None
    # The query had more rows than could ever be printed; they were not read.
    cut: bool = False


@dataclass
class _Budget:
    """Bytes left for what the student's app controls in the output line."""

    remaining: int
    truncated: bool = False


# --- Input ------------------------------------------------------------------------------


def parse_input(raw: str) -> HarnessInput:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise InvalidHarnessInputError(f"not JSON: {error}") from None
    if not isinstance(data, dict):
        raise InvalidHarnessInputError("the input must be a JSON object")
    database_sql = data.get("database_sql")
    if not isinstance(database_sql, str):
        raise InvalidHarnessInputError("database_sql must be a string")
    db_check_query = data.get("db_check_query")
    if db_check_query is not None and not isinstance(db_check_query, str):
        raise InvalidHarnessInputError("db_check_query must be a string or null")
    output_limit_kb = data.get("output_limit_kb")
    if (
        not isinstance(output_limit_kb, int)
        or isinstance(output_limit_kb, bool)
        or output_limit_kb <= 0
    ):
        raise InvalidHarnessInputError("output_limit_kb must be a positive integer")
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list):
        raise InvalidHarnessInputError("steps must be a list")
    steps = [_parse_step(raw_step, index) for index, raw_step in enumerate(raw_steps)]
    return HarnessInput(database_sql, steps, db_check_query, output_limit_kb)


def _parse_step(raw: Any, index: int) -> Step:
    where = f"step {index}"
    if not isinstance(raw, dict):
        raise InvalidHarnessInputError(f"{where} must be an object")
    unknown = set(raw) - STEP_FIELDS
    if unknown:
        raise InvalidHarnessInputError(f"{where} has unknown fields {sorted(unknown)}")
    # Checked here, not left to the test client: anything it refuses would surface as
    # an exception in the student's case and be blamed on the student.
    method = raw.get("method")
    path = raw.get("path")
    if not isinstance(method, str) or not re.fullmatch(r"[A-Z]+", method):
        raise InvalidHarnessInputError(f"{where}: method must be like GET or POST")
    if not isinstance(path, str) or not path.startswith("/"):
        raise InvalidHarnessInputError(f"{where}: path must start with /")
    query = _string_map(raw.get("query"), f"{where}: query")
    if query and "?" in path:
        raise InvalidHarnessInputError(f"{where}: a query both in path and in query")
    form = _string_map(raw.get("form"), f"{where}: form")
    body = raw.get("json")
    if form is not None and body is not None:
        raise InvalidHarnessInputError(f"{where}: form and json are mutually exclusive")
    if _CONTROL_CHARACTER.search(path):
        raise InvalidHarnessInputError(f"{where}: path has a control character")
    headers = _string_map(raw.get("headers"), f"{where}: headers")
    for name, value in (headers or {}).items():
        if not _HEADER_NAME.fullmatch(name) or _HEADER_VALUE_FORBIDDEN.search(value):
            raise InvalidHarnessInputError(f"{where}: header {name!r} is not valid")
    return Step(
        method=method, path=path, query=query, headers=headers, form=form, json=body
    )


# What Werkzeug's test client refuses: control characters in the path, a header name
# that is not an RFC 9110 token, CR, LF or NUL in a header value (a tab is legal).
_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_HEADER_VALUE_FORBIDDEN = re.compile(r"[\r\n\x00]")


def _string_map(value: Any, where: str) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, str) for key, item in value.items()
    ):
        raise InvalidHarnessInputError(f"{where} must map strings to strings")
    return value


# --- The case ---------------------------------------------------------------------------


def build_database(database_sql: str) -> None:
    """A fresh app.db in the working directory, as the teacher's SQL makes it.

    First as one transaction: the file is written once, not once per statement (a
    200-row seed of single INSERTs took 13 ms a case, ticket 079). SQL that controls
    transactions itself, sets a PRAGMA (foreign_keys does nothing inside a transaction)
    or attaches a database could build differently inside one, so it is refused there,
    and any refusal or error builds again from an empty file statement by statement, as
    before ticket 083; that build's error is the one reported. Either way the database
    is the one the statement-by-statement build makes.
    """
    try:
        _build_in_one_transaction(database_sql)
    except (sqlite3.Error, ValueError):
        _remove_database_files()
        _build_statement_by_statement(database_sql)


# What the one-transaction build refuses (sqlite3 authorizer action codes): anything
# whose effect could differ inside a transaction from statement by statement.
_NOT_IN_ONE_TRANSACTION = {
    sqlite3.SQLITE_TRANSACTION,
    sqlite3.SQLITE_SAVEPOINT,
    sqlite3.SQLITE_PRAGMA,
    sqlite3.SQLITE_ATTACH,
    sqlite3.SQLITE_DETACH,
}


def _authorize_in_one_transaction(action: int, *_: Any) -> int:
    if action in _NOT_IN_ONE_TRANSACTION:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _build_in_one_transaction(database_sql: str) -> None:
    # autocommit=True: Python adds no transaction control of its own (executescript
    # would otherwise commit ours before the first statement).
    connection = sqlite3.connect(DATABASE_FILE, autocommit=True)
    try:
        connection.execute("BEGIN")
        connection.set_authorizer(_authorize_in_one_transaction)
        connection.executescript(database_sql)
        connection.set_authorizer(None)
        connection.execute("COMMIT")
    finally:
        connection.close()


def _build_statement_by_statement(database_sql: str) -> None:
    connection = sqlite3.connect(DATABASE_FILE)
    try:
        connection.executescript(database_sql)
        connection.commit()
    finally:
        connection.close()


def _remove_database_files() -> None:
    """What a failed build left: the database and any journal SQLite kept beside it."""
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            os.unlink(DATABASE_FILE + suffix)
        except FileNotFoundError:
            pass


def load_student_app(source: Path) -> flask.Flask:
    """Import the student's file as the module `app` and return its Flask object."""
    spec = importlib.util.spec_from_file_location(STUDENT_MODULE, source)
    if spec is None or spec.loader is None:
        raise StudentAppError(f"{source.name} se ne može učitati.")
    module = importlib.util.module_from_spec(spec)
    # Registered first, as a normal import does: the file may import itself by name.
    sys.modules[STUDENT_MODULE] = module
    spec.loader.exec_module(module)
    return _flask_object(module, source.name)


def _flask_object(module: ModuleType, file_name: str) -> flask.Flask:
    app = getattr(module, "app", None)
    if app is None:
        raise StudentAppError(
            f"{file_name} nema Flask aplikaciju po imenu app "
            "(na primer app = Flask(__name__))."
        )
    if not isinstance(app, flask.Flask):
        raise StudentAppError(
            f"app u {file_name} nije Flask aplikacija nego {type(app).__name__}."
        )
    return app


def prepare(app: flask.Flask) -> None:
    # An exception in a view reaches the harness as the error it is (with the
    # student's traceback), instead of a silent 500 page.
    app.testing = True
    # Sessions work without the student choosing a key, as `flask run` users expect
    # from tutorials; a key the student set is kept.
    if not app.secret_key:
        app.secret_key = secrets.token_hex(32)


def send_steps(app: flask.Flask, steps: list[Step], read_limit: int) -> list[Answer]:
    """Every step's answer. Bodies share `read_limit` bytes (plus one byte each, to
    see a cut), because the harness's buffers count as the student's memory."""
    answers = []
    unread = read_limit
    with app.test_client() as client:
        for step in steps:
            answer, body_bytes = _send(client, step, unread)
            unread -= min(body_bytes, unread)
            answers.append(answer)
    return answers


def _send(client: Any, step: Step, read_limit: int) -> tuple[Answer, int]:
    options: dict[str, Any] = {"method": step.method, "headers": step.headers or {}}
    if step.query:
        options["query_string"] = step.query
    if step.form is not None:
        options["data"] = step.form
    if step.json is not None:
        options["json"] = step.json
    response = client.open(step.path, **options)
    try:
        body = _read_body(response.iter_encoded(), read_limit)
    finally:
        response.close()
    answer = Answer(
        status=response.status_code,
        headers=list(response.headers.items()),
        text=body.decode("utf-8", errors="replace"),
    )
    return answer, len(body)


def _read_body(chunks: Iterator[bytes], read_limit: int) -> bytes:
    """At most read_limit + 1 bytes: one more than can ever be printed shows the cut,
    and an endless streamed body cannot fill memory."""
    body = bytearray()
    for chunk in chunks:
        # Only the part still needed: a one-chunk body of many MB is not copied whole
        # (the harness's memory is the student's).
        body.extend(chunk[: read_limit + 1 - len(body)])
        if len(body) > read_limit:
            break
    return bytes(body)


def check_database(query: str | None, read_limit: int) -> DatabaseCheck:
    """The check query's rows, read-only, on the database as it is now.

    Run once on the fresh database before the student's code (an error then is the
    test file's) and once after the steps (an error then is the student's: their app
    dropped or changed the table). Rows are read only while their JSON fits in
    `read_limit` bytes, plus one row to see the cut: the harness's memory is the
    student's, and no more could be printed anyway.
    """
    if query is None:
        return DatabaseCheck()
    try:
        connection = sqlite3.connect(
            f"file:{DATABASE_FILE}?mode=ro", uri=True, timeout=DB_CHECK_TIMEOUT_S
        )
    except sqlite3.Error as error:
        return DatabaseCheck(error=str(error))
    try:
        return _read_rows(connection.execute(query), read_limit)
    # ValueError: a NUL character in the query, which sqlite3 refuses before SQLite.
    except (sqlite3.Error, ValueError) as error:
        return DatabaseCheck(error=str(error))
    finally:
        connection.close()


def _read_rows(cursor: sqlite3.Cursor, read_limit: int) -> DatabaseCheck:
    rows: list[str] = []
    size = 0
    while batch := cursor.fetchmany(ROW_BATCH):
        for raw_row in batch:
            row = _encode([_plain(value) for value in raw_row])
            size += len(row) + 1
            if size > read_limit:
                return DatabaseCheck(rows=rows, cut=True)
            rows.append(row)
    return DatabaseCheck(rows=rows)


def _plain(value: Any) -> Any:
    """SQLite's int, float, str or None; a BLOB as text, so every value is JSON."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


# --- Output -----------------------------------------------------------------------------


def result_line(
    answers: list[Answer], check: DatabaseCheck, output_limit_kb: int
) -> str:
    """The JSON line, cut so that it fits the runner's output limit with room to spare.

    Fills in order: every response's headers (small, and judged by name: a big body
    must not push out a later step's Location or Set-Cookie), then each text, then the
    check's rows. What does not fit is left out (a header, a row) or cut (a text), and
    `truncated` says so. ASCII only, so the size in bytes is the size in characters.
    """
    skeleton = _line(
        [Answer(a.status, [], "") for a in answers],
        DatabaseCheck(rows=[] if check.rows is not None else None, error=check.error),
        truncated=True,
    )
    budget = _Budget(output_limit_kb * BYTES_PER_KB - len(skeleton) - LINE_MARGIN_BYTES)
    headers = [_fit_headers(answer.headers, budget) for answer in answers]
    fitted = [
        Answer(answer.status, kept, _fit_text(answer.text, budget))
        for answer, kept in zip(answers, headers, strict=True)
    ]
    rows = None if check.rows is None else _fit_rows(check.rows, budget)
    truncated = budget.truncated or check.cut
    return _line(fitted, DatabaseCheck(rows, check.error), truncated)


def _line(answers: list[Answer], check: DatabaseCheck, truncated: bool) -> str:
    responses = _encode(
        [
            {"status": a.status, "headers": _header_map(a.headers), "text": a.text}
            for a in answers
        ]
    )
    # The rows are already JSON (see DatabaseCheck), so the line is put together here.
    rows = "null" if check.rows is None else "[" + ",".join(check.rows) + "]"
    return (
        f'{{"responses":{responses},"db_rows":{rows},'
        f'"db_error":{_encode(check.error)},"truncated":{_encode(truncated)}}}'
    )


def _header_map(headers: list[tuple[str, str]]) -> dict[str, list[str]]:
    """Every value of each header, in order. A list, never joined: several Set-Cookie
    headers cannot be combined into one (RFC 6265)."""
    values: dict[str, list[str]] = {}
    for name, value in headers:
        values.setdefault(name, []).append(value)
    return values


def _fit_headers(
    headers: list[tuple[str, str]], budget: _Budget
) -> list[tuple[str, str]]:
    kept = []
    for name, value in headers:
        # The name, the value, the colon, the list's brackets and two commas: counted
        # for every value, so a repeated name costs a little more than it takes.
        cost = len(_encode(name)) + len(_encode(value)) + 5
        if cost > budget.remaining:
            budget.truncated = True
            break
        budget.remaining -= cost
        kept.append((name, value))
    return kept


def _fit_text(text: str, budget: _Budget) -> str:
    """The longest start of `text` whose encoding fits (the quotes are already paid).

    Measured a chunk at a time: JSON escapes each character on its own, so costs add
    up, and the harness never holds more than one chunk's encoding (its memory is the
    student's).
    """
    taken = 0
    while taken < len(text):
        chunk = text[taken : taken + TEXT_CHUNK_CHARS]
        cost = _text_cost(chunk)
        if cost > budget.remaining:
            taken += _longest_fitting_start(chunk, budget)
            budget.truncated = True
            break
        budget.remaining -= cost
        taken += len(chunk)
    return text if taken == len(text) else text[:taken]


def _longest_fitting_start(chunk: str, budget: _Budget) -> int:
    # Every character costs at least one byte, so the answer is never longer.
    low, high = 0, min(len(chunk), max(budget.remaining, 0))
    while low < high:
        middle = (low + high + 1) // 2
        if _text_cost(chunk[:middle]) <= budget.remaining:
            low = middle
        else:
            high = middle - 1
    budget.remaining -= _text_cost(chunk[:low])
    return low


def _text_cost(text: str) -> int:
    return len(_encode(text)) - 2


def _fit_rows(rows: list[str], budget: _Budget) -> list[str]:
    fitted = []
    for row in rows:
        cost = len(row) + 1  # the comma between rows
        if cost > budget.remaining:
            budget.truncated = True
            break
        budget.remaining -= cost
        fitted.append(row)
    return fitted


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


# --- Errors -----------------------------------------------------------------------------


def student_traceback(error: BaseException, source: Path) -> str:
    """The traceback with only the frames in the student's file (FR-73).

    Harness, importlib, Flask and Werkzeug frames mean nothing to a student. A chained
    exception without a student frame (Flask's own handling) is dropped. An exception
    raised outside the student's lines (a view that returned None) keeps its message.
    """
    exception = traceback.TracebackException.from_exception(error)
    _keep_student_frames(exception, str(source), set())
    return "".join(exception.format())


def _keep_student_frames(
    exception: traceback.TracebackException, source: str, seen: set[int]
) -> None:
    if id(exception) in seen:
        return
    seen.add(id(exception))
    exception.stack = traceback.StackSummary.from_list(
        [frame for frame in exception.stack if frame.filename == source]
    )
    for chained in (exception.__cause__, exception.__context__):
        if chained is not None:
            _keep_student_frames(chained, source, seen)
    if exception.__cause__ is not None and not exception.__cause__.stack:
        exception.__cause__ = None
    if exception.__context__ is not None and not exception.__context__.stack:
        exception.__context__ = None


# --- Entry point ------------------------------------------------------------------------


def _separate_student_output() -> TextIO:
    """Point stdout, for Python and at the file descriptor, at stderr. Returns a stream
    on the real stdout, which only the harness writes to."""
    sys.stdout.flush()
    harness_out = os.fdopen(os.dup(1), "w", encoding="ascii")
    # Also for a C extension or a child process writing to descriptor 1.
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return harness_out


def _disable_run() -> None:
    def run(*args: Any, **kwargs: Any) -> None:
        return None

    flask.Flask.run = run  # type: ignore[method-assign]


def run_case(source: Path, request: HarnessInput) -> str:
    """The case's output line. Raises StudentAppError or the student's exception."""
    read_limit = request.output_limit_kb * BYTES_PER_KB
    app = load_student_app(source)
    prepare(app)
    answers = send_steps(app, request.steps, read_limit)
    # Texts are printed before rows, so rows get only what the texts leave.
    rows_limit = max(read_limit - sum(len(answer.text) for answer in answers), 0)
    check = check_database(request.db_check_query, rows_limit)
    return result_line(answers, check, request.output_limit_kb)


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[1] == "--baseline":
        return baseline()
    if len(argv) == 2 and argv[1] == FORK_SERVER_FLAG:
        return serve()
    if len(argv) != 2:
        print("usage: flask_harness.py APP_FILE < request.json", file=sys.stderr)
        return EXIT_INVALID_INPUT
    # Read first: the student's code must not consume the request.
    try:
        request = parse_input(sys.stdin.read())
    except InvalidHarnessInputError as error:
        print(f"hintrun-harness: invalid input: {error}", file=sys.stderr)
        return EXIT_INVALID_INPUT
    source = Path(argv[1]).resolve()
    harness_out = _separate_student_output()
    # The test file's SQL, before any student code: a failure here is never theirs.
    # ValueError: a NUL character, which sqlite3 refuses before SQLite sees the SQL.
    try:
        build_database(request.database_sql)
    except (sqlite3.Error, ValueError) as error:
        print(f"hintrun-harness: database_sql failed: {error}", file=sys.stderr)
        return EXIT_DATABASE_SQL_FAILED
    # Only whether it runs: one row is enough.
    fresh = check_database(request.db_check_query, read_limit=0)
    if fresh.error is not None:
        print(
            f"hintrun-harness: db_check_query failed on the fresh database: "
            f"{fresh.error}",
            file=sys.stderr,
        )
        return EXIT_DATABASE_SQL_FAILED
    # As when the student runs `python app.py`: their folder is the import root, and
    # the read-only image has nowhere to cache bytecode anyway.
    sys.path.insert(0, str(source.parent))
    sys.dont_write_bytecode = True
    _disable_run()
    try:
        line = run_case(source, request)
    except StudentAppError as error:
        print(error, file=sys.stderr)
        return EXIT_STUDENT_ERROR
    # BaseException: sys.exit() in a view or at import is the student's error too.
    except BaseException as error:  # noqa: BLE001
        print(student_traceback(error, source), end="", file=sys.stderr)
        return EXIT_STUDENT_ERROR
    harness_out.write(line + "\n")
    harness_out.flush()
    return 0


def baseline() -> int:
    """The memory baseline probe (D49, D56): what a trivial app costs, then idle.

    Does what a case does for a one-route app, so a trivial student app reads near 0.
    """
    app = flask.Flask("baseline")

    @app.get("/")
    def index() -> dict[str, str]:
        return {"ok": "da"}

    prepare(app)
    connection = sqlite3.connect(":memory:")
    connection.executescript("CREATE TABLE t (x INTEGER); INSERT INTO t VALUES (1);")
    connection.execute("SELECT x FROM t").fetchall()
    connection.close()
    answers = send_steps(app, [Step("GET", "/", None, None, None, None)], BYTES_PER_KB)
    result_line(answers, DatabaseCheck(), BYTES_PER_KB)
    print("ready", flush=True)
    sys.stdin.read()
    return 0


# --- Fork server (D65, ticket 083) -------------------------------------------------------

FORK_SERVER_FLAG = "--fork-server"
# The runner's half of the protocol is runner._ForkServer; docs/runner-design.md.
FORK_SERVER_READY = b"ready"
FORK_SERVER_MESSAGE_MAX_BYTES = 64 * BYTES_PER_KB
# stdin, stdout and stderr of the process to start.
FORK_SERVER_FDS = 3


def serve() -> int:
    """Start the runner's commands as copies of this process, which has Flask loaded.

    stdin is a Unix socket (SOCK_SEQPACKET) to the runner, nothing else is open. After
    "ready", each message is one command as JSON ({"argv", "cwd", "env"}) with three
    file descriptors for its stdin, stdout and stderr; the answer is {"pid": N}, or
    {"refused": why} for a command this file cannot run as itself. The process with
    that pid is the runner's own child (see _start), in its own session, so the runner
    reaps, measures and kills it exactly as one it started itself. The server never
    imports or runs the student's code: every case starts from the state it is in now.
    """
    channel = socket.socket(fileno=0)
    gc.freeze()
    channel.send(FORK_SERVER_READY)
    while True:
        try:
            message, fds, _, _ = socket.recv_fds(
                channel, FORK_SERVER_MESSAGE_MAX_BYTES, FORK_SERVER_FDS
            )
        except OSError:
            return 0
        if not message:
            return 0  # the runner closed its end
        try:
            reply = _start(channel, message, fds)
        finally:
            for fd in fds:
                os.close(fd)
        channel.send(_encode(reply).encode())


def _start(channel: socket.socket, message: bytes, fds: list[int]) -> dict[str, Any]:
    try:
        command = json.loads(message)
        argv, cwd, env = command["argv"], command["cwd"], command["env"]
    except (ValueError, KeyError, TypeError):
        return {"refused": "not a command"}
    # Only this file under this interpreter can start as a copy of this process.
    if argv[:2] != sys.orig_argv[:1] + sys.argv[:1] or len(fds) != FORK_SERVER_FDS:
        return {"refused": "not this program"}
    # Forked twice: the middle process exits at once, so the case process is orphaned
    # and adopted by the runner (process 1 in the container, or a child subreaper),
    # which can then wait4 it for its exit status and peak memory.
    pid_read, pid_write = os.pipe()
    try:
        middle = os.fork()
    except OSError:  # the container's process limit
        os.close(pid_read)
        os.close(pid_write)
        return {"refused": "fork failed"}
    if middle == 0:
        os.close(pid_read)
        _middle(channel, argv, cwd, env, fds, pid_write)
    os.close(pid_write)
    with os.fdopen(pid_read, "rb") as pid_pipe:
        pid_text = pid_pipe.read()
    os.waitpid(middle, 0)
    if not pid_text:
        return {"refused": "the process did not start"}
    return {"pid": int(pid_text)}


def _middle(
    channel: socket.socket,
    argv: list[str],
    cwd: str,
    env: dict[str, str],
    fds: list[int],
    pid_write: int,
) -> None:
    """The middle process: fork the case process and exit. Never returns."""
    try:
        if os.fork() == 0:
            # Its own session before the runner learns the pid: the runner may kill the
            # whole group at once (as subprocess's start_new_session does).
            os.setsid()
            # The harness's own setup comes before the pid: if it fails, this exits
            # here (the finally below) without a pid, the server refuses the start,
            # and the case starts the usual way. Nothing is blamed on the student.
            _set_up_case(channel, cwd, env, fds, pid_write)
            os.write(pid_write, str(os.getpid()).encode())
            os.close(pid_write)
            # Nothing runs until the runner has the pid and lets it go (SIGCONT): a
            # start the runner gave up on stays stopped, and the runner kills it.
            os.kill(os.getpid(), signal.SIGSTOP)
            _run_command(argv)
    finally:
        os._exit(0)


def _set_up_case(
    channel: socket.socket,
    cwd: str,
    env: dict[str, str],
    fds: list[int],
    pid_write: int,
) -> None:
    """Make this process what a new one started by the runner would be: the three
    pipes as stdin, stdout and stderr, nothing else open (but the pid pipe), the case
    directory as working directory, TMPDIR set."""
    # The socket is no longer ours: fd 0 becomes the program's stdin.
    channel.detach()
    for target, fd in enumerate(fds):
        os.dup2(fd, target)
    os.closerange(FORK_SERVER_FDS, pid_write)
    os.closerange(pid_write + 1, os.sysconf("SC_OPEN_MAX"))
    os.chdir(cwd)
    os.environ.update(env)
    # Read again from TMPDIR, as a new interpreter would.
    tempfile.tempdir = None


def _run_command(argv: list[str]) -> None:
    """Run the command the runner asked for, as a new interpreter would. Never
    returns."""
    code = EXIT_STUDENT_ERROR
    try:
        sys.argv = argv[1:]
        code = main(sys.argv)
    except BaseException:  # noqa: BLE001
        # What a new interpreter does with an error that escapes the program.
        traceback.print_exc()
    finally:
        _exit(code)


def _exit(code: int) -> None:
    # os._exit: a thread the student started must not keep the case alive, and their
    # atexit handlers have nothing left to do. What the student printed through the
    # original stdout object (now pointing at stderr) is flushed first.
    for stream in (sys.__stdout__, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except (OSError, ValueError):
            pass  # closed or broken by the student's code: nothing to save
    os._exit(code)


if __name__ == "__main__":
    _exit(main(sys.argv))
