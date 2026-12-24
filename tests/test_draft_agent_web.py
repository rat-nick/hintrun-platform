"""The draft agent's web path (FR-90, FR-74, ticket 117), with a scripted LLM and fake
tools: hidden cases filled from the reference app's answers, wrong apps and their
killing cases. No database, no sandbox, no provider."""

import json
from typing import Any

import pytest
from test_draft_agent import FakeTools, answer, drafted

from hintrun.drafts.agent import NOTES, graph_agent
from hintrun.drafts.agent_web import (
    UnstorableTextError,
    fill_problem,
    web_probe_file,
    with_hidden_web_case,
    with_web_answers,
)
from hintrun.drafts.contract import (
    CaseRun,
    Draft,
    DraftRequest,
    RunReport,
    StepAnswer,
    WebAnswer,
)
from hintrun.drafts.prompts import WEB_COPY, WEB_DRAFT_PROMPT_VERSION
from hintrun.drafts.web_prompts import (
    EXAMPLE_WEB_TEST_FILE,
    FLASK_EXAMPLE,
    WrongApp,
    WrongApps,
)
from hintrun.fake_llm import FakeLLM
from hintrun.judging import case_verdict
from hintrun.llm import LLMResult
from hintrun.testcases import (
    EXPECTED_BODY_MAX_LENGTH,
    MAX_CASES_PER_TEST_FILE,
    MAX_EXPECTED_ROWS,
    HttpCase,
    HttpTestFile,
    check_database_sql,
    parse_test_file,
)

TOPIC = "a REST API: a list of books, read one, add one"
TITLE_ERROR = {"error": "title and year are required"}
ULYSSES = {"id": 3, "title": "Ulysses", "year": 1922}


def request(ui_language: str = "en") -> DraftRequest:
    return DraftRequest(
        topic=TOPIC,
        language="flask",
        language_label="Flask",
        test_kind="http",
        ui_language=ui_language,
        max_rounds=3,
        default_time_limit_ms=2000,
        default_memory_limit_mb=64,
    )


def web_draft(cases_yaml: str = EXAMPLE_WEB_TEST_FILE) -> Draft:
    """The prompt's own example, as a model would answer it: hidden cases with
    placeholders."""
    return Draft(
        title="Books",
        description_md="GET /books, GET /books/<id>, POST /books.",
        cases_yaml=cases_yaml,
        reference_solution=FLASK_EXAMPLE,
        time_limit_ms=2000,
        memory_limit_mb=64,
    )


def step(
    status: int = 200,
    body: Any = None,
    *,
    is_json: bool = True,
    mark: str | None = "passed",
    body_cut: bool = False,
    headers: dict[str, list[str]] | None = None,
    cut_headers: tuple[str, ...] = (),
) -> StepAnswer:
    return StepAnswer(
        method="GET",
        path="/books",
        status=status,
        body={} if body is None else body,
        body_is_json=is_json,
        body_cut=body_cut,
        headers=headers or {},
        cut_headers=cut_headers,
        mark=mark,
        differs=("status",) if mark == "failed" else (),
    )


def web(
    *steps: StepAnswer,
    rows: list[list[Any]] | None = None,
    db_error: str | None = None,
    rows_cut: bool = False,
    truncated: bool = False,
) -> WebAnswer:
    return WebAnswer(
        steps=list(steps),
        db_rows=rows,
        db_rows_cut=rows_cut,
        db_error=db_error,
        db_mark=None if rows is None and db_error is None else "passed",
        truncated=truncated,
    )


def run(
    name: str,
    outcome: str = "passed",
    *,
    hidden: bool = False,
    answer: WebAnswer | None = None,
    stderr: str = "",
) -> CaseRun:
    return CaseRun(
        name=name,
        hidden=hidden,
        outcome=outcome,
        expected="step 1 GET /books: status 200",
        actual="" if answer is None else "step 1 GET /books: status 404",
        stderr=stderr,
        web=answer,
    )


def report(*cases: CaseRun) -> RunReport:
    passed = bool(cases) and all(case.outcome == "passed" for case in cases)
    return RunReport(cases=list(cases), all_passed=passed, problems=[])


# What the example app answers to the example's hidden cases (its placeholders expect
# 200, so the first two "fail").
HIDDEN_ANSWERS = {
    "no such book": web(step(404, {"error": "no such book"}, mark="failed")),
    "a book without a title": web(step(400, TITLE_ERROR, mark="failed"), rows=[[2]]),
    # Step 1 has no expect: it is not filled.
    "add, then read it back": web(step(201, ULYSSES, mark=None), step(200, ULYSSES)),
}


def reference_run(**changes: CaseRun) -> RunReport:
    """The example app on the example file; `changes` replaces cases by name."""
    cases = {
        "all books": run("all books", answer=web(step())),
        "add a book": run("add a book", answer=web(step(201), rows=[[1]])),
        **{
            name: run(
                name,
                "passed" if name == "add, then read it back" else "failed",
                hidden=True,
                answer=answer,
            )
            for name, answer in HIDDEN_ANSWERS.items()
        },
    }
    for name, case in changes.items():
        cases[name.replace("_", " ")] = case
    return report(*cases.values())


VISIBLE_FAILED = report(
    run("all books", "failed", answer=web(step(200, [], mark="failed"))),
    run("add a book"),
)
ALL_PASSED = report(run("all books"), run("add a book"))
TITLE_OF_YEAR_TEXT = [
    {"method": "POST", "path": "/books", "json": {"title": "X", "year": "1990"}}
]
COUNT = "SELECT COUNT(*) FROM books"


def wrong_app(number: int, **changes: Any) -> WrongApp:
    fields: dict[str, Any] = {
        "mistake": f"mistake {number}",
        "code": f"wrong app {number}\n",
        "killing_steps": TITLE_OF_YEAR_TEXT,
        "killing_db_check": COUNT,
    }
    return WrongApp(**(fields | changes))


THREE_WRONG = WrongApps(wrong_apps=[wrong_app(1), wrong_app(2), wrong_app(3)])
CAUGHT = [VISIBLE_FAILED, VISIBLE_FAILED, VISIBLE_FAILED]


def wrong_apps(apps: WrongApps = THREE_WRONG) -> LLMResult:
    return answer(apps.model_dump_json())


def probe(outcome: str = "failed", answer: WebAnswer | None = None) -> RunReport:
    default = web(step(400, TITLE_ERROR, mark="failed"), rows=[[2]])
    return report(
        run("probe", outcome, hidden=True, answer=default if answer is None else answer)
    )


def cases_of(cases_yaml: str) -> dict[str, HttpCase]:
    parsed = parse_test_file(cases_yaml)
    assert isinstance(parsed, HttpTestFile)
    return {case.name: case for case in parsed.cases}


def expects(case: HttpCase) -> list[dict[str, Any] | None]:
    return [
        None
        if s.expect is None
        else s.expect.model_dump(by_alias=True, exclude_unset=True)
        for s in case.steps
    ]


def harness_line(answer: WebAnswer) -> str:
    """The harness's answer line that `answer` was read from (JSON bodies sent as
    JSON), to judge a filled case with the worker's own judge."""
    responses = [
        {
            "status": s.status,
            "headers": (
                {"Content-Type": ["application/json"]} if s.body_is_json else {}
            )
            | s.headers,
            "text": json.dumps(s.body) if s.body_is_json else s.body,
        }
        for s in answer.steps
    ]
    return json.dumps(
        {
            "responses": responses,
            "db_rows": answer.db_rows,
            "db_error": answer.db_error,
            "truncated": answer.truncated,
        }
    )


# --- hidden cases filled from the reference -----------------------------------------


def test_hidden_web_cases_get_the_references_status_body_and_rows() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])

    result = graph_agent(request(), FakeTools([reference_run(), *CAUGHT]), llm)

    assert result.draft is not None and result.note == ""
    cases = cases_of(result.draft.cases_yaml)
    assert expects(cases["no such book"]) == [
        {"status": 404, "json": {"error": "no such book"}}
    ]
    assert expects(cases["a book without a title"]) == [
        {"status": 400, "json": TITLE_ERROR}
    ]
    assert cases["a book without a title"].db_check is not None
    assert cases["a book without a title"].db_check.rows == [[2]]
    # A step without expect stays unchecked; a placeholder that passed is filled too.
    assert expects(cases["add, then read it back"]) == [
        None,
        {"status": 200, "json": ULYSSES},
    ]
    # Visible cases are the model's, never filled.
    example = cases_of(EXAMPLE_WEB_TEST_FILE)
    assert cases["all books"] == example["all books"]
    assert cases["add a book"] == example["add a book"]


def test_a_filled_case_passes_the_reference_by_the_judges_own_comparison() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])

    result = graph_agent(request(), FakeTools([reference_run(), *CAUGHT]), llm)

    assert result.draft is not None
    cases = cases_of(result.draft.cases_yaml)
    for name, sent in HIDDEN_ANSWERS.items():
        assert case_verdict(cases[name], harness_line(sent)).verdict == "right", name


def test_a_text_body_is_filled_as_text_and_a_json_one_as_data() -> None:
    answers = {
        "no such book": web(step(404, "Not here\n", is_json=False, mark="failed")),
        "add, then read it back": web(
            step(201, ULYSSES, mark=None), step(200, [1, 1.0, True, None, "1"])
        ),
    }

    filled = cases_of(with_web_answers(EXAMPLE_WEB_TEST_FILE, answers))

    assert expects(filled["no such book"]) == [{"status": 404, "text": "Not here\n"}]
    assert expects(filled["add, then read it back"])[1] == {
        "status": 200,
        "json": [1, 1.0, True, None, "1"],
    }
    assert (
        case_verdict(
            filled["add, then read it back"],
            harness_line(answers["add, then read it back"]),
        ).verdict
        == "right"
    )


def test_a_visible_web_case_that_fails_goes_to_revise_with_the_web_copy_rule() -> None:
    second = web_draft().model_copy(update={"title": "Books 2"})
    llm = FakeLLM([drafted(web_draft()), drafted(second), wrong_apps()])
    failing = run("all books", "failed", answer=web(step(200, [], mark="failed")))
    tools = FakeTools([reference_run(all_books=failing), reference_run(), *CAUGHT])

    result = graph_agent(request(), tools, llm)

    assert result.draft is not None and result.draft.title == "Books 2"
    revise = llm.prompts[1].user
    assert WEB_COPY in revise
    assert "Case 'all books': an answer or the database differs" in revise
    assert "Expected:\nstep 1 GET /books: status 200" in revise
    assert "What the app answered:\n" in revise
    # Filled hidden cases are not shown: nothing to fix there.
    assert "no such book" not in revise.split("These cases need fixing")[1]


def test_a_hidden_case_the_reference_crashes_on_goes_to_revise() -> None:
    llm = FakeLLM([drafted(web_draft()), drafted(web_draft()), wrong_apps()])
    crashed = run("no such book", "error", hidden=True, stderr="TypeError: boom\n")
    tools = FakeTools([reference_run(no_such_book=crashed), reference_run(), *CAUGHT])

    graph_agent(request(), tools, llm)

    revise = llm.prompts[1].user
    assert "Case 'no such book' (hidden): the app crashed or gave no answer" in revise
    assert "TypeError: boom" in revise


LONG_TEXT = "x" * (EXPECTED_BODY_MAX_LENGTH + 1)
UNFILLABLE = {
    "body cut": (
        web(step(200, "{", is_json=False, mark="failed", body_cut=True)),
        "the body is longer than",
    ),
    "text too long": (
        web(step(200, LONG_TEXT, is_json=False, mark="failed")),
        f"step 1: the body is longer than {EXPECTED_BODY_MAX_LENGTH} characters",
    ),
    "json too long": (
        web(step(200, [LONG_TEXT], mark="failed")),
        "expect.json is longer",
    ),
    "truncated": (web(step(), truncated=True), "filled the output limit"),
    "query failed": (
        web(step(400, TITLE_ERROR, mark="failed"), db_error="no such table: books"),
        "the query failed after the steps: no such table: books",
    ),
    "too many rows": (
        web(step(), rows=[[n] for n in range(MAX_EXPECTED_ROWS + 1)]),
        f"more than {MAX_EXPECTED_ROWS} rows",
    ),
    "rows cut": (web(step(), rows=[[1]], rows_cut=True), "rows"),
}


@pytest.mark.parametrize("kind", sorted(UNFILLABLE))
def test_an_answer_a_test_file_cannot_hold_goes_to_revise_with_its_reason(
    kind: str,
) -> None:
    unfillable, reason = UNFILLABLE[kind]
    case = run("a book without a title", "failed", hidden=True, answer=unfillable)
    llm = FakeLLM([drafted(web_draft()), drafted(web_draft()), wrong_apps()])
    tools = FakeTools(
        [reference_run(a_book_without_a_title=case), reference_run(), *CAUGHT]
    )

    graph_agent(request(), tools, llm)

    assert fill_problem(unfillable) is not None
    revise = llm.prompts[1].user
    assert "Case 'a book without a title' (hidden)" in revise
    assert "cannot be filled in as the case's expectations" in revise
    assert reason in revise


def test_a_web_draft_that_never_passes_is_returned_unverified() -> None:
    llm = FakeLLM([drafted(web_draft())] * 4)
    traceback = "ImportError: no flask_cors\n"
    crashed = report(
        run("all books", "error", stderr=traceback),
        run("no such book", "error", hidden=True, stderr=traceback),
    )

    result = graph_agent(request(), FakeTools([crashed] * 4), llm)

    assert result.draft == web_draft()
    # The job's final check says it fails (ticket 126), not the agent.
    assert result.note == ""
    # One app that does not import: the traceback once, not once per case.
    revise = llm.prompts[1].user
    assert (
        "reference_solution crashed on the cases 'all books', 'no such book', each "
        f"time with:\n{traceback}"
    ) in revise
    assert revise.count("ImportError") == 1


@pytest.mark.parametrize("kind", ["body cut", "truncated", "too many rows"])
def test_a_hidden_case_that_passed_its_placeholder_but_cannot_be_filled_is_revised(
    kind: str,
) -> None:
    # Its placeholder (status 200) passed, but stored as it is, it would check
    # next to nothing (code review).
    unfillable, reason = UNFILLABLE[kind]
    case = run("no such book", hidden=True, answer=unfillable)
    second = web_draft().model_copy(update={"title": "Books 2"})
    llm = FakeLLM([drafted(web_draft()), drafted(second), wrong_apps()])
    tools = FakeTools([reference_run(no_such_book=case), reference_run(), *CAUGHT])

    result = graph_agent(request(), tools, llm)

    assert result.draft is not None and result.draft.title == "Books 2"
    revise = llm.prompts[1].user
    assert "Case 'no such book' (hidden): the app answered" in revise
    assert reason in revise


def test_hidden_answers_too_large_together_go_to_revise_saying_every_case_passed() -> (
    None
):
    # Under EXPECTED_BODY_MAX_LENGTH each, past MAX_TEST_FILE_BYTES together: 95
    # cases of 3 steps with about 1000 characters each.
    body = ["x" * (EXPECTED_BODY_MAX_LENGTH - 10)]
    one_step = "{method: GET, path: /, expect: {status: 200}}"
    names = [f"big {n}" for n in range(MAX_CASES_PER_TEST_FILE - 5)]
    many = EXAMPLE_WEB_TEST_FILE + "".join(
        f"  - name: {name}\n    hidden: true\n"
        f"    steps: [{one_step}, {one_step}, {one_step}]\n"
        for name in names
    )
    big = web(step(200, body), step(200, body), step(200, body))
    runs = [
        *reference_run().cases,
        *(run(name, hidden=True, answer=big) for name in names),
    ]
    llm = FakeLLM([drafted(web_draft(many)), answer("not a draft")])

    graph_agent(request(), FakeTools([report(*runs)]), llm)

    revise = llm.prompts[1].user
    assert "The draft cannot be used, because:\n- every case passed, but" in revise
    assert "Nothing ran" not in revise
    assert "the test file would be larger than" in revise
    assert "characters YAML cannot keep" not in revise


def test_an_answer_yaml_cannot_keep_goes_to_revise_naming_its_case() -> None:
    # PyYAML writes a NEL (U+0085) in a quoted string as a line break, so the
    # body would read back as another text (code review).
    nel = web(step(404, "no\x85such book", is_json=False, mark="failed"))
    case = run("no such book", "failed", hidden=True, answer=nel)
    second = web_draft().model_copy(update={"title": "Books 2"})
    llm = FakeLLM([drafted(web_draft()), drafted(second), wrong_apps()])
    tools = FakeTools([reference_run(no_such_book=case), reference_run(), *CAUGHT])

    result = graph_agent(request(), tools, llm)

    assert result.draft is not None and result.draft.title == "Books 2"
    revise = llm.prompts[1].user
    assert (
        "case 'no such book' has an answer with characters YAML cannot keep" in revise
    )
    assert "would be larger than" not in revise
    with pytest.raises(UnstorableTextError) as raised:
        with_web_answers(EXAMPLE_WEB_TEST_FILE, {"no such book": nel})
    assert raised.value.where == "case 'no such book'"


MISSING_BOOK_EXPECT = "        path: /books/99\n        expect: {status: 200}\n"
WITH_HEADER = (
    "        path: /books/99\n        expect: {status: 200, headers: {X-Id: '0'}}\n"
)


def test_a_hidden_steps_headers_are_kept_and_filled_from_the_reference() -> None:
    with_header = EXAMPLE_WEB_TEST_FILE.replace(MISSING_BOOK_EXPECT, WITH_HEADER)
    sent = web(
        step(
            404,
            {"error": "no such book"},
            mark="failed",
            headers={"X-Id": ["99", "100"]},
        )
    )

    filled = cases_of(with_web_answers(with_header, {"no such book": sent}))

    assert expects(filled["no such book"]) == [
        {"status": 404, "json": {"error": "no such book"}, "headers": {"X-Id": "99"}}
    ]
    assert case_verdict(filled["no such book"], harness_line(sent)).verdict == "right"


@pytest.mark.parametrize(
    ("headers", "cut", "reason"),
    [
        ({"X-Id": []}, (), "step 1: the app sent no X-Id header"),
        ({"X-Id": ["x"]}, ("X-Id",), "step 1: the X-Id header is too long"),
    ],
)
def test_a_named_header_the_reference_does_not_send_whole_goes_to_revise(
    headers: dict[str, list[str]], cut: tuple[str, ...], reason: str
) -> None:
    missing = web(step(404, mark="failed", headers=headers, cut_headers=cut))
    case = run("no such book", "failed", hidden=True, answer=missing)
    llm = FakeLLM([drafted(web_draft()), drafted(web_draft()), wrong_apps()])
    tools = FakeTools([reference_run(no_such_book=case), reference_run(), *CAUGHT])

    graph_agent(request(), tools, llm)

    assert reason in llm.prompts[1].user


def test_a_web_outcome_records_the_web_prompt_version() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])

    result = graph_agent(request(), FakeTools([reference_run(), *CAUGHT]), llm)

    assert result.prompt_version == WEB_DRAFT_PROMPT_VERSION == "draft-web-v1"
    assert graph_agent(
        request(), FakeTools(), FakeLLM([answer("no")])
    ).prompt_version == ("draft-web-v1")


# --- wrong apps -----------------------------------------------------------------------


def test_wrong_apps_the_cases_catch_leave_the_draft_as_filled() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])
    tools = FakeTools([reference_run(), *CAUGHT])

    result = graph_agent(request(), tools, llm)

    assert result.draft is not None
    assert len(cases_of(result.draft.cases_yaml)) == 5
    assert tools.solutions[1:] == [app.code for app in THREE_WRONG.wrong_apps]


def test_the_wrong_apps_prompt_gets_the_database_but_not_the_cases() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])

    graph_agent(request(), FakeTools([reference_run(), *CAUGHT]), llm)

    prompt = llm.prompts[1]
    assert "CREATE TABLE books" in prompt.user
    assert FLASK_EXAMPLE in prompt.user
    for text in ["kind: http", "cases:", "a book without a title", "Ulysses"]:
        assert text not in prompt.user, text
    assert '"wrong_apps"' in prompt.system


def test_a_wrong_app_its_killing_case_exposes_becomes_a_filled_hidden_case() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])
    tools = FakeTools(
        [reference_run(), VISIBLE_FAILED, VISIBLE_FAILED, ALL_PASSED, probe(), probe()]
    )

    result = graph_agent(request("sr"), tools, llm)

    assert result.draft is not None and result.note == ""
    added = cases_of(result.draft.cases_yaml)["dodatni skriveni primer 1"]
    assert added.hidden
    assert [s.json_body for s in added.steps] == [{"title": "X", "year": "1990"}]
    assert expects(added) == [{"status": 400, "json": TITLE_ERROR}]
    assert added.db_check is not None
    assert (added.db_check.query, added.db_check.rows) == (COUNT, [[2]])
    # The reference ran the probe with placeholders, the wrong app the filled case.
    reference_probe, wrong_probe = tools.test_files[4:]
    assert tools.solutions[4:] == [FLASK_EXAMPLE, "wrong app 3\n"]
    assert expects(cases_of(reference_probe)["probe"]) == [{"status": 200}]
    assert cases_of(wrong_probe)["probe"] == added.model_copy(update={"name": "probe"})


def test_a_draft_the_agent_produced_opens_in_the_web_form() -> None:
    # What the form's save checks (FR-74): it parses as a web file, and its database
    # SQL and every db_check query run on SQLite.
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])
    tools = FakeTools(
        [reference_run(), VISIBLE_FAILED, VISIBLE_FAILED, ALL_PASSED, probe(), probe()]
    )

    result = graph_agent(request(), tools, llm)

    assert result.draft is not None
    parsed = parse_test_file(result.draft.cases_yaml)
    assert isinstance(parsed, HttpTestFile) and len(parsed.cases) == 6
    check_database_sql(parsed, timeout_s=5.0)


def test_a_wrong_app_that_crashes_on_its_killing_case_is_exposed() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])
    crashed = report(run("probe", "error", hidden=True, stderr="KeyError: 'year'\n"))
    tools = FakeTools(
        [reference_run(), VISIBLE_FAILED, VISIBLE_FAILED, ALL_PASSED, probe(), crashed]
    )

    result = graph_agent(request(), tools, llm)

    assert result.draft is not None and result.note == ""
    assert "extra hidden case 1" in cases_of(result.draft.cases_yaml)


def test_a_wrong_app_that_answers_its_killing_case_as_the_reference_survives() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])
    tools = FakeTools(
        [
            reference_run(),
            VISIBLE_FAILED,
            VISIBLE_FAILED,
            ALL_PASSED,
            probe(),
            probe("passed"),
        ]
    )

    result = graph_agent(request(), tools, llm)

    assert result.draft is not None
    assert len(cases_of(result.draft.cases_yaml)) == 5
    assert result.note == NOTES["en"]["weak_cases"]


BAD_KILLING_CASES: dict[str, dict[str, Any]] = {
    "no steps": {"killing_steps": []},
    "a number in a form": {
        "killing_steps": [{"method": "POST", "path": "/books", "form": {"year": 1990}}]
    },
    "a relative path": {"killing_steps": [{"method": "GET", "path": "books"}]},
    "an unknown key": {"killing_steps": [{"method": "GET", "path": "/", "body": "x"}]},
}


@pytest.mark.parametrize("kind", sorted(BAD_KILLING_CASES))
def test_killing_steps_that_are_no_valid_case_are_never_run_and_survive(
    kind: str,
) -> None:
    apps = WrongApps(
        wrong_apps=[wrong_app(1), wrong_app(2), wrong_app(3, **BAD_KILLING_CASES[kind])]
    )
    llm = FakeLLM([drafted(web_draft()), wrong_apps(apps)])
    tools = FakeTools([reference_run(), VISIBLE_FAILED, VISIBLE_FAILED, ALL_PASSED])

    result = graph_agent(request(), tools, llm)

    # FakeTools fails the test on a run past its script: no probe ran.
    assert result.note == NOTES["en"]["weak_cases"]


def test_a_killing_query_that_does_not_run_on_the_database_survives() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])
    refused = RunReport(
        cases=[], all_passed=False, problems=["db_check: no such table: authors"]
    )
    tools = FakeTools(
        [reference_run(), VISIBLE_FAILED, VISIBLE_FAILED, ALL_PASSED, refused]
    )

    result = graph_agent(request(), tools, llm)

    assert result.note == NOTES["en"]["weak_cases"]


def test_a_killing_case_the_reference_cannot_answer_survives() -> None:
    llm = FakeLLM([drafted(web_draft()), wrong_apps()])
    crashed = report(run("probe", "error", hidden=True))
    tools = FakeTools(
        [reference_run(), VISIBLE_FAILED, VISIBLE_FAILED, ALL_PASSED, crashed]
    )

    result = graph_agent(request(), tools, llm)

    assert result.note == NOTES["en"]["weak_cases"]


def test_a_wrong_app_without_a_killing_db_check_key_is_still_read() -> None:
    # The prompt says "otherwise null"; a model that leaves the key out costs nothing.
    one = {"mistake": "m", "code": "c", "killing_steps": TITLE_OF_YEAR_TEXT}

    apps = WrongApps.model_validate_json(json.dumps({"wrong_apps": [one] * 3}))

    assert [app.killing_db_check for app in apps.wrong_apps] == [None] * 3


def test_a_stdin_shaped_answer_to_the_wrong_apps_prompt_is_refused() -> None:
    stdin_shaped = answer(
        json.dumps(
            {
                "wrong_solutions": [{"mistake": "m", "code": "c", "killing_input": "1"}]
                * 3
            }
        )
    )
    llm = FakeLLM([drafted(web_draft()), stdin_shaped])

    result = graph_agent(request(), FakeTools([reference_run()]), llm)

    # No wrong app ran (ticket 126).
    assert result.note == f"{NOTES['en']['llm_failed']} {NOTES['en']['unchecked']}"


# --- the edits on their own -----------------------------------------------------------


def test_a_probe_has_the_drafts_database_and_placeholders_on_every_step() -> None:
    steps = [
        {"method": "POST", "path": "/login", "form": {"user": "ana"}},
        {"method": "GET", "path": "/books", "expect": {"status": 500}},
    ]

    probe_file = cases_of(web_probe_file(EXAMPLE_WEB_TEST_FILE, steps, None))

    (only,) = probe_file.values()
    assert expects(only) == [{"status": 200}, {"status": 200}]
    assert only.db_check is None
    parsed = parse_test_file(web_probe_file(EXAMPLE_WEB_TEST_FILE, steps, COUNT))
    assert isinstance(parsed, HttpTestFile)
    assert parsed.database == cases_of_database(EXAMPLE_WEB_TEST_FILE)


def cases_of_database(cases_yaml: str) -> str:
    parsed = parse_test_file(cases_yaml)
    assert isinstance(parsed, HttpTestFile)
    return parsed.database


def test_an_added_case_takes_a_free_name_and_stops_at_the_case_limit() -> None:
    probe_file = web_probe_file(EXAMPLE_WEB_TEST_FILE, TITLE_OF_YEAR_TEXT, None)

    once = with_hidden_web_case(EXAMPLE_WEB_TEST_FILE, probe_file, "en")
    twice = with_hidden_web_case(once, probe_file, "en")

    assert list(cases_of(twice))[-2:] == ["extra hidden case 1", "extra hidden case 2"]
    one_step = "[{method: GET, path: /, expect: {status: 200}}]"
    full = "kind: http\ndatabase: SELECT 1;\ncases:\n" + "".join(
        f"  - name: case {n}\n    steps: {one_step}\n"
        for n in range(MAX_CASES_PER_TEST_FILE)
    )
    assert len(cases_of(full)) == MAX_CASES_PER_TEST_FILE
    with pytest.raises(ValueError):
        with_hidden_web_case(full, probe_file, "en")


def test_an_explicit_null_expect_or_db_check_is_left_unchecked() -> None:
    nulls = EXAMPLE_WEB_TEST_FILE.replace(
        "        json: {title: Ulysses, year: 1922}\n",
        "        json: {title: Ulysses, year: 1922}\n        expect: null\n",
    ).replace(
        "        path: /books/99\n        expect: {status: 200}\n",
        "        path: /books/99\n        expect: {status: 200}\n    db_check: null\n",
    )
    answers = {
        "no such book": HIDDEN_ANSWERS["no such book"],
        "add, then read it back": HIDDEN_ANSWERS["add, then read it back"],
    }

    filled = cases_of(with_web_answers(nulls, answers))

    assert "expect: null" in nulls and "db_check: null" in nulls
    assert expects(filled["add, then read it back"])[0] is None
    assert filled["no such book"].db_check is None


def test_filling_keeps_everything_else_the_file_says() -> None:
    with_header = EXAMPLE_WEB_TEST_FILE.replace(
        "        path: /books\n        expect:\n          status: 200\n",
        "        path: /books\n        headers: {Accept: application/json}\n"
        "        expect:\n          status: 200\n          headers: {X-Count: '2'}\n",
        1,
    )

    filled = with_web_answers(with_header, dict(HIDDEN_ANSWERS))

    before, after = cases_of(with_header), cases_of(filled)
    assert after["all books"] == before["all books"]
    assert cases_of_database(filled) == cases_of_database(with_header)


def test_a_web_draft_prompt_asks_for_all_six_keys_a_stdin_one_does_not_change() -> None:
    # Real runs: after the long web prompt the model answered only title and
    # description_md, reading the last line as the whole task.
    from hintrun.drafts.prompts import draft_prompt

    web_user = draft_prompt(request()).user
    stdin = DraftRequest(
        topic="x",
        language="python",
        ui_language="en",
        language_label="Python",
        test_kind="stdin",
        max_rounds=3,
        default_time_limit_ms=1000,
        default_memory_limit_mb=64,
    )

    assert "all six keys" in web_user and "cases_yaml" in web_user
    assert draft_prompt(stdin).user == (
        "Topic: x\n\nWrite the title and description_md in English."
    )
