import datetime
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from flask_apps import NOTES_EXAMPLE, SHOP_TEST_FILE

from hintrun.flask_harness import parse_input
from hintrun.testcases import (
    MAX_CASES_PER_TEST_FILE,
    SQL_CHECK_TIMEOUT_S,
    Expect,
    HttpTestFile,
    SqlCheckUnconfirmedError,
    TestFile,
    check_database_sql,
    harness_request,
    parse_test_file,
)


def _case(name: str = "a", input_: str = "1", expected: str = "2") -> str:
    return (
        f"  - name: {name}\n    input: '{input_}'\n    expected_output: '{expected}'\n"
    )


def test_valid_file_parses() -> None:
    content = "cases:\n" + _case("first") + _case("second")

    result = parse_test_file(content)

    assert [case.name for case in result.cases] == ["first", "second"]
    assert result.cases[0].hidden is False


def test_duplicate_case_names_are_rejected() -> None:
    content = "cases:\n" + _case("same") + _case("same")

    with pytest.raises(ValueError, match="unique"):
        parse_test_file(content)


def test_empty_cases_list_is_rejected() -> None:
    with pytest.raises(ValueError, match="Invalid test file format"):
        parse_test_file("cases: []\n")


def test_non_string_input_is_rejected() -> None:
    # strict=True: YAML `input: 1` is an int and must not be coerced to "1".
    content = "cases:\n  - name: a\n    input: 1\n    expected_output: '2'\n"

    with pytest.raises(ValueError, match="valid string"):
        parse_test_file(content)


def test_unknown_key_is_rejected() -> None:
    content = "cases:\n" + _case() + "    timeout: 5\n"

    with pytest.raises(ValueError, match="timeout"):
        parse_test_file(content)


def test_too_many_cases_are_rejected() -> None:
    content = "cases:\n" + "".join(
        _case(f"c{i}") for i in range(MAX_CASES_PER_TEST_FILE + 1)
    )

    with pytest.raises(ValueError, match="at most"):
        parse_test_file(content)


@pytest.mark.parametrize("content", ["", ": [", "just a string", "- a\n- b\n"])
def test_malformed_or_wrong_shaped_yaml_is_rejected(content: str) -> None:
    with pytest.raises(ValueError, match="Invalid test file format"):
        parse_test_file(content)


def test_the_example_assignment_in_the_docs_is_a_valid_test_file() -> None:
    # The example is what teachers copy, so it must keep passing the real validation.
    example = Path(__file__).parent.parent / "docs/examples/assignment_sum/tests.yaml"

    result = parse_test_file(example.read_text(encoding="utf-8"))

    assert len(result.cases) >= 1
    assert any(case.hidden for case in result.cases)


# --- Web test files (FR-74, ticket 058) ------------------------------------------------


def _web_file() -> dict[str, Any]:
    """A small valid web file as data; each row below changes one thing in it."""
    return {
        "kind": "http",
        "database": "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);",
        "cases": [
            {
                "name": "login",
                "steps": [
                    {"method": "POST", "path": "/login", "form": {"user": "ana"}},
                    {"method": "GET", "path": "/me", "expect": {"status": 200}},
                ],
            }
        ],
    }


def _dump(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def _web(text: str) -> HttpTestFile:
    parsed = parse_test_file(text)
    assert isinstance(parsed, HttpTestFile)
    return parsed


def _second_expect(data: dict[str, Any]) -> Expect:
    expect = _web(_dump(data)).cases[0].steps[1].expect
    assert expect is not None
    return expect


def test_the_notes_example_is_a_valid_web_file() -> None:
    parsed = _web(NOTES_EXAMPLE)

    assert parsed.kind == "http"
    assert [case.name for case in parsed.cases] == [
        "login then profile",
        "missing api key",
        "register stores the user",
    ]
    assert parsed.cases[1].hidden is True
    second = parsed.cases[0].steps[1].expect
    assert second is not None and second.expects_json
    assert second.json_body == {"username": "ana"}
    db_check = parsed.cases[2].db_check
    assert db_check is not None and db_check.rows == [["ana"], ["maja"]]
    assert parsed.cases[2].steps[0].json_body == {
        "username": "maja",
        "password": "lozinka1",
    }


def test_a_file_without_kind_is_a_stdin_file() -> None:
    parsed = parse_test_file("cases:\n" + _case())

    assert isinstance(parsed, TestFile)
    assert parsed.kind == "stdin"


def test_expect_json_null_is_an_expectation_and_a_missing_one_is_not() -> None:
    data = _web_file()
    assert not _second_expect(data).expects_json

    data["cases"][0]["steps"][1]["expect"]["json"] = None

    assert _second_expect(data).expects_json


def test_a_step_without_expect_is_allowed_when_the_case_expects_elsewhere() -> None:
    data = _web_file()
    del data["cases"][0]["steps"][1]["expect"]
    data["cases"][0]["db_check"] = {"query": "SELECT name FROM users", "rows": []}

    parsed = _web(_dump(data))

    assert all(step.expect is None for step in parsed.cases[0].steps)


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    """A change at a dotted path of the valid file (list items by index)."""

    def change(data: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        target: Any = data
        for key in parents:
            target = target[int(key)] if key.isdigit() else target[key]
        target[int(last) if last.isdigit() else last] = value

    return change


STEP = "cases.0.steps.0"
EXPECT = "cases.0.steps.1.expect"
LONG = "x" * 1001
ONE_STEP = {"method": "GET", "path": "/", "expect": {"status": 200}}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        pytest.param(_set("kind", "web"), "kind must be http", id="unknown-kind"),
        pytest.param(_set("extra", 1), "extra", id="unknown-top-key"),
        pytest.param(_set(f"{STEP}.body", "x"), "body", id="unknown-step-key"),
        pytest.param(_set("cases.0.input", "x"), "input", id="unknown-case-key"),
        pytest.param(_set(f"{EXPECT}.body", "x"), "body", id="unknown-expect-key"),
        pytest.param(_set(f"{STEP}.method", "get"), "'GET'", id="lowercase-method"),
        pytest.param(_set(f"{STEP}.method", "HEAD"), "'GET'", id="method-not-offered"),
        pytest.param(_set(f"{STEP}.path", "login"), "start with /", id="relative-path"),
        pytest.param(
            _set(f"{STEP}.json", {"user": "ana"}),
            "both form and json",
            id="form-and-json",
        ),
        pytest.param(_set(EXPECT, None), "must expect something", id="nothing"),
        pytest.param(_set(EXPECT, {}), "must name status", id="empty-expect"),
        pytest.param(_set(f"{EXPECT}.status", 99), "100", id="status-too-low"),
        pytest.param(_set(f"{EXPECT}.status", 600), "599", id="status-too-high"),
        pytest.param(
            _set(f"{EXPECT}.status", "200"), "valid integer", id="status-text"
        ),
        pytest.param(
            _set(f"{STEP}.query", {"limit": 5}), "valid string", id="unquoted-query"
        ),
        pytest.param(
            _set(EXPECT, {"json": {"a": 1}, "text": "a"}),
            "both json and text",
            id="json-and-text",
        ),
        pytest.param(
            _set(EXPECT, {"json": {"when": datetime.date(2026, 1, 1)}}),
            "not JSON data",
            id="date-in-json",
        ),
        pytest.param(
            _set(EXPECT, {"json": {1: "a"}}), "not text", id="int-key-in-json"
        ),
        pytest.param(
            _set(EXPECT, {"json": float("nan")}), "JSON does not have", id="nan-in-json"
        ),
        pytest.param(
            _set(EXPECT, {"headers": {"Location": "/a", "location": "/b"}}),
            "twice",
            id="header-named-twice",
        ),
        pytest.param(
            _set(EXPECT, {"headers": {"Location": "/a\n"}}),
            "line break",
            id="header-with-newline",
        ),
        pytest.param(
            _set(EXPECT, {"headers": {"Content Type": "text/plain"}}),
            "not a header name",
            id="expected-header-name-not-a-token",
        ),
        pytest.param(
            _set(f"{STEP}.headers", {"X Key": "a"}),
            "is not valid",
            id="bad-header-name",
        ),
        pytest.param(
            _set("cases.0.db_check", {"query": "SELECT 1", "rows": [[True]]}),
            "1 and 0",
            id="boolean-in-rows",
        ),
        pytest.param(
            _set("cases.0.db_check", {"query": "SELECT 1", "rows": [[float("nan")]]}),
            "not NaN",
            id="nan-in-rows",
        ),
        pytest.param(
            _set("cases.0.db_check", {"query": "SELECT 1", "rows": ["a"]}),
            "valid list",
            id="row-not-a-list",
        ),
        pytest.param(_set("database", ""), "at least 1", id="empty-database"),
        # The limits (ticket 058, Constraints and defaults).
        pytest.param(_set("database", "x" * 20_001), "20000", id="database-too-long"),
        pytest.param(
            _set("cases.0.steps", [ONE_STEP] * 11), "at most 10", id="too-many-steps"
        ),
        pytest.param(_set(f"{STEP}.path", "/" + "a" * 200), "200", id="path-too-long"),
        pytest.param(_set(f"{STEP}.query", {"q": LONG}), "1000", id="query-too-long"),
        pytest.param(
            _set(f"{STEP}.headers", {"X-Key": LONG}), "1000", id="header-too-long"
        ),
        pytest.param(_set(f"{STEP}.form", {"user": LONG}), "1000", id="form-too-long"),
        pytest.param(
            _set(STEP, {"method": "POST", "path": "/", "json": {"a": LONG}}),
            "1000",
            id="json-body-too-long",
        ),
        pytest.param(_set(f"{EXPECT}.text", LONG), "1000", id="expected-text-too-long"),
        pytest.param(
            _set(EXPECT, {"json": ["x" * 500, "y" * 500]}),
            "1000",
            id="expected-json-too-long",
        ),
        pytest.param(
            _set("cases.0.db_check", {"query": "SELECT 1" + " " * 1000, "rows": []}),
            "1000",
            id="check-query-too-long",
        ),
        pytest.param(
            _set("cases.0.db_check", {"query": "SELECT 1", "rows": [[1]] * 51}),
            "at most 50",
            id="too-many-rows",
        ),
        pytest.param(_set("cases.0.name", "n" * 101), "100", id="name-too-long"),
    ],
)
def test_invalid_web_files_are_rejected_with_a_clear_message(
    change: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = _web_file()
    change(data)

    with pytest.raises(ValueError, match=message):
        parse_test_file(_dump(data))


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(_set(f"{EXPECT}.text", "a"), id="status-and-text"),
        pytest.param(_set(f"{STEP}.path", "/login?next=/"), id="query-in-the-path"),
        pytest.param(_set(f"{STEP}.method", "DELETE"), id="delete"),
        pytest.param(_set(f"{STEP}.form", None), id="no-body"),
        pytest.param(_set("cases.0.steps", [ONE_STEP] * 10), id="ten-steps"),
        pytest.param(_set(f"{STEP}.query", {"q": "x" * 1000}), id="longest-value"),
        pytest.param(
            _set(
                "cases.0.db_check", {"query": "SELECT 1", "rows": [[1, 1.5, "a", None]]}
            ),
            id="every-sqlite-type-in-rows",
        ),
    ],
)
def test_web_files_at_the_edges_are_accepted(
    change: Callable[[dict[str, Any]], None],
) -> None:
    data = _web_file()
    change(data)

    _web(_dump(data))


def test_web_case_names_are_unique_and_limited_in_number() -> None:
    data = _web_file()
    data["cases"] = data["cases"] * 2
    with pytest.raises(ValueError, match="unique"):
        parse_test_file(_dump(data))

    data["cases"] = [
        {**data["cases"][0], "name": f"c{i}"}
        for i in range(MAX_CASES_PER_TEST_FILE + 1)
    ]
    with pytest.raises(ValueError, match="at most"):
        parse_test_file(_dump(data))


def test_a_query_both_in_the_path_and_in_query_is_refused_like_the_harness() -> None:
    data = _web_file()
    _set(f"{STEP}.path", "/login?a=1")(data)
    _set(f"{STEP}.query", {"b": "2"})(data)

    with pytest.raises(ValueError, match=r"'login'.*query both in path and in query"):
        parse_test_file(_dump(data))


def test_the_harness_request_carries_no_expectation() -> None:
    parsed = _web(SHOP_TEST_FILE)

    for case in parsed.cases:
        sent = harness_request(parsed.database, case, output_limit_kb=64)
        request = json.loads(sent)
        assert set(request) == {
            "database_sql",
            "steps",
            "db_check_query",
            "output_limit_kb",
        }
        for step in request["steps"]:
            assert set(step) == {"method", "path", "query", "headers", "form", "json"}
        parse_input(sent)  # the harness takes it as it is


# --- The SQL at upload (FR-74) ----------------------------------------------------------


def _with_sql(database: str, query: str | None = None) -> HttpTestFile:
    data = _web_file()
    data["database"] = database
    if query is not None:
        data["cases"][0]["db_check"] = {"query": query, "rows": []}
    return _web(_dump(data))


def test_the_sql_of_a_good_file_passes() -> None:
    for text in (NOTES_EXAMPLE, SHOP_TEST_FILE):
        check_database_sql(_web(text), timeout_s=SQL_CHECK_TIMEOUT_S)


@pytest.mark.parametrize(
    ("database", "query", "message"),
    [
        pytest.param("CREATE TABLE (", None, "database SQL failed", id="syntax"),
        pytest.param(
            "CREATE TABLE t (x);",
            "SELECT x FROM missing",
            "'login'.*no such table: missing",
            id="query-on-a-table-the-schema-lacks",
        ),
        pytest.param(
            "CREATE TABLE t (x);",
            "SELECT x FROM t; SELECT 1",
            "one statement",
            id="two-statements",
        ),
        pytest.param(
            "CREATE TABLE t (x);",
            "INSERT INTO t VALUES (1) RETURNING x",
            "readonly",
            id="query-writes",
        ),
        pytest.param(
            "ATTACH DATABASE 'x.db' AS other;",
            None,
            "not authorized|authorization denied",
            id="attach",
        ),
        pytest.param(
            "CREATE TABLE t (x); VACUUM INTO 'copy.db';",
            None,
            "not authorized|authorization denied",
            id="vacuum-into-a-file",
        ),
        pytest.param(
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
            "SELECT count(*) FROM c;",
            None,
            "the database must build in under 0.25 s",
            id="endless",
        ),
        pytest.param(
            "CREATE TABLE t (x);",
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
            "SELECT count(*) FROM c",
            "must run in under 0.25 s",
            id="endless-query",
        ),
        # The sandbox's tmpfs would fill up in every case and blame the students.
        pytest.param(
            "CREATE TABLE t (b); WITH RECURSIVE c(x) AS "
            "(SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 12) "
            "INSERT INTO t SELECT zeroblob(900000) FROM c;",
            None,
            "larger than 8 MB",
            id="database-over-8-mb",
        ),
        pytest.param(
            "PRAGMA page_size = 65536; PRAGMA max_page_count = 1000000; "
            "CREATE TABLE t (b); WITH RECURSIVE c(x) AS "
            "(SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 12) "
            "INSERT INTO t SELECT zeroblob(900000) FROM c;",
            None,
            "larger than 8 MB",
            id="over-8-mb-past-its-own-page-limit",
        ),
        # As in the harness: the database is closed after the SQL, so a TEMP view is
        # gone when the check query runs.
        pytest.param(
            "CREATE TABLE t (x); CREATE TEMP VIEW v AS SELECT x FROM t;",
            "SELECT x FROM v",
            "no such table: v",
            id="temp-view",
        ),
        # The harness reads up to 256 rows of the fresh database, so does the check.
        pytest.param(
            "CREATE TABLE t (j); INSERT INTO t VALUES ('{}'), ('not json');",
            "SELECT json_extract(j, '$.a') FROM t",
            "malformed JSON",
            id="a-bad-second-row",
        ),
        pytest.param(
            "CREATE TABLE t (b); INSERT INTO t VALUES (zeroblob(900000000));",
            None,
            "too big",
            id="huge-value",
        ),
    ],
)
def test_sql_that_does_not_run_is_refused_at_upload(
    database: str,
    query: str | None,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)  # where a file would land if SQLite wrote one

    with pytest.raises(ValueError, match=message):
        check_database_sql(_with_sql(database, query), timeout_s=SQL_CHECK_TIMEOUT_S)

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("database", "query"),
    [
        pytest.param(
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
            "SELECT count(*) FROM c;",
            None,
            id="sql-out-of-time",
        ),
        pytest.param(
            "CREATE TABLE t (x);",
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
            "SELECT count(*) FROM c",
            id="query-out-of-time",
        ),
    ],
)
def test_a_check_that_runs_out_of_time_is_unconfirmed(
    database: str, query: str | None
) -> None:
    # The worker's recheck must not call such a file broken (ticket 058 review).
    with pytest.raises(SqlCheckUnconfirmedError):
        check_database_sql(_with_sql(database, query), timeout_s=0.05)


def test_a_host_without_a_temporary_folder_cannot_confirm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_folder(prefix: str) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr("hintrun.testcases.tempfile.TemporaryDirectory", no_folder)

    with pytest.raises(SqlCheckUnconfirmedError, match="could not be checked"):
        check_database_sql(_web(NOTES_EXAMPLE), timeout_s=SQL_CHECK_TIMEOUT_S)
