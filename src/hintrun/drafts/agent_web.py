"""Test-file edits the draft agent makes for a web draft (FR-74, ticket 117), the web
sibling of `agent_cases`: a hidden case's expectations come from what the reference app
answered, and a wrong app's killing requests become a new hidden case.

A hidden case's steps that have an `expect`, and its `db_check`, are filled: the model
writes placeholders there (web_prompts.PLACEHOLDER_EXPECT, PLACEHOLDER_ROWS), and each
`expect` is replaced whole by the reference's status and body, the rows by the rows
its query returned. The filled values are the data the judge compares (`web_runs`), so
a filled case passes the reference by construction. Pure functions on FR-74's YAML,
tested apart from the graph.
"""

from typing import Any

import yaml
from pydantic import ValidationError

from hintrun.drafts.agent_cases import ADDED_CASE_NAMES, PROBE_NAME
from hintrun.drafts.contract import CaseRun, StepAnswer, WebAnswer
from hintrun.drafts.queue import storable_text
from hintrun.test_case_form import BlockStyleDumper
from hintrun.testcases import (
    EXPECTED_BODY_MAX_LENGTH,
    MAX_EXPECTED_ROWS,
    MAX_TEST_FILE_BYTES,
    DbCheck,
    Expect,
    HttpTestFile,
    parse_test_file,
)

# The probe's placeholder expectation: a case must expect something to parse, and
# the probe is only read for its answers.
_PLACEHOLDER = {"status": 200}


class FileTooLargeError(ValueError):
    """The edited test file would be past MAX_TEST_FILE_BYTES."""


class UnstorableTextError(ValueError):
    """A value would not read back from YAML as it was (a NEL, U+0085, in a body):
    `where` names the case, or the database SQL."""

    def __init__(self, where: str) -> None:
        super().__init__(f"{where} has characters YAML cannot keep")
        self.where = where


def filled_expect(step: StepAnswer) -> dict[str, Any]:
    """The step's expectation as the reference answered it: its status, its body as
    JSON data when it is JSON, else as text (StepAnswer.body says why), and each
    header the step's own expect named, with the first value the app sent under it
    (the judge matches any of them)."""
    expect: dict[str, Any] = {"status": step.status}
    if step.body_is_json:
        expect["json"] = step.body
    else:
        expect["text"] = step.body
    if step.headers:
        expect["headers"] = {
            name: values[0] for name, values in step.headers.items() if values
        }
    return expect


def fill_problem(web: WebAnswer) -> str | None:
    """Why this answer cannot be stored as a case's expectations, in a line for the
    model, or None when it can. Only the checked steps (a mark) and the db_check
    count: a step without `expect` is not filled."""
    if web.truncated:
        return "the answers filled the output limit, so they cannot all be stored"
    for number, step in enumerate(web.steps, start=1):
        if step.mark is None:
            continue
        too_long_text = (
            not step.body_is_json and len(step.body) > EXPECTED_BODY_MAX_LENGTH
        )
        if step.body_cut or too_long_text:
            return (
                f"step {number}: the body is longer than {EXPECTED_BODY_MAX_LENGTH} "
                "characters, too long for a test file"
            )
        for name, values in step.headers.items():
            if not values:
                return f"step {number}: the app sent no {name} header, which it expects"
            if name in step.cut_headers:
                return f"step {number}: the {name} header is too long for a test file"
        try:
            Expect.model_validate(filled_expect(step))
        except ValidationError as error:
            return f"step {number}: the answer cannot be stored: {_first(error)}"
    if web.db_error is not None:
        return f"db_check: the query failed after the steps: {web.db_error}"
    if web.db_rows is not None:
        if web.db_rows_cut or len(web.db_rows) > MAX_EXPECTED_ROWS:
            return (
                f"db_check: the query returned more than {MAX_EXPECTED_ROWS} rows, "
                "too many for a test file"
            )
        try:
            DbCheck.model_validate({"query": "SELECT 1", "rows": web.db_rows})
        except ValidationError as error:
            return f"db_check: the rows cannot be stored: {_first(error)}"
    return None


def left_to_fix(case: CaseRun) -> bool:
    """Whether a case of a web run, left after the hidden cases the reference answered
    were filled, is one revise must fix: it did not pass, or it is hidden, so its
    answers could not be filled (placeholders that passed check next to nothing)."""
    return case.outcome != "passed" or case.hidden


def with_web_answers(cases_yaml: str, answers: dict[str, WebAnswer]) -> str:
    """The test file with the cases named in `answers` filled from them: each step
    with an `expect`, and the db_check's rows. Raises ValueError when the result is
    not a test file the form takes (check `fill_problem` first)."""
    data = _data(cases_yaml)
    for case in data["cases"]:
        web = answers.get(case["name"])
        if web is None:
            continue
        for step, answer in zip(case["steps"], web.steps, strict=True):
            # As the judge marks it: `expect: null` is no expectation.
            if step.get("expect") is not None:
                step["expect"] = filled_expect(answer)
        if case.get("db_check") is not None and web.db_rows is not None:
            case["db_check"]["rows"] = web.db_rows
    return _dump(data)


def web_probe_file(
    cases_yaml: str, steps: list[dict[str, Any]], query: str | None
) -> str:
    """A one-case test file on the draft's database to learn what an app answers to
    `steps` (and the rows `query` returns after them): every step and the query carry
    a placeholder, so `with_web_answers` can fill the whole case. Raises ValueError
    when the steps or the query are not a valid case."""
    case: dict[str, Any] = {
        "name": PROBE_NAME,
        "hidden": True,
        "steps": [{**step, "expect": dict(_PLACEHOLDER)} for step in steps],
    }
    if query is not None:
        case["db_check"] = {"query": query, "rows": []}
    data = _data(cases_yaml)
    return _dump({"kind": "http", "database": data["database"], "cases": [case]})


def with_hidden_web_case(cases_yaml: str, probe_yaml: str, ui_language: str) -> str:
    """The test file with the probe's one case added as a hidden case, under a name no
    case has yet. Raises ValueError past the file's limits."""
    data = _data(cases_yaml)
    added = _data(probe_yaml)["cases"][0]
    base = ADDED_CASE_NAMES.get(ui_language, ADDED_CASE_NAMES["en"])
    names = {case["name"] for case in data["cases"]}
    number = 1
    while f"{base} {number}" in names:
        number += 1
    added["name"] = f"{base} {number}"
    added["hidden"] = True
    data["cases"].append(added)
    return _dump(data)


def web_database(cases_yaml: str) -> str:
    """The test file's database SQL."""
    database: str = _data(cases_yaml)["database"]
    return database


def _data(cases_yaml: str) -> dict[str, Any]:
    """The file as plain data, only what it sets (so `json: null` stays an
    expectation), as the tools ran it (storable_text)."""
    parsed = parse_test_file(storable_text(cases_yaml))
    if not isinstance(parsed, HttpTestFile):
        # A ValueError as for any file that is not a valid web one: callers handle
        # them alike.
        raise ValueError("not a web test file")  # noqa: TRY004
    return parsed.model_dump(by_alias=True, exclude_unset=True)


def _dump(data: dict[str, Any]) -> str:
    """FR-74 YAML in the form's style. Raises ValueError if it is not a valid test
    file, FileTooLargeError past the size limit, and UnstorableTextError if it would
    not read back as the same data, so an edit can never store a file that means
    something else. ValueErrors, not bugs: the values come from a generated app's
    answers, which cost a case, not the draft."""
    try:
        valid = HttpTestFile.model_validate(data)
    except ValidationError as error:
        raise ValueError(_first(error)) from None
    meant = valid.model_dump(by_alias=True, exclude_unset=True)
    text = yaml.dump(
        meant,
        Dumper=BlockStyleDumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    if len(text.encode("utf-8")) > MAX_TEST_FILE_BYTES:
        raise FileTooLargeError(
            f"the test file would be larger than {MAX_TEST_FILE_BYTES} bytes"
        )
    try:
        read_back = _data(text)
    except ValueError:
        raise UnstorableTextError("the test file") from None
    if read_back != meant:
        raise UnstorableTextError(_first_difference(meant, read_back))
    return text


def _first_difference(meant: dict[str, Any], read_back: dict[str, Any]) -> str:
    """Where a file that did not read back as it was differs first."""
    if meant["database"] != read_back["database"]:
        return "the database SQL"
    for case, back in zip(meant["cases"], read_back["cases"], strict=False):
        if case != back:
            return f"case {case['name']!r}"
    return "the test file"


def _first(error: ValidationError) -> str:
    first = error.errors()[0]
    where = ".".join(str(part) for part in first["loc"])
    return f"{where}: {first['msg']}" if where else first["msg"]
