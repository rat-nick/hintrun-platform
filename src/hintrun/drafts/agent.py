"""The draft agent (FR-90, D67, ticket 100): a LangGraph graph that drafts an assignment,
runs its reference solution in the sandbox and revises it until it passes, then checks
its cases with deliberately wrong solutions.

The model writes the expected output only of the visible cases, which keeps an
independent check of the reference where a model can work an answer out by hand; a
hidden case's expected output is what the reference prints (models get longer inputs
wrong and do not fix them: his step 6 runs). A wrong solution that passes every case is
run with the reference on its killing input: a different output becomes a new hidden
case, the same output means the "mistake" changes nothing.

A web draft (Flask, ticket 117) takes the same path through the same nodes, chosen by
the request's `test_kind`: a hidden case's checked steps and db_check are filled from
what the reference app answered (`agent_web`), and a wrong app's killing case is a
list of requests and a query instead of an input."""

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import ValidationError

from hintrun.drafts.agent_cases import (
    FINISHED,
    PROBE_NAME,
    probe_file,
    same_output,
    usable_output,
    with_hidden_case,
    with_outputs,
)
from hintrun.drafts.agent_web import (
    FileTooLargeError,
    UnstorableTextError,
    fill_problem,
    left_to_fix,
    web_probe_file,
    with_hidden_web_case,
    with_web_answers,
)
from hintrun.drafts.contract import (
    CaseRun,
    Draft,
    DraftBudgetExceeded,
    DraftOutcome,
    DraftRequest,
    DraftTools,
    RunReport,
    WebAnswer,
)
from hintrun.drafts.prompts import (
    WrongSolution,
    WrongSolutions,
    draft_prompt,
    prompt_version,
    revise_prompt,
    wrong_solutions_prompt,
)
from hintrun.drafts.web_prompts import WrongApp, WrongApps
from hintrun.llm import LLMError, LLMProvider


class State(TypedDict):
    request: DraftRequest
    draft: Draft | None
    # Why the reference failed its cases, for revise; None before the first run and
    # once it passed them. After a revise it is still the run of the draft before.
    feedback: RunReport | None
    rounds_remaining: int
    # The last draft whose reference passed all its own cases.
    best_draft: Draft | None
    # Wrong solutions that passed every case and that their own killing input did not
    # show wrong (same output, or an input that could not be judged): the teacher is
    # told.
    survivors: list[WrongSolution | WrongApp]


def run_with_limits(
    tools: DraftTools, draft: Draft, solution: str, cases_yaml: str
) -> RunReport:
    """A run with the draft's own limits, the ones the job's final check uses: a draft
    verified here at the sandbox's limits could fail there (code review, 2026-12-13)."""
    return tools.run_cases(
        solution, cases_yaml, draft.time_limit_ms, draft.memory_limit_mb
    )


def ran_anywhere(report: RunReport) -> bool:
    """Whether a program built and ran to the end on at least one case. One that never
    did (a build error, a crash or a timeout on every case) tests none of them."""
    return any(case.outcome in FINISHED for case in report.cases)


def fillable(case: CaseRun) -> bool:
    """Whether a web case's answers can become its expectations: the app answered to
    the end of the case, and every answer fits a test file."""
    return (
        case.outcome in FINISHED
        and case.web is not None
        and fill_problem(case.web) is None
    )


def fill_failed_text(error: ValueError) -> str:
    """Why a web file whose every case passed could not take the reference's
    answers, for the revise prompt: each answer fit on its own (`fill_problem`)."""
    passed = "every case passed, but with the hidden cases filled in from "
    if isinstance(error, FileTooLargeError):
        # All of them together do not fit.
        return (
            f"{passed}reference_solution's answers {error}. Make the hidden cases' "
            "answers smaller."
        )
    if isinstance(error, UnstorableTextError):
        return (
            f"{passed}reference_solution's answers, {error.where} has an answer with "
            "characters YAML cannot keep (such as U+0085), so it cannot be stored as "
            "its expectation. Change that case's requests, or what the app answers."
        )
    return f"{passed}reference_solution's answers the test file is not valid: {error}"


def build_graph(
    llm: LLMProvider, tools: DraftTools
) -> CompiledStateGraph[State, None, State, State]:
    def draft(state: State) -> dict[str, Any]:
        prompt = draft_prompt(state["request"])
        result = llm.generate(prompt)

        return {"draft": Draft.model_validate_json(result.text)}

    def verify_solution(state: State) -> dict[str, Any]:
        draft = state["draft"]
        if draft is None:
            raise ValueError("verify_solution runs only after a draft exists")
        report = run_with_limits(
            tools, draft, draft.reference_solution, draft.cases_yaml
        )
        if report.problems:
            return {"feedback": report}
        if state["request"].test_kind == "http":
            return web_answers_filled(draft, report)

        # A hidden case's expected output is the reference's (module docstring).
        outputs = {
            case.name: case.actual
            for case in report.cases
            if case.hidden
            and case.outcome == "failed"
            and usable_output(case.outcome, case.actual)
        }
        remaining = [case for case in report.cases if case.name not in outputs]
        if report.cases and all(case.outcome == "passed" for case in remaining):
            if outputs:
                cases_yaml = with_outputs(draft.cases_yaml, outputs)
                draft = draft.model_copy(update={"cases_yaml": cases_yaml})
            return {"draft": draft, "best_draft": draft, "feedback": None}

        return {"feedback": RunReport(cases=remaining, all_passed=False, problems=[])}

    def web_answers_filled(draft: Draft, report: RunReport) -> dict[str, Any]:
        """verify_solution for a web draft: every hidden case the reference answered
        in full gets its answers as expectations (module docstring), whether its
        placeholders happened to pass or not; any other failing case, or a hidden one
        whose answers a test file cannot hold (even one that passed its placeholders,
        which check next to nothing), goes to revise."""
        answers: dict[str, WebAnswer] = {}
        for case in report.cases:
            if case.hidden and case.web is not None and fillable(case):
                answers[case.name] = case.web
        remaining = [case for case in report.cases if case.name not in answers]
        if not report.cases or any(left_to_fix(case) for case in remaining):
            return {
                "feedback": RunReport(cases=remaining, all_passed=False, problems=[])
            }
        if answers:
            try:
                cases_yaml = with_web_answers(draft.cases_yaml, answers)
            except ValueError as error:
                problem = fill_failed_text(error)
                return {
                    "feedback": RunReport(
                        cases=[], all_passed=False, problems=[problem]
                    )
                }
            draft = draft.model_copy(update={"cases_yaml": cases_yaml})
        return {"draft": draft, "best_draft": draft, "feedback": None}

    def killing_output(draft: Draft, wrong: WrongSolution) -> str | None:
        """The reference's output on the wrong solution's killing input, when the
        wrong solution prints something else there (or crashes); else None."""
        try:
            probe = probe_file(wrong.killing_input)
        except ValueError:
            return None  # not a valid input (too long, for one)
        reference = run_with_limits(tools, draft, draft.reference_solution, probe)
        if not reference.cases:
            return None
        expected = reference.cases[0]
        if not usable_output(expected.outcome, expected.actual):
            return None  # the reference cannot run it: not an input the task allows
        candidate = run_with_limits(tools, draft, wrong.code, probe)
        if not candidate.cases:
            return None
        got = candidate.cases[0]
        if got.outcome in FINISHED and same_output(got.actual, expected.actual):
            return None
        return expected.actual

    def web_killing_case(draft: Draft, wrong: WrongApp) -> str | None:
        """A one-case test file of the wrong app's killing requests, filled from the
        reference's answers, when the wrong app does not pass it (another answer, other
        rows, a crash); else None."""
        try:
            probe = web_probe_file(
                draft.cases_yaml, wrong.killing_steps, wrong.killing_db_check
            )
        except ValueError:
            return None  # not valid steps, or past a limit
        reference = run_with_limits(tools, draft, draft.reference_solution, probe)
        if not reference.cases:
            return None  # the query does not run on the database SQL
        expected = reference.cases[0]
        if expected.web is None or not fillable(expected):
            return None  # the reference cannot answer it: not requests the task allows
        try:
            filled = with_web_answers(probe, {PROBE_NAME: expected.web})
        except ValueError:
            return None
        candidate = run_with_limits(tools, draft, wrong.code, filled)
        if not candidate.cases or candidate.cases[0].outcome == "passed":
            return None
        return filled

    def exposing_case(
        draft: Draft, wrong: WrongSolution | WrongApp, ui_language: str
    ) -> str | None:
        """The test file with one more hidden case that shows a wrong solution which
        passed every case wrong, or None when its killing case does not (or cannot be
        added: one more case would break the test file, past its case limit)."""
        if isinstance(wrong, WrongApp):
            filled = web_killing_case(draft, wrong)
            if filled is None:
                return None
            try:
                return with_hidden_web_case(draft.cases_yaml, filled, ui_language)
            except ValueError:
                return None
        expected = killing_output(draft, wrong)
        if expected is None:
            return None
        try:
            return with_hidden_case(
                draft.cases_yaml, wrong.killing_input, expected, ui_language
            )
        except ValueError:
            return None

    def wrong_programs(
        request: DraftRequest, text: str
    ) -> list[WrongSolution | WrongApp]:
        """The LLM's answer to the wrong-solutions prompt: wrong apps for a web draft."""
        if request.test_kind == "http":
            return list(WrongApps.model_validate_json(text).wrong_apps)
        return list(WrongSolutions.model_validate_json(text).wrong_solutions)

    def verify_cases(state: State) -> dict[str, Any]:
        draft = state["draft"]
        if draft is None:
            raise ValueError("verify_cases runs only after a draft exists")

        prompt = wrong_solutions_prompt(state["request"], draft)
        result = llm.generate(prompt)
        solutions = wrong_programs(state["request"], result.text)

        survivors: list[WrongSolution | WrongApp] = []
        for wrong in solutions:
            # Against the cases added so far too: one new case may catch the next one.
            report = run_with_limits(tools, draft, wrong.code, draft.cases_yaml)
            if not ran_anywhere(report):
                # It did not build, or crashed or timed out on every case: it shows
                # nothing about the cases, so it is not "caught" (code review).
                survivors.append(wrong)
                continue
            if not report.all_passed:
                continue
            cases_yaml = exposing_case(draft, wrong, state["request"].ui_language)
            if cases_yaml is None:
                survivors.append(wrong)
                continue
            draft = draft.model_copy(update={"cases_yaml": cases_yaml})

        # The reference printed every added case's output, so the draft stays verified.
        return {"draft": draft, "best_draft": draft, "survivors": survivors}

    def revise(state: State) -> dict[str, Any]:
        draft = state["draft"]
        feedback = state["feedback"]
        if draft is None:
            raise ValueError("revise runs only after a draft exists")
        if feedback is None:
            raise ValueError("revise runs only after a check found something to fix")

        prompt = revise_prompt(state["request"], draft, feedback)
        result = llm.generate(prompt)

        return {
            "rounds_remaining": state["rounds_remaining"] - 1,
            "draft": Draft.model_validate_json(result.text),
        }

    def after_solution(state: State) -> str:
        if state["feedback"] is None:
            return "verify_cases"

        if state["rounds_remaining"] > 0:
            return "revise"

        return END

    graph = StateGraph(State)

    graph.add_node("draft", draft)
    graph.add_node("verify_solution", verify_solution)
    graph.add_node("revise", revise)
    graph.add_node("verify_cases", verify_cases)

    graph.add_edge(START, "draft")
    graph.add_edge("draft", "verify_solution")
    graph.add_conditional_edges("verify_solution", after_solution)
    graph.add_edge("verify_cases", END)
    graph.add_edge("revise", "verify_solution")

    return graph.compile()


# The note for the teacher, per ui_language: why the agent stopped and what to check.
# One or two sentences (DraftOutcome.note); none when its cases caught every wrong
# solution. Whether the reference passes is not said here: the job adds that from its
# final check (drafts.check_note, ticket 126).
NOTES = {
    "en": {
        "weak_cases": (
            "At least one deliberately wrong solution was not shown wrong: it passed "
            "every case and the input chosen to expose it, or it did not run at all. "
            "Check that the cases catch that mistake."
        ),
        "unchecked": (
            "The check of the test cases with deliberately wrong solutions did not "
            "finish: check that the cases catch typical mistakes."
        ),
        "budget": (
            "The draft used up its budget before it was finished; this is the best "
            "version so far."
        ),
        "llm_failed": (
            "The language model failed or gave an unusable answer; this is the best "
            "version so far."
        ),
        "nothing": (
            "No draft could be made. Try again, or describe the topic in more detail."
        ),
    },
    "sr": {
        "weak_cases": (
            "Bar jedno namerno pogrešno rešenje nije pokazano kao pogrešno: prošlo je "
            "sve primere i ulaz izabran da ga otkrije, ili se uopšte nije pokrenulo. "
            "Proveri da li test primeri hvataju tu grešku."
        ),
        "unchecked": (
            "Provera test primera namerno pogrešnim rešenjima nije završena: proveri "
            "da li test primeri hvataju tipične greške."
        ),
        "budget": (
            "Nacrt je potrošio svoj budžet pre nego što je završen; ovo je najbolja "
            "verzija do tada."
        ),
        "llm_failed": (
            "Jezički model nije odgovorio ili je dao neupotrebljiv odgovor; ovo je "
            "najbolja verzija do tada."
        ),
        "nothing": (
            "Nacrt nije mogao da se napravi. Pokušaj ponovo ili opiši temu detaljnije."
        ),
    },
}


def initial_state(request: DraftRequest) -> State:
    return {
        "request": request,
        "draft": None,
        "feedback": None,
        "rounds_remaining": request.max_rounds,
        "best_draft": None,
        "survivors": [],
    }


def outcome(last: dict[str, Any], stopped: str | None = None) -> DraftOutcome:
    """The outcome from the last state the graph reached. `stopped` names the note for
    a run that ended early ("budget", "llm_failed"), which also says the wrong
    solutions' check did not finish. A run that reached END gets a note
    when a wrong solution could not be shown wrong. Whether the reference passes is
    the job's final check's to say (ticket 126)."""
    texts = NOTES.get(last["request"].ui_language, NOTES["en"])
    version = prompt_version(last["request"])
    best: Draft | None = last["best_draft"]
    draft = best if best is not None else last["draft"]
    if draft is None:
        return DraftOutcome(draft=None, note=texts["nothing"], prompt_version=version)

    sentences = []
    if stopped is not None:
        sentences.append(texts[stopped])
        # verify_cases leads only to END, so a run that stopped never finished the
        # wrong solutions, also when its reference never passed: the job's final
        # check may still verify it (ticket 126).
        sentences.append(texts["unchecked"])
    elif last["survivors"]:
        sentences.append(texts["weak_cases"])
    return DraftOutcome(draft=draft, note=" ".join(sentences), prompt_version=version)


def graph_agent(
    request: DraftRequest, tools: DraftTools, llm: LLMProvider
) -> DraftOutcome:
    """The "graph" agent (DraftAgent): runs the graph and keeps the last state it saw,
    so a run stopped by the budget or the LLM still returns its best draft.

    stream() instead of invoke(): an exception from a node would take invoke()'s state
    with it. Only these three are caught; DraftLost, DraftBudgetSpent, SandboxError and
    database errors pass to the job (contract.py).
    """
    initial = initial_state(request)
    last: dict[str, Any] = dict(initial)
    graph = build_graph(llm, tools)
    try:
        for state in graph.stream(initial, stream_mode="values"):
            last = state

    # Before LLMError, its parent class: running out is not a failure of the LLM.
    except DraftBudgetExceeded:
        return outcome(last, "budget")

    except LLMError:
        return outcome(last, "llm_failed")

    except ValidationError:
        return outcome(last, "llm_failed")

    return outcome(last)
