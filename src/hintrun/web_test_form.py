"""The two fields behind a web assignment's tests (FR-74, ticket 059).

A teacher pastes (or uploads) the database SQL in one field and writes the cases as
YAML in the other. They are joined into the one test file the worker reads, checked
by parse_test_file and by 058's check_database_sql before anything is stored. There
is no second SQL check here.

Problems are stable codes with the parser's own message as detail; the words around
them are chosen in the template (D30).
"""

from dataclasses import dataclass
from typing import Any

import yaml
from werkzeug.datastructures import FileStorage

from hintrun.test_case_form import BlockStyleDumper
from hintrun.testcases import (
    DATABASE_MAX_LENGTH,
    MAX_TEST_FILE_BYTES,
    SQL_CHECK_TIMEOUT_S,
    DbCheckQueryError,
    HttpTestFile,
    SqlCheckUnconfirmedError,
    check_database_sql,
    parse_test_file,
)

# One character is at most 4 bytes in UTF-8: a larger upload cannot fit the limit.
MAX_UTF8_BYTES_PER_CHAR = 4
UTF8_BOM = "﻿"


# What a new web assignment starts with in the tests field (ticket 062): real YAML in the
# format of FR-74, so a teacher edits a working example instead of composing one. The
# db_check stays a comment because the SQL field starts empty and a query against
# missing tables would fail the save.
EXAMPLE_CASES = """\
# Primer testova: zamenite ga svojim. Ključevi ostaju na engleskom.
cases:
  - name: početna strana
    steps:
      - method: GET
        path: /
        expect: {status: 200, text: Zdravo}
  - name: lista stavki
    steps:
      - method: GET
        path: /api/items
        query: {limit: "2"}
        expect:
          status: 200
          json: [{name: olovka}, {name: sveska}]
  - name: prijava
    steps:
      - method: POST
        path: /login
        form: {username: ana, password: tajna123}
        expect: {status: 302, headers: {location: /me}}
      - method: GET
        path: /me
        expect: {status: 200, json: {username: ana}}
    # Provera baze posle koraka (SQL iznad mora da ima tabelu users):
    # db_check:
    #   query: SELECT username FROM users ORDER BY id
    #   rows: [[ana]]
"""


@dataclass(frozen=True)
class WebFields:
    """The two fields as typed (or as read back from a stored file)."""

    database: str = ""
    cases: str = ""


@dataclass(frozen=True)
class WebProblem:
    # "sql" or "cases": the field the message belongs to.
    field: str
    code: str
    detail: str = ""


@dataclass(frozen=True)
class WebBuild:
    test_file: str | None
    problems: list[WebProblem]


def fields_from_test_file(test_file: str) -> WebFields:
    """The fields for the edit page: the SQL, and the rest of the file as YAML."""
    data = yaml.safe_load(test_file)
    database = data.pop("database")
    data.pop("kind")
    return WebFields(database=database, cases=_dump(data))


def read_sql_upload(file: FileStorage | None) -> tuple[str | None, WebProblem | None]:
    """The text of an uploaded .sql file, or a problem. None, None: no file chosen.

    UTF-8 only, at most DATABASE_MAX_LENGTH characters (the limit of the file itself).
    The file name is only looked at for its ending and is never stored or logged.
    """
    if file is None or not file.filename:
        return None, None
    if not file.filename.lower().endswith(".sql"):
        return None, WebProblem("sql", "upload_type")
    raw = file.stream.read(DATABASE_MAX_LENGTH * MAX_UTF8_BYTES_PER_CHAR + 1)
    if len(raw) > DATABASE_MAX_LENGTH * MAX_UTF8_BYTES_PER_CHAR:
        return None, WebProblem("sql", "upload_too_long")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, WebProblem("sql", "upload_text")
    text = text.removeprefix(UTF8_BOM).replace("\r\n", "\n")
    if len(text) > DATABASE_MAX_LENGTH:
        return None, WebProblem("sql", "upload_too_long")
    return text, None


def build_test_file(fields: WebFields) -> WebBuild:
    """The test file for these fields, or every problem found."""
    problems: list[WebProblem] = []
    if fields.database.strip() == "":
        problems.append(WebProblem("sql", "sql_missing"))
    elif len(fields.database) > DATABASE_MAX_LENGTH:
        problems.append(WebProblem("sql", "sql_too_long"))
    cases = _read_cases(fields.cases, problems)
    if problems or cases is None:
        return WebBuild(None, problems)

    text = _dump({"kind": "http", "database": fields.database, **cases})
    if len(text.encode("utf-8")) > MAX_TEST_FILE_BYTES:
        return WebBuild(None, [WebProblem("cases", "file_too_long")])
    try:
        parsed = parse_test_file(text)
    except ValueError as error:
        return WebBuild(None, [WebProblem("cases", "file_invalid", str(error))])
    if not isinstance(parsed, HttpTestFile):  # not reachable: the text says kind: http
        return WebBuild(None, [WebProblem("cases", "cases_kind")])
    try:
        # 058's upload check: the SQL, and every db_check query, on SQLite in memory.
        check_database_sql(parsed, timeout_s=SQL_CHECK_TIMEOUT_S)
    except DbCheckQueryError as error:
        # The query is in the cases, so the cases field is where to fix it.
        return WebBuild(None, [WebProblem("cases", "cases_db_check", str(error))])
    except SqlCheckUnconfirmedError:
        # Out of time or no temporary folder: no proof that the SQL is wrong.
        return WebBuild(None, [WebProblem("sql", "sql_unconfirmed")])
    except ValueError as error:
        return WebBuild(None, [WebProblem("sql", "sql_invalid", str(error))])
    return WebBuild(text, [])


def _read_cases(text: str, problems: list[WebProblem]) -> dict[str, Any] | None:
    if text.strip() == "":
        problems.append(WebProblem("cases", "cases_missing"))
        return None
    if len(text.encode("utf-8")) > MAX_TEST_FILE_BYTES:
        problems.append(WebProblem("cases", "file_too_long"))
        return None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        problems.append(WebProblem("cases", "cases_yaml", str(error)))
        return None
    if not isinstance(data, dict):
        problems.append(WebProblem("cases", "cases_shape"))
        return None
    if "database" in data:
        problems.append(WebProblem("cases", "cases_database"))
        return None
    if data.get("kind", "http") != "http":
        problems.append(WebProblem("cases", "cases_kind"))
        return None
    data.pop("kind", None)
    return data


def _dump(data: dict[str, Any]) -> str:
    return yaml.dump(
        data,
        Dumper=BlockStyleDumper,
        allow_unicode=True,
        sort_keys=False,
        # None: lists and maps of plain values stay on one line, as teachers write them.
        default_flow_style=None,
    )
