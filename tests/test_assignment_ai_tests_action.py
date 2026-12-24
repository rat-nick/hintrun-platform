"""The "tests" action (FR-116, ticket 175): inputs from the LLM, expected outputs from
the teacher's solution in the sandbox.

Most tests call the action with a fake solution behind the real `AiRunSandbox` (so the
test files it builds pass the same checks a run's do). One goes through the worker and
the database, and one runs a real Python solution in the real sandbox (`-m malicious`,
needs Docker and the sandbox image).
"""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, cast

import psycopg
import pytest
from sandbox_helpers import REPO_CONFIG
from test_assignment_ai_runs import (
    new_assignment_without_check,
    run_of,
    run_round,
    teacher_of,
)

from hintrun import worker
from hintrun.assignment_ai import job
from hintrun.assignment_ai.actions import ACTIONS
from hintrun.assignment_ai.queue import RunRecorder, queue_ai_run
from hintrun.assignment_ai.tests_action import (
    CountNotOfferedError,
    NoProposalsError,
    NotStdinError,
    UnreadableAnswerError,
    run_tests_action,
)
from hintrun.assignment_ai.tests_prompt import TESTS_PROMPT_VERSION
from hintrun.assignment_ai.tools import ActionTools, AiRunSandbox
from hintrun.config import Settings, load_settings
from hintrun.drafts.tools import DraftSandbox
from hintrun.fake_llm import FakeLLM
from hintrun.judging import outputs_match
from hintrun.llm import LLMResult
from hintrun.results import JudgeResult, Outcome
from hintrun.runner import STEP_MARGIN_S, RunRequest, RunResult
from hintrun.testcases import INPUT_MAX_LENGTH, NAME_MAX_LENGTH, OUTPUT_MAX_LENGTH
from hintrun.testcases import parse_stdin_test_file as parse_tests

SOLUTION_MARKER = "SOLUTION_ONLY_IN_THE_SANDBOX"
SOLUTION = f"print(int(input()) * 2)  # {SOLUTION_MARKER}\n"


@pytest.fixture
def settings() -> Settings:
    return load_settings(REPO_CONFIG)


def request(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "Dupliranje",
        "description": "Učitaj ceo broj n i ispiši 2n.",
        "language": "python",
        "time_limit_ms": 1000,
        "memory_limit_mb": 64,
        "reference_solution": SOLUTION,
        "count": 6,
        "visible": 2,
        "edge_cases": True,
        "existing": [{"name": "primer", "input": "100\n"}],
    }
    return base | changes


def item(name: str, stdin: object, why: str = "hvata grešku", **extra: Any) -> Any:
    return {"name": name, "why": why, "input": stdin, **extra}


def answer(*items: Any) -> LLMResult:
    return answer_text(json.dumps({"tests": list(items)}))


def answer_text(text: str) -> LLMResult:
    return LLMResult(
        text=text, input_tokens=100, output_tokens=50, model="fake", latency_ms=1
    )


@dataclass(frozen=True)
class Ran:
    """How the fake solution ends on one input: `outcome` "ran" is a normal end."""

    output: str = ""
    outcome: str = "ran"
    stderr: str = ""


def doubled(stdin: str, call: int) -> Ran:
    return Ran(f"{int(stdin) * 2}\n")


class FakeSolution:
    """Stands in for the sandbox: `behaviour(input, call number)` says how the solution
    ends on each case, and a normal end is judged against the case's expected output as
    the worker judges it."""

    def __init__(self, behaviour: Callable[[str, int], Ran] = doubled) -> None:
        self.behaviour = behaviour
        self.calls: list[list[str]] = []
        self.codes: list[str] = []

    def __call__(
        self, *, code: str, cases_yaml: str, time_limit_ms: int, memory_limit_mb: int
    ) -> list[JudgeResult]:
        cases = parse_tests(cases_yaml).cases
        self.calls.append([case.input for case in cases])
        self.codes.append(code)
        results = []
        for case in cases:
            ran = self.behaviour(case.input, len(self.calls))
            outcome: Outcome
            if ran.outcome == "ran":
                matched = outputs_match(ran.output, case.expected_output)
                outcome = "passed" if matched else "failed"
            else:
                outcome = cast(Outcome, ran.outcome)
            results.append(
                JudgeResult(
                    name=case.name,
                    outcome=outcome,
                    output=ran.output,
                    duration_ms=1,
                    stderr_tail=ran.stderr,
                )
            )
        return results


class Renews:
    """The one part of a RunRecorder the sandbox uses."""

    def renew(self) -> None:
        pass


@dataclass
class Called:
    result: dict[str, Any]
    llm: FakeLLM
    solution: FakeSolution
    progress: list[dict[str, Any]]


def call(
    settings: Settings,
    llm_answer: LLMResult,
    solution: FakeSolution | None = None,
    **changes: Any,
) -> Called:
    llm = FakeLLM([llm_answer])
    solution = solution or FakeSolution()
    progress: list[dict[str, Any]] = []
    tools = ActionTools(
        llm=llm,
        sandbox=AiRunSandbox(
            settings,
            lambda language: DraftSandbox(run=solution, image_differs=lambda: False),
            cast(RunRecorder, Renews()),
        ),
        progress=progress.append,
        settings=settings,
    )
    result = run_tests_action(request(**changes), tools)
    return Called(result, llm, solution, progress)


def proposals(called: Called) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], called.result["proposals"])


def by_name(called: Called) -> dict[str, dict[str, Any]]:
    return {proposal["name"]: proposal for proposal in proposals(called)}


# --- the prompt -----------------------------------------------------------------------


def test_the_action_is_registered_as_tests_with_its_prompt_version() -> None:
    assert ACTIONS["tests"].run is run_tests_action
    assert ACTIONS["tests"].prompt_version == TESTS_PROMPT_VERSION


def test_the_prompt_has_the_text_and_the_existing_tests_but_never_the_solution(
    settings: Settings,
) -> None:
    called = call(
        settings,
        answer(item("četiri", "4")),
        count=8,
        existing=[{"name": "primer", "input": "100\n"}, {"name": "nula", "input": "0"}],
    )

    [prompt] = called.llm.prompts
    whole = prompt.system + prompt.user
    assert SOLUTION_MARKER not in whole
    assert "print(" not in whole
    assert "Dupliranje" in prompt.user
    assert "Učitaj ceo broj n i ispiši 2n." in prompt.user
    assert '- primer: "100\\n"' in prompt.user
    assert '- nula: "0"' in prompt.user
    assert "exactly 8 new inputs" in prompt.system
    assert "writing Python" in prompt.system
    # The solution still ran, in the sandbox only.
    assert called.solution.codes == [SOLUTION, SOLUTION]


@pytest.mark.parametrize(
    ("edge_cases", "said"),
    [(True, "include the edge cases"), (False, "asked for no edge cases")],
)
def test_the_prompt_follows_the_edge_cases_flag(
    settings: Settings, edge_cases: bool, said: str
) -> None:
    called = call(settings, answer(item("četiri", "4")), edge_cases=edge_cases)

    assert said in called.llm.prompts[0].system


# --- expected outputs -----------------------------------------------------------------


def test_an_expected_output_comes_from_the_solution_never_from_the_answer(
    settings: Settings,
) -> None:
    solution = FakeSolution(lambda stdin, call: Ran(f"{int(stdin) * 2}"))
    called = call(
        settings,
        answer(
            item("četiri", "4", expected="WRONG\n", expected_output="9\n"),
            item("pet", "5\n", output="11"),
        ),
        solution,
    )

    assert [
        (p["input"], p["expected_output"], p["status"]) for p in proposals(called)
    ] == [
        ("4\n", "8", "ok"),
        ("5\n", "10", "ok"),
    ]
    # One run per input, then one confirming run of both.
    assert solution.calls == [["4\n"], ["5\n"], ["4\n", "5\n"]]


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ("error", "crash"),
        ("tle", "timeout"),
        ("mle", "memory"),
        ("ole", "output_limit"),
    ],
)
def test_a_crash_timeout_memory_or_output_limit_fails_only_that_proposal(
    settings: Settings, outcome: str, reason: str
) -> None:
    def behaviour(stdin: str, call: int) -> Ran:
        if stdin == "0\n":
            return Ran("partial", outcome, "Traceback ...\nZeroDivisionError")
        return doubled(stdin, call)

    called = call(
        settings, answer(item("nula", "0"), item("dva", "2")), FakeSolution(behaviour)
    )

    failed, ok = proposals(called)
    assert failed["status"] == "failed"
    assert failed["reason"] == reason
    assert failed["expected_output"] is None
    assert failed["detail"] == "Traceback ...\nZeroDivisionError"
    assert (ok["status"], ok["expected_output"], ok["reason"]) == ("ok", "4\n", None)


def test_a_build_failure_fails_every_proposal_after_one_run(settings: Settings) -> None:
    solution = FakeSolution(
        lambda stdin, call: Ran("", "compile_error", "x.c:1: error")
    )
    called = call(
        settings, answer(item("a", "1"), item("b", "2"), item("c", "3")), solution
    )

    assert [(p["status"], p["reason"], p["detail"]) for p in proposals(called)] == [
        ("failed", "compile_error", "x.c:1: error")
    ] * 3
    assert solution.calls == [["1\n"]]


def test_the_confirming_run_fails_an_output_that_changes_or_a_peak_over_the_limit(
    settings: Settings,
) -> None:
    def behaviour(stdin: str, call: int) -> Ran:
        if stdin == "1\n" and call == 4:
            return Ran("drugačije\n")
        if stdin == "2\n" and call == 4:
            # Right output, peak over the limit: the worker's correct_mle.
            return Ran("4\n", "correct_mle")
        return doubled(stdin, call)

    called = call(
        settings,
        answer(item("a", "1"), item("b", "2"), item("c", "3")),
        FakeSolution(behaviour),
    )

    assert [
        (p["status"], p["reason"], p["expected_output"]) for p in proposals(called)
    ] == [
        ("failed", "nondeterministic", None),
        ("failed", "memory", None),
        ("ok", None, "6\n"),
    ]


def test_an_output_too_long_or_with_a_nul_fails_that_proposal(
    settings: Settings,
) -> None:
    def behaviour(stdin: str, call: int) -> Ran:
        if stdin == "1\n":
            return Ran("x" * OUTPUT_MAX_LENGTH)
        if stdin == "2\n":
            return Ran("a\x00b\n")
        return doubled(stdin, call)

    called = call(
        settings,
        answer(item("a", "1"), item("b", "2"), item("c", "3")),
        FakeSolution(behaviour),
    )

    assert [(p["status"], p["reason"]) for p in proposals(called)] == [
        ("failed", "output_too_long"),
        ("failed", "unstorable_output"),
        ("ok", None),
    ]
    # Only the one that can be a test went to the confirming run.
    assert called.solution.calls[-1] == ["3\n"]


# --- names, dropping, visibility, progress --------------------------------------------


def test_names_are_made_valid_and_unique(settings: Settings) -> None:
    long_name = "n" * (NAME_MAX_LENGTH + 20)
    called = call(
        settings,
        answer(
            item("  dva\n reda ", "1"),
            item("", "2"),
            item("primer", "4"),
            item("isto", "5"),
            item("isto", "6"),
            item(long_name, "7"),
            item(long_name, "8"),
        ),
        count=8,
    )

    names = [p["name"] for p in proposals(called)]
    assert names[:5] == ["dva reda", "Test 2", "primer (2)", "isto", "isto (2)"]
    assert names[5] == "n" * NAME_MAX_LENGTH
    assert names[6] == "n" * (NAME_MAX_LENGTH - 4) + " (2)"
    assert all(len(name) <= NAME_MAX_LENGTH for name in names)


def test_long_repeated_invalid_or_extra_inputs_are_dropped(settings: Settings) -> None:
    called = call(
        settings,
        answer(
            item("predug", "1" * (INPUT_MAX_LENGTH + 1)),
            item("kao primer", "100"),
            item("jedan", "1"),
            item("opet jedan", "1\n"),
            {"name": "bez ulaza", "why": "x"},
            item("broj", 7),
            item("nul", "1\x002"),
            item("dva", "2"),
            item("četiri", "4"),
            item("pet", "5"),
            item("šest", "6"),
            item("sedam", "7"),
            item("osam", "8"),
        ),
        count=6,
    )

    assert [p["name"] for p in proposals(called)] == [
        "jedan",
        "dva",
        "četiri",
        "pet",
        "šest",
        "sedam",
    ]
    assert called.result["dropped"] == {
        "invalid": 3,
        "too_long": 1,
        "duplicate": 2,
        "over_count": 1,
    }


def test_an_escaped_lone_surrogate_costs_its_proposal_not_the_run(
    settings: Settings,
) -> None:
    # json.dumps writes the surrogate as the escape "\ud800", as a model would.
    called = call(settings, answer(item("surogat", "1\ud800"), item("dva", "2")))

    assert [p["name"] for p in proposals(called)] == ["dva"]
    assert called.result["dropped"]["invalid"] == 1


def test_the_first_ok_proposals_up_to_the_visible_count_are_visible(
    settings: Settings,
) -> None:
    def behaviour(stdin: str, call: int) -> Ran:
        if stdin == "1\n":
            return Ran("", "error")
        return doubled(stdin, call)

    called = call(
        settings,
        answer(*(item(f"t{n}", str(n)) for n in range(1, 7))),
        FakeSolution(behaviour),
        visible=3,
    )

    assert [(p["name"], p["hidden"]) for p in proposals(called)] == [
        ("t1", True),
        ("t2", False),
        ("t3", False),
        ("t4", False),
        ("t5", True),
        ("t6", True),
    ]


def test_progress_names_the_stage_and_the_input_running(settings: Settings) -> None:
    called = call(settings, answer(item("a", "1"), item("b", "2")))

    assert called.progress == [
        {"stage": "inputs"},
        {"stage": "running", "current": 1, "total": 2},
        {"stage": "running", "current": 2, "total": 2},
    ]


# --- refusals ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"language": "flask"}, NotStdinError),
        ({"count": 7}, CountNotOfferedError),
        ({"visible": 5}, CountNotOfferedError),
    ],
)
def test_a_web_assignment_or_a_count_not_offered_is_refused_before_any_call(
    settings: Settings, changes: dict[str, Any], error: type[Exception]
) -> None:
    llm = FakeLLM([])
    with pytest.raises(error):
        run_tests_action(
            request(**changes),
            ActionTools(
                llm=llm,
                sandbox=cast(AiRunSandbox, None),
                progress=print,
                settings=settings,
            ),
        )
    assert llm.prompts == []


def test_an_answer_in_a_code_fence_is_read(settings: Settings) -> None:
    fenced = "```json\n" + json.dumps({"tests": [item("a", "1")]}) + "\n```"
    called = call(settings, answer_text(fenced))

    assert [p["input"] for p in proposals(called)] == ["1\n"]


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("Evo testova: ...", UnreadableAnswerError),
        (json.dumps({"tests": [item("kao primer", "100")]}), NoProposalsError),
        (json.dumps({"tests": []}), NoProposalsError),
    ],
)
def test_an_unreadable_or_empty_answer_fails_the_run(
    settings: Settings, text: str, error: type[Exception]
) -> None:
    with pytest.raises(error):
        call(settings, answer_text(text))


# --- through the worker ---------------------------------------------------------------


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    connection = psycopg.connect(db_url)
    try:
        yield connection
    finally:
        # The runs commit their rows: leave no teacher behind for the next test file.
        connection.rollback()
        connection.execute("TRUNCATE teachers, students CASCADE")
        connection.commit()
        connection.close()


@pytest.fixture(autouse=True)
def not_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hand-back marks the process as stopping; each test starts with a fresh one."""
    import threading

    monkeypatch.setattr(job, "_STOPPING", threading.Event())


def doubling_sandbox(
    settings: object, image: str, run: RunRequest, ready: object = None
) -> list[RunResult]:
    """run_submission for a solution that doubles its input."""
    return [
        RunResult(
            name=case.name,
            output=f"{int(case.input) * 2}\n",
            stderr_tail="",
            exit_code=0,
            duration_ms=1,
            killed_by=None,
        )
        for case in run.cases
    ]


def queue_tests_run(
    conn: psycopg.Connection, settings: Settings, **changes: Any
) -> int:
    run_id = queue_ai_run(
        conn,
        new_assignment_without_check(conn),
        teacher_of(conn),
        "tests",
        request(**changes),
        settings=settings,
    )
    conn.commit()
    return run_id


def test_a_queued_tests_run_stores_its_proposals_and_prompt_version(
    conn: psycopg.Connection, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "run_submission", doubling_sandbox)
    run_id = queue_tests_run(conn, settings)
    llm = FakeLLM([answer(item("četiri", "4", expected="WRONG"), item("pet", "5"))])

    run_round(conn, settings, llm)

    stored = run_of(conn, run_id)
    assert (stored.status, stored.prompt_version) == ("done", TESTS_PROMPT_VERSION)
    assert stored.result is not None
    assert [
        (p["name"], p["expected_output"], p["hidden"])
        for p in stored.result["proposals"]
    ] == [("četiri", "8\n", False), ("pet", "10\n", False)]
    assert SOLUTION_MARKER not in llm.prompts[0].system + llm.prompts[0].user


def test_a_tests_run_on_a_web_language_fails_with_the_reason(
    conn: psycopg.Connection, settings: Settings
) -> None:
    run_id = queue_tests_run(conn, settings, language="flask")

    run_round(conn, settings, FakeLLM([]))

    stored = run_of(conn, run_id)
    assert (stored.status, stored.reason) == ("failed", "NotStdinError")


# --- the real sandbox -----------------------------------------------------------------

REAL_SOLUTION = """\
n = input().strip()
if n == "pukni":
    raise ValueError("ne umem")
if n == "vrti":
    while True:
        pass
print(int(n) * 2)
"""


@pytest.mark.malicious
def test_the_real_sandbox_gives_one_ok_one_crash_and_one_timeout(
    conn: psycopg.Connection, settings: Settings, sandbox_owner_label: str
) -> None:
    sandbox = settings.sandbox.model_copy(update={"owner_label": sandbox_owner_label})
    real = settings.model_copy(update={"sandbox": sandbox})
    run_id = queue_tests_run(
        conn, real, reference_solution=REAL_SOLUTION, time_limit_ms=1000
    )
    llm = FakeLLM(
        [answer(item("dva", "21"), item("pukne", "pukni"), item("vrti", "vrti"))]
    )

    run_round(conn, real, llm)

    stored = run_of(conn, run_id)
    assert stored.status == "done", stored.reason
    assert stored.result is not None
    ok, crash, timeout = stored.result["proposals"]
    assert (ok["status"], ok["expected_output"], ok["hidden"]) == ("ok", "42\n", False)
    assert (crash["status"], crash["reason"], crash["expected_output"]) == (
        "failed",
        "crash",
        None,
    )
    assert "ValueError: ne umem" in crash["detail"]
    assert (timeout["status"], timeout["reason"]) == ("failed", "timeout")


def test_a_text_yaml_would_read_back_otherwise_costs_one_proposal_not_the_run(
    settings: Settings,
) -> None:
    # PyYAML reads U+0085 back as a line break: the test file would not be the text.
    def behaviour(stdin: str, call: int) -> Ran:
        if stdin == "2\n":
            return Ran("4\x85\n")
        return doubled(stdin, call)

    called = call(
        settings,
        answer(item("a", "1\x852"), item("b", "2"), item("c", "3")),
        FakeSolution(behaviour),
    )

    assert called.result["dropped"]["invalid"] == 1
    assert [(p["name"], p["status"], p["reason"]) for p in proposals(called)] == [
        ("b", "failed", "unstorable_output"),
        ("c", "ok", None),
    ]


def test_the_confirming_runs_fit_the_sandboxs_deadline_for_all_cases(
    settings: Settings,
) -> None:
    # A container gives all its cases at most sandbox.timeout_s together; a fuller one
    # would cut the last cases off as timeouts.
    time_limit_ms = 3000
    called = call(
        settings,
        answer(*(item(f"t{n}", str(n)) for n in range(1, 13))),
        count=12,
        time_limit_ms=time_limit_ms,
    )

    confirming = called.solution.calls[12:]
    per_case_s = time_limit_ms / 1000 + STEP_MARGIN_S
    assert len(confirming) > 1
    assert all(len(c) * per_case_s <= settings.sandbox.timeout_s for c in confirming)
    assert [stdin for c in confirming for stdin in c] == [
        f"{n}\n" for n in range(1, 13)
    ]
    assert all(p["status"] == "ok" for p in proposals(called))
