import json
from dataclasses import asdict
from typing import Any

import pytest
from sandbox_helpers import HOST_PYTHON_PROGRAM

from hintrun.runner import CaseInput, InvalidSandboxInputError, parse_input


def make_payload(**overrides: Any) -> str:
    # One valid payload that each test breaks in exactly one place.
    payload: dict[str, Any] = {
        "code": "print(1)",
        "time_limit_ms": 1000,
        "memory_limit_mb": 64,
        "output_limit_kb": 8,
        "cases": [{"name": "case1", "input": ""}],
        "program": asdict(HOST_PYTHON_PROGRAM),
    }
    payload.update(overrides)
    return json.dumps(payload)


def test_valid_input() -> None:
    input_str = '{"code": "print(\\"Hello, World!\\")", "time_limit_ms": 1000, "memory_limit_mb": 64, "output_limit_kb": 8, "cases": [{"name": "case1", "input": ""}], "program": {"source_file": "s.py", "run_command": ["python3", "{source}"], "baseline_command": ["python3"]}}'
    run_request = parse_input(input_str)
    assert run_request.code == 'print("Hello, World!")'
    assert run_request.time_limit_ms == 1000
    assert run_request.memory_limit_mb == 64
    assert run_request.output_limit_kb == 8
    assert len(run_request.cases) == 1
    assert run_request.cases[0].name == "case1"
    assert run_request.cases[0].input == ""


@pytest.mark.parametrize(
    "missing_key",
    ["code", "time_limit_ms", "memory_limit_mb", "output_limit_kb", "cases", "program"],
)
def test_missing_top_level_keys(missing_key: str) -> None:
    payload = json.loads(make_payload())
    del payload[missing_key]

    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(json.dumps(payload))

    assert str(e.value) == f"Missing required key: {missing_key}"


@pytest.mark.parametrize("input_str", ["", "not json", "{", '{"code": }'])
def test_invalid_json(input_str: str) -> None:
    with pytest.raises(InvalidSandboxInputError, match="Invalid JSON input"):
        parse_input(input_str)


@pytest.mark.parametrize("input_str", ["[]", "5", '"text"', "null", "true"])
def test_top_level_must_be_an_object(input_str: str) -> None:
    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(input_str)
    assert str(e.value) == "Input must be a JSON object."


@pytest.mark.parametrize("code", [5, None, ["print(1)"], {"a": 1}])
def test_code_must_be_a_string(code: Any) -> None:
    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(make_payload(code=code))
    assert str(e.value) == "The 'code' field must be a string."


# bool is a subclass of int in Python, so True/False need their own cases.
@pytest.mark.parametrize(
    "field", ["time_limit_ms", "memory_limit_mb", "output_limit_kb"]
)
@pytest.mark.parametrize("value", [True, False, 0, -1, 1.5, "1", None, [1]])
def test_limits_must_be_positive_integers(field: str, value: Any) -> None:
    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(make_payload(**{field: value}))
    assert str(e.value) == f"The '{field}' field must be a positive integer."


@pytest.mark.parametrize("cases", ["case1", 5, None, {"name": "a", "input": ""}])
def test_cases_must_be_a_list(cases: Any) -> None:
    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(make_payload(cases=cases))
    assert str(e.value) == "The 'cases' field must be a list."


def test_cases_must_not_be_empty() -> None:
    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(make_payload(cases=[]))
    assert str(e.value) == "The 'cases' list must contain at least one case."


@pytest.mark.parametrize("case", [5, "case1", None, [], ["name", "input"]])
def test_case_must_be_an_object(case: Any) -> None:
    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(make_payload(cases=[case]))
    assert str(e.value) == "Case at index 0 must be a JSON object."


@pytest.mark.parametrize(
    "case",
    [{"name": "case1"}, {"input": ""}, {}],
    ids=["missing-input", "missing-name", "empty-object"],
)
def test_case_must_have_name_and_input(case: dict[str, Any]) -> None:
    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(make_payload(cases=[case]))
    assert str(e.value) == "Case at index 0 must contain 'name' and 'input' fields."


@pytest.mark.parametrize("field", ["name", "input"])
@pytest.mark.parametrize("value", [5, None, True, ["a"]])
def test_case_fields_must_be_strings(field: str, value: Any) -> None:
    case = {"name": "case1", "input": ""}
    case[field] = value
    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(make_payload(cases=[case]))
    assert str(e.value) == f"The '{field}' field in case at index 0 must be a string."


def test_error_reports_the_index_of_the_bad_case() -> None:
    cases = [{"name": "ok", "input": ""}, {"name": "ok2", "input": ""}, {"name": "bad"}]

    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(make_payload(cases=cases))

    assert "index 2" in str(e.value)


def test_error_message_never_contains_the_submitted_values() -> None:
    # Student code and case inputs must not reach logs (privacy rules).
    secret = "SECRET-STUDENT-CODE"
    payload = make_payload(code=secret, time_limit_ms=True)

    with pytest.raises(InvalidSandboxInputError) as e:
        parse_input(payload)

    assert secret not in str(e.value)


def test_expected_output_is_ignored() -> None:
    # D23: expected outputs must never enter the container, so they are not kept.
    cases = [{"name": "case1", "input": "5\n", "expected_output": "15\n"}]

    run_request = parse_input(make_payload(cases=cases))

    assert run_request.cases == [CaseInput(name="case1", input="5\n")]


def test_empty_and_multiline_input_are_valid() -> None:
    cases = [{"name": "empty", "input": ""}, {"name": "multi", "input": "1\n2\n3\n"}]

    run_request = parse_input(make_payload(cases=cases))

    assert [case.input for case in run_request.cases] == ["", "1\n2\n3\n"]


# --- The program: the language profile's commands (D55) -------------------------------


def program_payload(**overrides: Any) -> dict[str, Any]:
    program: dict[str, Any] = asdict(HOST_PYTHON_PROGRAM)
    program.update(overrides)
    return program


def test_the_program_is_parsed_with_its_commands() -> None:
    program = program_payload(
        build_command=["nasm", "{source}"], build_time_limit_ms=10_000
    )

    run_request = parse_input(make_payload(program=program))

    assert run_request.program.source_file == HOST_PYTHON_PROGRAM.source_file
    assert run_request.program.run_command == HOST_PYTHON_PROGRAM.run_command
    assert run_request.program.build_command == ["nasm", "{source}"]
    assert run_request.program.build_time_limit_ms == 10_000


def test_a_program_without_a_build_has_none() -> None:
    run_request = parse_input(make_payload())

    assert run_request.program.build_command is None
    assert run_request.program.build_time_limit_ms is None


@pytest.mark.parametrize("source_file", ["", ".", "..", "../x.py", "a/b.py", 5, None])
def test_the_source_file_must_be_a_plain_file_name(source_file: Any) -> None:
    with pytest.raises(InvalidSandboxInputError, match="source_file"):
        parse_input(make_payload(program=program_payload(source_file=source_file)))


@pytest.mark.parametrize("field", ["run_command", "baseline_command"])
@pytest.mark.parametrize("value", [[], "python3 x.py", [""], ["python3", 5], None])
def test_commands_must_be_lists_of_non_empty_strings(field: str, value: Any) -> None:
    # Argument lists only: a string would have to go through a shell.
    with pytest.raises(InvalidSandboxInputError, match=field):
        parse_input(make_payload(program=program_payload(**{field: value})))


@pytest.mark.parametrize("missing", ["source_file", "run_command", "baseline_command"])
def test_program_keys_are_required(missing: str) -> None:
    program = program_payload()
    del program[missing]

    with pytest.raises(InvalidSandboxInputError, match=missing):
        parse_input(make_payload(program=program))


FORK_SERVER = {
    "fork_server_command": ["python3", "/sandbox/flask_harness.py", "--fork-server"],
    "fork_server_start_timeout_ms": 1000,
    "fork_server_reply_timeout_ms": 500,
}


def test_a_fork_server_is_optional_and_kept_with_its_timeouts() -> None:
    without = parse_input(make_payload())
    with_server = parse_input(make_payload(program=program_payload(**FORK_SERVER)))

    assert without.program.fork_server_command is None
    assert without.program.fork_server_start_timeout_ms is None
    assert (
        with_server.program.fork_server_command == (FORK_SERVER["fork_server_command"])
    )
    assert with_server.program.fork_server_start_timeout_ms == 1000
    assert with_server.program.fork_server_reply_timeout_ms == 500


@pytest.mark.parametrize("value", [[], "python3 server.py", [""], ["python3", 5]])
def test_a_fork_server_command_must_be_a_list_of_non_empty_strings(value: Any) -> None:
    program = program_payload(**{**FORK_SERVER, "fork_server_command": value})

    with pytest.raises(InvalidSandboxInputError, match="fork_server_command"):
        parse_input(make_payload(program=program))


@pytest.mark.parametrize(
    "name", ["fork_server_start_timeout_ms", "fork_server_reply_timeout_ms"]
)
@pytest.mark.parametrize("value", [None, 0, -1, True, 1.5])
def test_a_fork_server_needs_positive_whole_timeouts(name: str, value: Any) -> None:
    program = program_payload(**{**FORK_SERVER, name: value})

    with pytest.raises(InvalidSandboxInputError, match=name):
        parse_input(make_payload(program=program))


def test_fork_server_timeouts_without_a_fork_server_are_refused() -> None:
    program = program_payload(fork_server_start_timeout_ms=1000)

    with pytest.raises(InvalidSandboxInputError, match="fork_server_start_timeout"):
        parse_input(make_payload(program=program))


def test_a_build_needs_its_time_limit() -> None:
    program = program_payload(build_command=["make"], build_time_limit_ms=None)

    with pytest.raises(InvalidSandboxInputError, match="build_time_limit_ms"):
        parse_input(make_payload(program=program))


def test_a_build_time_limit_without_a_build_is_refused() -> None:
    program = program_payload(build_command=None, build_time_limit_ms=1000)

    with pytest.raises(InvalidSandboxInputError, match="build_time_limit_ms"):
        parse_input(make_payload(program=program))


def test_the_program_must_be_an_object() -> None:
    with pytest.raises(InvalidSandboxInputError, match="program"):
        parse_input(make_payload(program=["python3"]))
