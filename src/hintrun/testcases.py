"""The teacher's test file (FR-5a, D23) in its two kinds (D62).

A file without `kind` is a stdin file: each case is an input and the output expected
for it. A file with `kind: http` tests a web app (FR-74): a `database` SQL script and
cases made of request `steps`, each with what it expects, and an optional `db_check`.
Both are parsed with `yaml.safe_load` and validated by the strict models below, at
upload and again by the worker, so the worker never receives an unvalidated file.
"""

import json
import math
import sqlite3
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from hintrun.flask_harness import (
    _HEADER_NAME,
    DATABASE_FILE,
    ROW_BATCH,
    InvalidHarnessInputError,
    parse_input,
)
from hintrun.results import JudgeResult

NAME_MAX_LENGTH = 100
INPUT_MAX_LENGTH = 1000
OUTPUT_MAX_LENGTH = 1000
MAX_CASES_PER_TEST_FILE = 100
# The whole file, the CLI's and the web form's limit alike: 100 cases of about 2,000
# characters fit with room to spare.
MAX_TEST_FILE_BYTES = 256 * 1024
# Web files (FR-74).
DATABASE_MAX_LENGTH = 20_000
MAX_STEPS_PER_CASE = 10
PATH_MAX_LENGTH = 200
# Each query, header or form key and value, and a request's JSON body as compact JSON.
REQUEST_VALUE_MAX_LENGTH = 1000
# An expected text, and an expected JSON body as compact JSON.
EXPECTED_BODY_MAX_LENGTH = OUTPUT_MAX_LENGTH
DB_CHECK_QUERY_MAX_LENGTH = 1000
MAX_EXPECTED_ROWS = 50
# How long the database SQL and the check queries may run at upload, all together. The
# harness runs both in every case, inside the case's time limit, so this is kept far
# below it: ticket 059 defaults web assignments to 2000 ms per case.
SQL_CHECK_TIMEOUT_S = 0.25
# How long the worker's recheck after a harness exit 3 may run. Longer than at upload,
# so a busy host does not turn a sound file into a broken one; a recheck that runs out
# of time confirms nothing (SqlCheckUnconfirmedError).
SQL_RECHECK_TIMEOUT_S = 5.0
# The largest database the SQL may build, well under the sandbox's tmpfs
# (sandbox.tmp_size_mb), where it would fill the disk in every case and blame the
# students.
DATABASE_MAX_BYTES = 8 * 1024 * 1024
# SQLite instructions between two looks at the clock.
SQL_PROGRESS_STEPS = 10_000
# The largest string or blob the upload check lets the SQL make: one call such as
# zeroblob(900000000) would otherwise take that much memory in the web process at once.
SQL_VALUE_MAX_BYTES = 1_000_000

TestKind = Literal["stdin", "http"]
HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
_STRICT = ConfigDict(extra="forbid", frozen=True, strict=True)


class Case(BaseModel):
    model_config = _STRICT

    name: str = Field(min_length=1, max_length=NAME_MAX_LENGTH)
    hidden: bool = Field(default=False)
    input: str = Field(max_length=INPUT_MAX_LENGTH)
    expected_output: str = Field(max_length=OUTPUT_MAX_LENGTH)


class TestFile(BaseModel):
    model_config = _STRICT
    kind: ClassVar[TestKind] = "stdin"
    __test__: ClassVar[bool] = False  # a model, not a pytest test class

    cases: list[Case] = Field(min_length=1, max_length=MAX_CASES_PER_TEST_FILE)

    @model_validator(mode="after")
    def _names_are_unique(self) -> Self:
        _check_unique_names(self.cases)
        return self


# --- Web files (FR-74) ------------------------------------------------------------------


class Expect(BaseModel):
    """What one step's response must be. Only what is named is compared."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    status: int | None = Field(default=None, ge=100, le=599)
    # `json` in the file. Given, even as null, it is an expectation (expects_json).
    json_body: Any = Field(default=None, alias="json")
    text: str | None = Field(default=None, max_length=EXPECTED_BODY_MAX_LENGTH)
    headers: dict[str, str] | None = None

    @property
    def expects_json(self) -> bool:
        return "json_body" in self.model_fields_set

    @model_validator(mode="after")
    def _is_sound(self) -> Self:
        if self.expects_json:
            _check_json_data(self.json_body, "expect.json")
            if _json_size(self.json_body) > EXPECTED_BODY_MAX_LENGTH:
                raise ValueError(
                    f"expect.json is longer than {EXPECTED_BODY_MAX_LENGTH} characters"
                )
            if self.text is not None:
                raise ValueError("expect cannot have both json and text")
        names = [name.lower() for name in self.headers or {}]
        if len(names) != len(set(names)):
            raise ValueError("expect.headers names a header twice")
        for name, value in (self.headers or {}).items():
            _check_value_length(name, f"expect.headers {name!r}")
            _check_value_length(value, f"expect.headers {name!r}")
            # A response header never holds a line break, so this could never match
            # (a YAML block scalar ends with one).
            if "\n" in value or "\r" in value:
                raise ValueError(f"expect.headers {name!r} has a line break")
            # Nor is any header name not an HTTP token: the harness's own rule.
            if not _HEADER_NAME.fullmatch(name):
                raise ValueError(f"expect.headers {name!r} is not a header name")
        nothing = (
            self.status is None
            and not self.expects_json
            and self.text is None
            and not self.headers
        )
        if nothing:
            raise ValueError("expect must name status, json, text or headers")
        return self


class HttpStep(BaseModel):
    """One request. `json: null` is no body, like a missing `json`."""

    model_config = _STRICT

    method: HttpMethod
    path: str = Field(max_length=PATH_MAX_LENGTH)
    query: dict[str, str] | None = None
    headers: dict[str, str] | None = None
    form: dict[str, str] | None = None
    json_body: Any = Field(default=None, alias="json")
    expect: Expect | None = None

    @field_validator("path")
    @classmethod
    def _path_is_absolute(cls, path: str) -> str:
        if not path.startswith("/"):
            raise ValueError("path must start with /")
        return path

    @model_validator(mode="after")
    def _is_sound(self) -> Self:
        if self.form is not None and self.json_body is not None:
            raise ValueError("a step cannot have both form and json")
        for field, values in (
            ("query", self.query),
            ("headers", self.headers),
            ("form", self.form),
        ):
            for key, value in (values or {}).items():
                _check_value_length(key, f"{field} {key!r}")
                _check_value_length(value, f"{field} {key!r}")
        if self.json_body is not None:
            _check_json_data(self.json_body, "json")
            if _json_size(self.json_body) > REQUEST_VALUE_MAX_LENGTH:
                raise ValueError(
                    f"json is longer than {REQUEST_VALUE_MAX_LENGTH} characters"
                )
        return self


DbValue = int | float | str | None


class DbCheck(BaseModel):
    """A query run after the steps and the rows it must return, in order."""

    model_config = _STRICT

    query: str = Field(min_length=1, max_length=DB_CHECK_QUERY_MAX_LENGTH)
    rows: list[list[DbValue]] = Field(max_length=MAX_EXPECTED_ROWS)

    @field_validator("rows", mode="before")
    @classmethod
    def _only_values_sqlite_returns(cls, rows: Any) -> Any:
        # Type-strict comparison: anything SQLite never returns could never match.
        values = [
            value
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, list)
            for value in row
        ]
        if any(isinstance(value, bool) for value in values):
            raise ValueError("SQLite returns 1 and 0, not true and false")
        if any(
            isinstance(value, float) and not math.isfinite(value) for value in values
        ):
            raise ValueError("SQLite returns NULL, not NaN or infinity")
        return rows


class HttpCase(BaseModel):
    model_config = _STRICT

    name: str = Field(min_length=1, max_length=NAME_MAX_LENGTH)
    hidden: bool = Field(default=False)
    steps: list[HttpStep] = Field(min_length=1, max_length=MAX_STEPS_PER_CASE)
    db_check: DbCheck | None = None

    @model_validator(mode="after")
    def _expects_something(self) -> Self:
        # A step without `expect` is fine (a login before the real check), a case
        # without any expectation would pass for every app.
        if self.db_check is None and all(step.expect is None for step in self.steps):
            raise ValueError("a case must expect something: an expect or a db_check")
        return self


class HttpTestFile(BaseModel):
    model_config = _STRICT

    kind: Literal["http"]
    database: str = Field(min_length=1, max_length=DATABASE_MAX_LENGTH)
    cases: list[HttpCase] = Field(min_length=1, max_length=MAX_CASES_PER_TEST_FILE)

    @model_validator(mode="after")
    def _is_sound(self) -> Self:
        _check_unique_names(self.cases)
        # The harness's own validator, so what it refuses (a header name that is not
        # a token, a control character in a path, a query both in the path and in
        # `query`) is refused here and never blamed on a student (exit 2).
        for case in self.cases:
            try:
                parse_input(harness_request(self.database, case, output_limit_kb=1))
            except InvalidHarnessInputError as error:
                raise ValueError(f"case {case.name!r}: {error}") from None
        return self


AnyCase = Case | HttpCase
AnyTestFile = TestFile | HttpTestFile


def _check_unique_names(cases: Sequence[AnyCase]) -> None:
    names = [case.name for case in cases]
    if len(names) != len(set(names)):
        raise ValueError("Case names must be unique")


def _check_value_length(value: str, where: str) -> None:
    if len(value) > REQUEST_VALUE_MAX_LENGTH:
        raise ValueError(
            f"{where} is longer than {REQUEST_VALUE_MAX_LENGTH} characters"
        )


def _check_json_data(value: Any, where: str) -> None:
    """JSON data only: YAML also makes dates, sets, binary and non-string keys."""
    if value is None or isinstance(value, bool | int | str):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{where} holds {value}, which JSON does not have")
        return
    if isinstance(value, list):
        for item in value:
            _check_json_data(item, where)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                # ValueError, not TypeError: pydantic reports only ValueError.
                raise ValueError(f"{where} has a key that is not text: {key!r}")  # noqa: TRY004
            _check_json_data(item, where)
        return
    raise ValueError(
        f"{where} holds {type(value).__name__}, not JSON data (quote dates and times)"
    )


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def harness_request(database: str, case: HttpCase, *, output_limit_kb: int) -> str:
    """The case's stdin for the Flask harness (flask_harness's contract, ticket 057).

    Only the requests, the SQL and the check query: no `expect` and no `rows` ever
    enter the sandbox (D23), so a forged answer cannot see what it should say.
    """
    steps = [
        {
            "method": step.method,
            "path": step.path,
            "query": step.query,
            "headers": step.headers,
            "form": step.form,
            "json": step.json_body,
        }
        for step in case.steps
    ]
    return json.dumps(
        {
            "database_sql": database,
            "steps": steps,
            "db_check_query": None if case.db_check is None else case.db_check.query,
            "output_limit_kb": output_limit_kb,
        }
    )


class SqlCheckUnconfirmedError(ValueError):
    """The check could not finish: it ran out of time, or the host could not make its
    temporary database. At upload it refuses the file like any other ValueError; the
    worker's recheck takes it as no proof that the file is broken."""


class SqlCheckTimeoutError(SqlCheckUnconfirmedError):
    """The check ran out of time: the SQL or a query is slow, or the host was busy.
    Any other SqlCheckUnconfirmedError is the host's own failure (no temporary
    folder, no file descriptor)."""


class DbCheckQueryError(ValueError):
    """A case's db_check query does not run on the database SQL: the fault is in the
    cases, not in the SQL script (the web form shows it at the cases field)."""


def check_database_sql(test_file: HttpTestFile, *, timeout_s: float) -> None:
    """Run the database SQL and every check query as the harness does (FR-74).

    At upload (SQL_CHECK_TIMEOUT_S), so a script or a query that does not fit the
    schema is refused before any student runs into it; and by the worker
    (SQL_RECHECK_TIMEOUT_S), to confirm that a harness exit 3 is really the test
    file's (student code can fake it). Raises ValueError with SQLite's message,
    SqlCheckUnconfirmedError when the check itself could not finish.

    Like the harness: the SQL builds a database file, the connection is closed (a
    TEMP table or view is gone), and each query runs on a read-only connection,
    reading the rows the harness's own check reads. The file is in a private temporary
    directory. ATTACH and DETACH are refused (`VACUUM INTO` attaches too), so the SQL
    can write no other file; no value may grow past SQL_VALUE_MAX_BYTES (`zeroblob`),
    the database past DATABASE_MAX_BYTES, and the whole check stops after timeout_s.
    """
    deadline = time.monotonic() + timeout_s
    try:
        folder = tempfile.TemporaryDirectory(prefix="hintrun-sql-")
    except OSError as error:
        raise SqlCheckUnconfirmedError(
            f"The SQL could not be checked: {error}"
        ) from None
    with folder:
        database = Path(folder.name) / DATABASE_FILE
        _build(database, test_file.database, deadline, timeout_s)
        for case in test_file.cases:
            if case.db_check is not None:
                _check_query(
                    database, case.name, case.db_check.query, deadline, timeout_s
                )


def _build(database: Path, sql: str, deadline: float, timeout_s: float) -> None:
    try:
        connection = sqlite3.connect(database)
    except sqlite3.Error as error:
        raise SqlCheckUnconfirmedError(
            f"The SQL could not be checked: {error}"
        ) from None
    with _guarded(connection, deadline) as guarded:
        try:
            page_size = guarded.execute("PRAGMA page_size").fetchone()[0]
            guarded.execute(
                f"PRAGMA max_page_count = {DATABASE_MAX_BYTES // page_size}"
            )
            guarded.executescript(sql)
            guarded.commit()
            # Measured too: the SQL can change the page size or the page limit itself.
            pages = guarded.execute("PRAGMA page_count").fetchone()[0]
            size = pages * guarded.execute("PRAGMA page_size").fetchone()[0]
        # ValueError: a NUL character, which sqlite3 refuses before SQLite sees it.
        except (sqlite3.Error, ValueError) as error:
            if _interrupted(error):
                raise SqlCheckTimeoutError(
                    f"The database SQL failed: the database must build in under "
                    f"{timeout_s:g} s"
                ) from None
            if isinstance(error, sqlite3.Error) and _full(error):
                raise ValueError(_too_big_message()) from None
            raise ValueError(f"The database SQL failed: {error}") from None
    if size > DATABASE_MAX_BYTES:
        raise ValueError(_too_big_message())


def _check_query(
    database: Path, case_name: str, query: str, deadline: float, timeout_s: float
) -> None:
    uri = f"{database.as_uri()}?mode=ro"
    where = f"case {case_name!r}: the db_check query"
    try:
        reader = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as error:
        # The host's fault (no file descriptor left), not the query's, as in _build.
        raise SqlCheckUnconfirmedError(
            f"The SQL could not be checked: {error}"
        ) from None
    with _guarded(reader, deadline) as connection:
        try:
            connection.execute(query).fetchmany(ROW_BATCH)
        except (sqlite3.Error, ValueError) as error:
            if _interrupted(error):
                raise SqlCheckTimeoutError(
                    f"{where} must run in under {timeout_s:g} s"
                ) from None
            raise DbCheckQueryError(
                f"{where} does not run on the database SQL: {error}"
            ) from None


@contextmanager
def _guarded(
    connection: sqlite3.Connection, deadline: float
) -> Iterator[sqlite3.Connection]:
    """A connection that cannot attach files, grow huge values or run past deadline."""
    try:
        connection.set_authorizer(_refuse_attach)
        connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, SQL_VALUE_MAX_BYTES)
        connection.set_progress_handler(
            lambda: int(time.monotonic() > deadline), SQL_PROGRESS_STEPS
        )
        yield connection
    finally:
        connection.close()


def _interrupted(error: Exception) -> bool:
    return str(error) == "interrupted"


def _full(error: sqlite3.Error) -> bool:
    return error.sqlite_errorcode == sqlite3.SQLITE_FULL


def _too_big_message() -> str:
    return (
        f"The database SQL builds a database larger than "
        f"{DATABASE_MAX_BYTES // (1024 * 1024)} MB"
    )


def _refuse_attach(
    action: int,
    _arg1: str | None,
    _arg2: str | None,
    _db: str | None,
    _trigger: str | None,
) -> int:
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


# --- Reading a file -------------------------------------------------------------------


def parse_test_file(test_file_content: str) -> AnyTestFile:
    """Parse a test file: a web file if it says `kind: http`, else a stdin file."""
    try:
        data = yaml.safe_load(test_file_content)
        if isinstance(data, dict) and "kind" in data:
            if data["kind"] != "http":
                raise ValueError(f"kind must be http, not {data['kind']!r}")
            return HttpTestFile.model_validate(data)
        return TestFile.model_validate(data)
    except (yaml.YAMLError, ValidationError, ValueError) as e:
        raise ValueError(f"Invalid test file format: {e}") from e


class WebTestFileError(ValueError):
    """A web test file where only a stdin one fits (the row editor, FR-74)."""


def parse_stdin_test_file(test_file_content: str) -> TestFile:
    """A stdin test file, for the readers that only know input and expected output."""
    parsed = parse_test_file(test_file_content)
    if not isinstance(parsed, TestFile):
        raise WebTestFileError("This is a web test file, not a stdin one")
    return parsed


def file_kind(test_file: str) -> TestKind | None:
    """The kind of a stored test file; None if it does not parse."""
    try:
        return parse_test_file(test_file).kind
    except ValueError:
        return None


# An assignment exists, closed, from the first save of its title (FR-114), before it has
# tests. These are its test files then: they do not pass parse_test_file (an assignment
# needs a case to be judged), so every reader that must work on an assignment still
# being written goes through `stored_cases` and `stored_kind`, and the sandbox, the
# drafts and every form check keep the strict parser.
EMPTY_STDIN_FILE = "cases: []\n"
EMPTY_WEB_FILE = "kind: http\ndatabase: ''\ncases: []\n"


def empty_test_file(kind: TestKind) -> str:
    return EMPTY_WEB_FILE if kind == "http" else EMPTY_STDIN_FILE


def is_empty_test_file(test_file: str) -> bool:
    """Whether this is one of the two files above: no test written yet."""
    return test_file in (EMPTY_STDIN_FILE, EMPTY_WEB_FILE)


def stored_kind(test_file: str) -> TestKind | None:
    """The kind of a stored test file, also an empty one; None if it does not parse."""
    if test_file == EMPTY_WEB_FILE:
        return "http"
    if test_file == EMPTY_STDIN_FILE:
        return "stdin"
    return file_kind(test_file)


def stored_cases(test_file: str) -> list[AnyCase]:
    """The cases of a stored test file for the teacher's pages: none yet for an empty
    file, and none (never an error) for one that does not parse."""
    if is_empty_test_file(test_file):
        return []
    try:
        return list(parse_test_file(test_file).cases)
    except ValueError:
        return []


def cases_by_name(test_file: str) -> dict[str, AnyCase]:
    """The cases of a stored test file by name; empty if it does not parse.

    Shared by the teacher's and the student's result pages, so both look a case up the
    same way. Every stored file passed validation; if one ever does not, the pages still
    show the results, just without inputs.
    """
    try:
        return {case.name: case for case in parse_test_file(test_file).cases}
    except ValueError:
        return {}


def example_case(test_file: AnyTestFile) -> Case | None:
    """The case students see as the example (FR-31): the first visible one.

    Only a stdin file has one; a web file's is example_http_case.
    """
    if not isinstance(test_file, TestFile):
        return None
    return next((case for case in test_file.cases if not case.hidden), None)


def example_http_case(test_file: HttpTestFile) -> HttpCase | None:
    """The web case students see as the example (FR-31): the first visible one."""
    return next((case for case in test_file.cases if not case.hidden), None)


def visible_case(result: JudgeResult, current: Mapping[str, AnyCase]) -> AnyCase | None:
    """The case whose input and expected output may be shown for a result, to the
    student (FR-57) and to the model (FR-58); None if they may not.

    The one place visibility is decided: the case was visible when it ran (the stored
    result) and is still visible in the assignment's tests now. A hidden case never
    gives its input away (D39); a case gone from the tests has nothing to give.
    """
    if result.hidden:
        return None
    case = current.get(result.name)
    if case is None or case.hidden:
        return None
    return case
