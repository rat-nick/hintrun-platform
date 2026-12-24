"""The stub agent's fixed web example (FR-90, ticket 118): it must be a test file the
assignment form accepts as it is, so the rollback agent works for Flask drafts too."""

from hintrun.drafts.stub import STUB_WEB_CASES_YAML, stub_web_draft
from hintrun.testcases import HttpTestFile, parse_test_file
from hintrun.web_test_form import build_test_file, fields_from_test_file


def test_the_stub_web_cases_are_a_valid_web_test_file() -> None:
    parsed = parse_test_file(STUB_WEB_CASES_YAML)

    assert isinstance(parsed, HttpTestFile)
    assert [c.hidden for c in parsed.cases] == [False, False, True]


def test_the_stub_web_cases_pass_the_forms_own_checks() -> None:
    fields = fields_from_test_file(STUB_WEB_CASES_YAML)

    built = build_test_file(fields)

    assert built.problems == []
    assert "CREATE TABLE items" in fields.database


def test_the_stub_web_draft_is_in_the_requested_language() -> None:
    assert stub_web_draft("sr").title == "Spisak stavki"
    assert stub_web_draft("en").title == "List of items"


def test_the_stub_answers_a_web_request_with_the_web_example() -> None:
    from hintrun.drafts.contract import DraftRequest, RunReport
    from hintrun.drafts.stub import stub_agent
    from hintrun.fake_llm import FakeLLM
    from hintrun.llm import LLMResult

    class Tools:
        def check_cases(self, cases_yaml: str) -> list[str]:
            return []

        def run_cases(
            self,
            solution: str,
            cases_yaml: str,
            time_limit_ms: int | None = None,
            memory_limit_mb: int | None = None,
        ) -> RunReport:
            return RunReport(cases=[], all_passed=True, problems=[])

    llm = FakeLLM(
        [LLMResult(text="{}", input_tokens=0, output_tokens=0, model="f", latency_ms=0)]
    )
    request = DraftRequest(
        topic="items",
        language="flask",
        ui_language="sr",
        language_label="Flask",
        test_kind="http",
        max_rounds=3,
        default_time_limit_ms=2000,
        default_memory_limit_mb=64,
    )

    outcome = stub_agent(request, Tools(), llm)

    assert outcome.draft is not None
    assert outcome.draft.cases_yaml == STUB_WEB_CASES_YAML
