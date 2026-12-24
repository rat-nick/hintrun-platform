"""The draft agent's graph (FR-90, ticket 100), node by node, with a scripted LLM and
fake tools: no database, no sandbox, no provider."""

import json

import pytest
from pydantic import ValidationError

from hintrun.drafts import agent
from hintrun.drafts.agent import NOTES, State, build_graph, graph_agent
from hintrun.drafts.agents import agent_by_name
from hintrun.drafts.contract import (
    CaseRun,
    Draft,
    DraftAgent,
    DraftBudgetExceeded,
    DraftLost,
    DraftRequest,
    RunReport,
)
from hintrun.drafts.prompts import (
    DRAFT_PROMPT_VERSION,
    EXAMPLE_CASES_YAML,
    WrongSolution,
    WrongSolutions,
    draft_system,
    wrong_solutions_prompt,
    wrong_solutions_system,
)
from hintrun.drafts.stub import stub_draft
from hintrun.fake_llm import FakeLLM
from hintrun.llm import LLMResult, LLMTimeoutError
from hintrun.sandbox import SandboxError
from hintrun.testcases import (
    INPUT_MAX_LENGTH,
    OUTPUT_MAX_LENGTH,
    parse_stdin_test_file,
)

TOPIC = "while loops: sum the digits of a number"


def case_run(
    name: str,
    outcome: str = "passed",
    *,
    hidden: bool = False,
    expected: str = "3\n",
    actual: str = "3\n",
    stderr: str = "",
) -> CaseRun:
    return CaseRun(
        name=name,
        hidden=hidden,
        outcome=outcome,
        expected=expected,
        actual=actual,
        stderr=stderr,
    )


def report(*cases: CaseRun) -> RunReport:
    passed = bool(cases) and all(case.outcome == "passed" for case in cases)
    return RunReport(cases=list(cases), all_passed=passed, problems=[])


PASSED = report(case_run("small"))
# A visible case with a wrong expected output or a wrong reference: revise's to fix.
FAILED = report(
    case_run("small"),
    case_run("one digit", "failed", expected="7\n", actual="0\n"),
)


def probe(actual: str, outcome: str = "failed") -> RunReport:
    """A run on a killing input: the probe file's expected output is empty, so a
    program that prints something "fails" and reports what it printed."""
    return report(case_run("probe", outcome, hidden=True, expected="", actual=actual))


class FakeTools:
    """Tools with scripted answers: each `run_cases` call takes the next report, or
    raises it when it is an exception; the solutions and test files it was given are
    kept for the test. A call past the script, or to `check_cases`, which the graph
    does not use, is a bug in the graph, so it fails loudly."""

    def __init__(self, reports: list[RunReport | BaseException] | None = None) -> None:
        self._reports = list(reports or [])
        self.solutions: list[str] = []
        self.test_files: list[str] = []
        self.limits: list[tuple[int | None, int | None]] = []

    def check_cases(self, cases_yaml: str) -> list[str]:
        raise AssertionError("check_cases is not used")

    def run_cases(
        self,
        solution: str,
        cases_yaml: str,
        time_limit_ms: int | None = None,
        memory_limit_mb: int | None = None,
    ) -> RunReport:
        self.solutions.append(solution)
        self.test_files.append(cases_yaml)
        self.limits.append((time_limit_ms, memory_limit_mb))
        if not self._reports:
            raise AssertionError("run_cases was called more often than scripted")
        scripted = self._reports.pop(0)
        if isinstance(scripted, BaseException):
            raise scripted
        return scripted


def answer(text: str) -> LLMResult:
    return LLMResult(
        text=text, input_tokens=0, output_tokens=0, model="fake", latency_ms=0
    )


def drafted(draft: Draft) -> LLMResult:
    return answer(draft.model_dump_json())


def numbered_draft(number: int) -> Draft:
    """A draft told apart from the others by its title and reference solution. Its
    cases are the stub's: small, negative, and a hidden one named "large"."""
    return stub_draft("en").model_copy(
        update={"title": f"Draft {number}", "reference_solution": f"print({number})\n"}
    )


# Three wrong solutions, told apart by their code.
THREE_WRONG = WrongSolutions(
    wrong_solutions=[
        WrongSolution(
            mistake="off by one in the loop",
            code="print('wrong 1')\n",
            killing_input="-8 12",
        ),
        WrongSolution(
            mistake="misses a zero", code="print('wrong 2')\n", killing_input="0 0"
        ),
        WrongSolution(
            mistake="divides with /", code="print('wrong 3')\n", killing_input="7 2"
        ),
    ]
)
WRONG_CODES = [wrong.code for wrong in THREE_WRONG.wrong_solutions]
# The three wrong solutions' runs when the cases catch every one of them.
ALL_CAUGHT = [FAILED, FAILED, FAILED]


def wrong_solutions(solutions: WrongSolutions = THREE_WRONG) -> LLMResult:
    return answer(solutions.model_dump_json())


# drafts.max_rounds in config.toml; the tests set their own, so they need no settings.
MAX_ROUNDS = 3


def request(ui_language: str = "en") -> DraftRequest:
    return DraftRequest(
        topic=TOPIC,
        language="python",
        language_label="Python",
        test_kind="stdin",
        ui_language=ui_language,
        max_rounds=MAX_ROUNDS,
        default_time_limit_ms=1000,
        default_memory_limit_mb=64,
    )


def initial_state(ui_language: str = "en") -> State:
    return agent.initial_state(request(ui_language))


def cases_of(draft: Draft) -> dict[str, tuple[bool, str, str]]:
    """name -> (hidden, input, expected output)."""
    return {
        case.name: (case.hidden, case.input, case.expected_output)
        for case in parse_stdin_test_file(draft.cases_yaml).cases
    }


# --- step 2: the draft node ---------------------------------------------------------


def test_the_draft_node_turns_the_llm_answer_into_a_draft() -> None:
    expected = stub_draft("en")
    llm = FakeLLM([drafted(expected), wrong_solutions()])

    final = build_graph(llm, FakeTools([PASSED, *ALL_CAUGHT])).invoke(initial_state())

    assert final["draft"] == expected


def test_the_draft_prompt_carries_the_topic_and_the_text_language() -> None:
    llm = FakeLLM([drafted(stub_draft("sr")), wrong_solutions()])
    tools = FakeTools([PASSED, *ALL_CAUGHT])

    build_graph(llm, tools).invoke(initial_state(ui_language="sr"))

    assert TOPIC in llm.prompts[0].user
    assert "Serbian, in Latin script" in llm.prompts[0].user


def test_every_prompt_of_a_c_draft_is_about_c() -> None:
    # The graph hands the request to all three prompts, not only to the first.
    c_request = DraftRequest(
        topic=TOPIC,
        language="c",
        language_label="C",
        test_kind="stdin",
        ui_language="en",
        max_rounds=MAX_ROUNDS,
        default_time_limit_ms=1000,
        default_memory_limit_mb=64,
    )
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), drafted(numbered_draft(2)), wrong_solutions()])
    tools = FakeTools([FAILED, PASSED, *ALL_CAUGHT])

    build_graph(llm, tools).invoke(agent.initial_state(c_request))

    assert [prompt.system for prompt in llm.prompts] == [
        draft_system(c_request),
        draft_system(c_request),
        wrong_solutions_system(c_request),
    ]


def test_the_draft_prompt_names_every_field_the_parser_expects() -> None:
    # A field added to Draft but not to the prompt would fail every real draft.
    for field in Draft.model_fields:
        assert f'"{field}"' in draft_system(request()), field


def test_the_example_cases_parse_and_leave_hidden_outputs_empty() -> None:
    cases = parse_stdin_test_file(EXAMPLE_CASES_YAML).cases

    assert all(case.expected_output for case in cases if not case.hidden)
    assert all(case.expected_output == "" for case in cases if case.hidden)


def test_an_answer_that_is_not_a_draft_is_refused() -> None:
    llm = FakeLLM([answer("Here is your assignment: ...")])

    with pytest.raises(ValidationError):
        build_graph(llm, FakeTools()).invoke(initial_state())


# --- step 3: the verifier and the revise loop ---------------------------------------


def test_a_draft_that_passes_at_once_is_not_revised() -> None:
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), wrong_solutions()])
    tools = FakeTools([PASSED, *ALL_CAUGHT])

    final = build_graph(llm, tools).invoke(initial_state())

    assert final["rounds_remaining"] == MAX_ROUNDS
    assert final["best_draft"] == first
    assert final["feedback"] is None
    assert len(llm.prompts) == 2
    assert tools.solutions == [first.reference_solution, *WRONG_CODES]


def test_a_failing_draft_is_revised_until_it_passes() -> None:
    first, second = numbered_draft(1), numbered_draft(2)
    llm = FakeLLM([drafted(first), drafted(second), wrong_solutions()])
    tools = FakeTools([FAILED, PASSED, *ALL_CAUGHT])

    final = build_graph(llm, tools).invoke(initial_state())

    assert final["rounds_remaining"] == MAX_ROUNDS - 1
    assert final["draft"] == second
    assert final["best_draft"] == second
    # Each draft was run, the revised one included.
    references = [first.reference_solution, second.reference_solution]
    assert tools.solutions == [*references, *WRONG_CODES]


def test_the_revise_prompt_carries_the_draft_and_only_the_failing_cases() -> None:
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), drafted(numbered_draft(2)), wrong_solutions()])
    tools = FakeTools([FAILED, PASSED, *ALL_CAUGHT])

    build_graph(llm, tools).invoke(initial_state())

    revise_user = llm.prompts[1].user
    assert first.reference_solution in revise_user
    assert "'one digit': wrong output" in revise_user
    assert "Expected output:\n7\n" in revise_user
    assert "Actual output:\n0\n" in revise_user
    # Left to itself the model recomputed a wrong expected output by hand (step 6).
    assert "copied character for character" in revise_user
    # The case that passed points at nothing to fix.
    assert "'small'" not in revise_user


def test_a_test_file_that_does_not_parse_reaches_the_revise_prompt() -> None:
    broken = RunReport(
        cases=[], all_passed=False, problems=["cases.0.input: Field required"]
    )
    llm = FakeLLM(
        [drafted(numbered_draft(1)), drafted(numbered_draft(2)), wrong_solutions()]
    )
    tools = FakeTools([broken, PASSED, *ALL_CAUGHT])

    build_graph(llm, tools).invoke(initial_state())

    assert "cases.0.input: Field required" in llm.prompts[1].user


def test_a_draft_that_never_passes_stops_at_the_round_limit() -> None:
    drafts = [numbered_draft(n) for n in range(MAX_ROUNDS + 1)]
    llm = FakeLLM([drafted(draft) for draft in drafts])
    tools = FakeTools([FAILED] * (MAX_ROUNDS + 1))

    final = build_graph(llm, tools).invoke(initial_state())

    # The first draft and MAX_ROUNDS revisions, each run once; then it gives up.
    assert final["rounds_remaining"] == 0
    assert len(llm.prompts) == MAX_ROUNDS + 1
    assert len(tools.solutions) == MAX_ROUNDS + 1
    assert final["best_draft"] is None
    assert final["draft"] == drafts[-1]


# --- hidden cases: their expected output is the reference's ---------------------------


def test_a_hidden_cases_expected_output_is_what_the_reference_prints() -> None:
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), wrong_solutions()])
    run = report(
        case_run("small"),
        case_run("negative"),
        case_run("large", "failed", hidden=True, expected="", actual="42\n"),
    )

    final = build_graph(llm, FakeTools([run, *ALL_CAUGHT])).invoke(initial_state())

    # Filled, not revised: one LLM call for the draft, one for the wrong solutions.
    assert len(llm.prompts) == 2
    filled = final["draft"]
    assert cases_of(filled)["large"] == (True, "1000000 2000000\n", "42\n")
    assert cases_of(filled)["small"] == cases_of(first)["small"]
    assert final["best_draft"] == filled


def test_a_hidden_case_the_reference_crashes_on_goes_to_revise() -> None:
    llm = FakeLLM(
        [drafted(numbered_draft(1)), drafted(numbered_draft(2)), wrong_solutions()]
    )
    crashed = report(
        case_run("small"),
        case_run("large", "error", hidden=True, actual="", stderr="ZeroDivisionError"),
    )

    final = build_graph(llm, FakeTools([crashed, PASSED, *ALL_CAUGHT])).invoke(
        initial_state()
    )

    assert final["rounds_remaining"] == MAX_ROUNDS - 1
    assert "'large': the program crashed" in llm.prompts[1].user


def test_a_hidden_output_too_long_to_store_goes_to_revise() -> None:
    llm = FakeLLM(
        [drafted(numbered_draft(1)), drafted(numbered_draft(2)), wrong_solutions()]
    )
    too_long = report(
        case_run("small"),
        case_run("large", "failed", hidden=True, expected="", actual="x" * 1001),
    )

    final = build_graph(llm, FakeTools([too_long, PASSED, *ALL_CAUGHT])).invoke(
        initial_state()
    )

    assert final["rounds_remaining"] == MAX_ROUNDS - 1


def test_a_visible_cases_wrong_output_is_never_overwritten() -> None:
    # The visible cases are the model's independent check of the reference.
    drafts = [numbered_draft(n) for n in range(MAX_ROUNDS + 1)]
    llm = FakeLLM([drafted(draft) for draft in drafts])

    final = build_graph(llm, FakeTools([FAILED] * (MAX_ROUNDS + 1))).invoke(
        initial_state()
    )

    assert final["best_draft"] is None
    assert cases_of(final["draft"]) == cases_of(drafts[-1])


# --- wrong solutions and their killing inputs ---------------------------------------


def test_the_wrong_solutions_prompt_names_every_field_the_parser_expects() -> None:
    system = wrong_solutions_system(request())
    assert '"wrong_solutions"' in system
    for field in WrongSolution.model_fields:
        assert f'"{field}"' in system, field


def test_the_wrong_solutions_prompt_shows_the_reference_but_not_the_cases() -> None:
    draft = stub_draft("en")

    prompt = wrong_solutions_prompt(request(), draft)

    assert draft.reference_solution in prompt.user
    assert draft.description_md in prompt.user
    # The cases are what the wrong solutions test; the model must not aim at them.
    assert "expected_output" not in prompt.user


@pytest.mark.parametrize("count", [0, 2, 4])
def test_an_answer_without_exactly_three_wrong_solutions_is_refused(count: int) -> None:
    one = {"mistake": "off by one", "code": "print(0)\n", "killing_input": "1"}
    text = json.dumps({"wrong_solutions": [one] * count})

    with pytest.raises(ValidationError):
        WrongSolutions.model_validate_json(text)


def test_a_wrong_solution_without_a_killing_input_or_with_an_extra_key_is_refused() -> (
    None
):
    missing = {"mistake": "off by one", "code": "print(0)\n"}
    extra = {**missing, "killing_input": "1", "explanation": "..."}

    for one in (missing, extra):
        with pytest.raises(ValidationError):
            WrongSolutions.model_validate_json(
                json.dumps({"wrong_solutions": [one] * 3})
            )


def test_a_wrong_solution_its_killing_input_exposes_becomes_a_hidden_case() -> None:
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), wrong_solutions()])
    tools = FakeTools(
        # The first wrong solution passes every case; on its killing input the
        # reference prints 4, the wrong solution 12. The other two are caught.
        [PASSED, PASSED, probe("4\n"), probe("12\n"), FAILED, FAILED]
    )

    final = build_graph(llm, tools).invoke(initial_state())

    added = cases_of(final["draft"])["extra hidden case 1"]
    assert added == (True, "-8 12\n", "4\n")
    assert final["best_draft"] == final["draft"]
    assert final["survivors"] == []
    # The probes ran the reference, then the wrong solution, on the killing input.
    assert tools.solutions[2:4] == [first.reference_solution, WRONG_CODES[0]]
    assert "-8 12" in tools.test_files[2]
    # The next wrong solution already meets the new case.
    assert "extra hidden case 1" in tools.test_files[4]
    # No revise: the case was added without asking the model.
    assert len(llm.prompts) == 2


def test_a_wrong_solution_that_prints_the_same_on_its_killing_input_survives() -> None:
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), wrong_solutions()])
    # The third one, `count // 1 + 1` in his draft 6: the same output as the reference.
    tools = FakeTools([PASSED, FAILED, FAILED, PASSED, probe("5\n"), probe("5\n")])

    final = build_graph(llm, tools).invoke(initial_state())

    assert final["survivors"] == [THREE_WRONG.wrong_solutions[2]]
    assert cases_of(final["draft"]) == cases_of(first)


def test_a_wrong_solution_that_crashes_on_its_killing_input_is_exposed() -> None:
    llm = FakeLLM([drafted(numbered_draft(1)), wrong_solutions()])
    crash = probe("", outcome="error")
    tools = FakeTools([PASSED, PASSED, probe("4\n"), crash, FAILED, FAILED])

    final = build_graph(llm, tools).invoke(initial_state())

    assert cases_of(final["draft"])["extra hidden case 1"][2] == "4\n"
    assert final["survivors"] == []


def test_a_killing_input_the_reference_cannot_run_shows_nothing() -> None:
    llm = FakeLLM([drafted(numbered_draft(1)), wrong_solutions()])
    # The reference crashes on it: not an input the task allows. The wrong solution
    # is not run on it.
    tools = FakeTools([PASSED, PASSED, probe("", outcome="error"), FAILED, FAILED])

    final = build_graph(llm, tools).invoke(initial_state())

    assert final["survivors"] == [THREE_WRONG.wrong_solutions[0]]
    assert len(tools.solutions) == 5


def test_a_killing_input_too_long_for_a_case_is_not_run() -> None:
    long_input = THREE_WRONG.wrong_solutions[0].model_copy(
        update={"killing_input": "1" * (INPUT_MAX_LENGTH + 1)}
    )
    three = WrongSolutions(
        wrong_solutions=[long_input, *THREE_WRONG.wrong_solutions[1:]]
    )
    llm = FakeLLM([drafted(numbered_draft(1)), wrong_solutions(three)])
    tools = FakeTools([PASSED, PASSED, FAILED, FAILED])

    final = build_graph(llm, tools).invoke(initial_state())

    assert final["survivors"] == [long_input]


def test_two_exposed_wrong_solutions_add_two_cases_named_in_the_text_language() -> None:
    llm = FakeLLM([drafted(numbered_draft(1)), wrong_solutions()])
    tools = FakeTools(
        [
            # First wrong solution: exposed by -8 12.
            PASSED,
            PASSED,
            probe("4\n"),
            probe("12\n"),
            # Second: exposed by 0 0. Third: caught.
            PASSED,
            probe("0\n"),
            probe("1\n"),
            FAILED,
        ]
    )

    final = build_graph(llm, tools).invoke(initial_state(ui_language="sr"))

    cases = cases_of(final["draft"])
    assert cases["dodatni skriveni primer 1"] == (True, "-8 12\n", "4\n")
    assert cases["dodatni skriveni primer 2"] == (True, "0 0\n", "0\n")


def test_a_wrong_solutions_answer_that_is_not_valid_is_refused() -> None:
    llm = FakeLLM([drafted(numbered_draft(1)), answer("1. off by one: ...")])

    with pytest.raises(ValidationError):
        build_graph(llm, FakeTools([PASSED])).invoke(initial_state())


# --- step 5: the agent, and how a run ends ------------------------------------------


def test_the_graph_agent_is_registered_and_has_the_agents_shape() -> None:
    # mypy checks the assignment: graph_agent has DraftAgent's shape.
    registered: DraftAgent = graph_agent

    assert agent_by_name("graph") is registered


def test_a_verified_draft_whose_cases_caught_every_mistake_has_no_note() -> None:
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), wrong_solutions()])

    result = graph_agent(request(), FakeTools([PASSED, *ALL_CAUGHT]), llm)

    assert result.draft == first
    assert result.note == ""


def test_a_wrong_solution_that_could_not_be_exposed_is_noted() -> None:
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), wrong_solutions()])
    tools = FakeTools([PASSED, FAILED, FAILED, PASSED, probe("5\n"), probe("5\n")])

    result = graph_agent(request("sr"), tools, llm)

    assert result.draft == first
    assert result.note == NOTES["sr"]["weak_cases"]


def test_a_reference_that_never_passed_returns_the_last_draft_as_unverified() -> None:
    drafts = [numbered_draft(n) for n in range(MAX_ROUNDS + 1)]
    llm = FakeLLM([drafted(draft) for draft in drafts])

    result = graph_agent(request(), FakeTools([FAILED] * (MAX_ROUNDS + 1)), llm)

    assert result.draft == drafts[-1]
    # The job's final check says the reference fails, not the agent (ticket 126).
    assert result.note == ""


def test_the_budget_running_out_in_a_revision_keeps_the_draft_it_had() -> None:
    first = numbered_draft(1)
    # The first draft fails its cases; the revision is refused by the budget.
    llm = FakeLLM([drafted(first), DraftBudgetExceeded("llm calls")])

    result = graph_agent(request(), FakeTools([FAILED]), llm)

    # FakeLLM fails the test on any call after the refusal.
    assert result.draft == first
    # The wrong solutions never ran either (ticket 126).
    assert result.note == f"{NOTES['en']['budget']} {NOTES['en']['unchecked']}"


def test_the_budget_running_out_in_a_probe_keeps_the_verified_draft() -> None:
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), wrong_solutions()])
    # A wrong solution passes every case; running its killing input is refused.
    tools = FakeTools([PASSED, PASSED, DraftBudgetExceeded("tool calls")])

    result = graph_agent(request(), tools, llm)

    assert result.draft == first
    # The wrong solutions' check did not finish (ticket 126).
    assert result.note == f"{NOTES['en']['budget']} {NOTES['en']['unchecked']}"


@pytest.mark.parametrize("ui_language", ["sr", "en"])
def test_an_llm_timeout_keeps_the_best_draft(ui_language: str) -> None:
    first = numbered_draft(1)
    # The call after the reference passed, before any wrong solution ran (124's draft).
    llm = FakeLLM([drafted(first), LLMTimeoutError("slow")])

    result = graph_agent(request(ui_language), FakeTools([PASSED]), llm)

    assert result.draft == first
    texts = NOTES[ui_language]
    assert result.note == f"{texts['llm_failed']} {texts['unchecked']}"


def test_an_unusable_wrong_solutions_answer_says_they_were_not_checked() -> None:
    llm = FakeLLM([drafted(numbered_draft(1)), answer("1. off by one: ...")])

    result = graph_agent(request(), FakeTools([PASSED]), llm)

    assert result.note == f"{NOTES['en']['llm_failed']} {NOTES['en']['unchecked']}"


def test_an_unusable_first_answer_returns_no_draft() -> None:
    llm = FakeLLM([answer("Here is your assignment: ...")])

    result = graph_agent(request(), FakeTools(), llm)

    assert result.draft is None
    assert result.note == NOTES["en"]["nothing"]


@pytest.mark.parametrize(
    "error", [DraftLost(), SandboxError("docker is down")], ids=["lost", "sandbox"]
)
def test_what_is_not_the_agents_to_handle_reaches_the_job(error: BaseException) -> None:
    llm = FakeLLM([drafted(numbered_draft(1))])

    with pytest.raises(type(error)):
        graph_agent(request(), FakeTools([error]), llm)


def test_every_note_exists_in_both_languages() -> None:
    assert NOTES["sr"].keys() == NOTES["en"].keys()


def test_the_outcome_names_the_prompt_version_that_wrote_it() -> None:
    llm = FakeLLM([drafted(numbered_draft(1)), wrong_solutions()])
    tools = FakeTools([PASSED, *ALL_CAUGHT])

    result = graph_agent(request(), tools, llm)

    # Unchanged by ticket 117: the stdin prompts' text did not change.
    assert result.prompt_version == DRAFT_PROMPT_VERSION == "draft-v4"


def test_the_round_limit_comes_from_the_request() -> None:
    llm = FakeLLM([drafted(numbered_draft(1)), drafted(numbered_draft(2))])
    tools = FakeTools([FAILED, FAILED])
    one_round = DraftRequest(
        topic=TOPIC,
        language="python",
        language_label="Python",
        test_kind="stdin",
        ui_language="en",
        max_rounds=1,
        default_time_limit_ms=1000,
        default_memory_limit_mb=64,
    )

    graph_agent(one_round, tools, llm)

    # The first draft and one revision; then it gives up.
    assert len(llm.prompts) == 2


def test_every_run_uses_the_drafts_own_limits_as_the_final_check_does() -> None:
    first = numbered_draft(1)
    llm = FakeLLM([drafted(first), wrong_solutions()])
    tools = FakeTools([PASSED, *ALL_CAUGHT])

    graph_agent(request(), tools, llm)

    limits = (first.time_limit_ms, first.memory_limit_mb)
    assert tools.limits == [limits] * 4


def test_a_killing_input_that_cannot_be_added_leaves_a_survivor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def too_many_cases(*args: object) -> str:
        raise ValueError("cases: at most 100")

    monkeypatch.setattr(agent, "with_hidden_case", too_many_cases)
    llm = FakeLLM([drafted(numbered_draft(1)), wrong_solutions()])
    # The first wrong solution passes every case; its killing input shows it wrong.
    tools = FakeTools([PASSED, PASSED, probe("7\n"), probe("0\n"), FAILED, FAILED])

    final = build_graph(llm, tools).invoke(initial_state())

    assert [wrong.mistake for wrong in final["survivors"]] == [
        THREE_WRONG.wrong_solutions[0].mistake
    ]
    assert final["best_draft"] is not None


def test_an_output_too_long_for_a_case_is_named_so_and_not_given_to_copy() -> None:
    too_long = "x" * (OUTPUT_MAX_LENGTH + 1)
    hidden = case_run("big", "failed", hidden=True, expected="", actual=too_long)
    llm = FakeLLM(
        [drafted(numbered_draft(1)), drafted(numbered_draft(2)), wrong_solutions()]
    )
    tools = FakeTools([report(hidden), PASSED, *ALL_CAUGHT])

    build_graph(llm, tools).invoke(initial_state())

    assert "too long for a test case: make this case's input smaller" in (
        llm.prompts[1].user
    )


def test_a_wrong_solution_that_never_builds_is_not_caught_but_a_survivor() -> None:
    # A C or NASM wrong solution that does not build fails every case without
    # testing any of them (code review of ticket 114).
    unbuilt = report(
        case_run("small", "compile_error", stderr="solution.c:3: error"),
        case_run("one digit", "compile_error", stderr="solution.c:3: error"),
    )
    llm = FakeLLM([drafted(numbered_draft(1)), wrong_solutions()])
    tools = FakeTools([PASSED, unbuilt, FAILED, FAILED])

    final = build_graph(llm, tools).invoke(initial_state())

    assert [wrong.mistake for wrong in final["survivors"]] == [
        THREE_WRONG.wrong_solutions[0].mistake
    ]
    assert final["best_draft"] is not None


def test_a_reference_that_does_not_build_gets_its_build_messages_once() -> None:
    unbuilt = report(
        case_run("small", "compile_error", stderr="solution.c:3: error: expected ;"),
        case_run(
            "one digit", "compile_error", stderr="solution.c:3: error: expected ;"
        ),
    )
    llm = FakeLLM(
        [drafted(numbered_draft(1)), drafted(numbered_draft(2)), wrong_solutions()]
    )
    tools = FakeTools([unbuilt, PASSED, *ALL_CAUGHT])

    build_graph(llm, tools).invoke(initial_state())

    revise_user = llm.prompts[1].user
    assert "reference_solution does not build:\nsolution.c:3: error: expected ;" in (
        revise_user
    )
    assert revise_user.count("expected ;") == 1
