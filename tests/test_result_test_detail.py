"""FR-57: the student's result page lets them inspect each visible test.

The risk is a hidden case leaking, so most tests here are about what must not appear.
"""

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask.testing import FlaskClient
from test_student_pages import (
    _seed_assignment,
    _seed_result,
    _seed_submission,
    enrolled,  # noqa: F401  (fixture)
)

from hintrun.config import load_settings
from hintrun.db_queue import finish_job
from hintrun.results import JudgeResult

HIDDEN_INPUT = "HIDDEN_INPUT_77"
HIDDEN_EXPECTED = "HIDDEN_EXPECTED_88"
HIDDEN_PRINTED = "HIDDEN_PRINTED_99"

TEST_FILE = f"""\
cases:
  - name: prvi
    input: |
      VISIBLE_INPUT_1
    expected_output: |
      VISIBLE_EXPECTED_1
  - name: drugi
    input: ""
    expected_output: ""
  - name: HIDDEN_NAME_55
    hidden: true
    input: |
      {HIDDEN_INPUT}
    expected_output: |
      {HIDDEN_EXPECTED}
"""

RESULTS = [
    ("prvi", "failed", False, "VISIBLE_PRINTED_1"),
    ("drugi", "passed", False, ""),
    ("HIDDEN_NAME_55", "failed", True, HIDDEN_PRINTED),
]


def _page(
    client: FlaskClient,
    db: psycopg.Connection,
    class_code: str,
    student_id: int,
    test_file: str = TEST_FILE,
    results: list[tuple[str, str, bool, str]] = RESULTS,
    hint: tuple[str | None] | None = None,
) -> str:
    assignment_id = _seed_assignment(db, class_code)
    db.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s",
        (test_file, assignment_id),
    )
    submission_id = _seed_submission(db, assignment_id, student_id)
    for name, outcome, hidden, output in results:
        _seed_result(db, submission_id, name, outcome, hidden=hidden, output=output)
    if hint is not None:
        db.execute(
            "INSERT INTO hints (submission_id, text, target_test, prompt_version, "
            "model, leak_check_passed, attempts) VALUES (%s, 'Pogledaj ispis.', %s, 'v4', 'm', TRUE, 1)",
            (submission_id, hint[0]),
        )
        db.commit()
    return str(client.get(f"/results/{submission_id}").data.decode())


def test_visible_cases_show_input_expected_and_printed_output_failing_open(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    body = _page(enrolled, db, valid_class_code, student_id)

    for text in ("VISIBLE_INPUT_1", "VISIBLE_EXPECTED_1", "VISIBLE_PRINTED_1"):
        assert text in body
    assert "Test nema ulaz." in body
    assert "Program nije ništa ispisao." in body
    # The failing case starts open, the passing one closed.
    assert body.count('<details class="hr-testcase" open>') == 1
    assert body.count('<details class="hr-testcase">') == 1


def test_a_hidden_case_adds_nothing_to_the_page(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    body = _page(enrolled, db, valid_class_code, student_id)

    for text in (
        HIDDEN_INPUT,
        HIDDEN_EXPECTED,
        HIDDEN_PRINTED,
        "HIDDEN_NAME_55",
    ):
        assert text not in body


def test_a_case_hidden_since_the_run_keeps_its_row_but_none_of_its_content(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # "prvi" was visible when it ran and the teacher has hidden it since.
    now_hidden = TEST_FILE.replace("- name: prvi\n", "- name: prvi\n    hidden: true\n")
    body = _page(enrolled, db, valid_class_code, student_id, now_hidden)

    assert "prvi" in body and "Pao" in body
    for text in ("VISIBLE_INPUT_1", "VISIBLE_EXPECTED_1", "VISIBLE_PRINTED_1"):
        assert text not in body


@pytest.mark.parametrize("case_gone", ["renamed", "removed"])
def test_a_case_gone_from_the_tests_shows_only_what_the_program_printed(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    case_gone: str,
) -> None:
    removed = (
        "  - name: prvi\n    input: |\n      VISIBLE_INPUT_1\n"
        "    expected_output: |\n      VISIBLE_EXPECTED_1\n"
    )
    changed = (
        TEST_FILE.replace("name: prvi", "name: novo ime")
        if case_gone == "renamed"
        else TEST_FILE.replace(removed, "")
    )
    assert changed != TEST_FILE
    body = _page(enrolled, db, valid_class_code, student_id, changed)

    assert "VISIBLE_PRINTED_1" in body
    # The task region may show the example; the results must not show the case's input.
    results = _results_region(body)
    assert "VISIBLE_INPUT_1" not in results and "VISIBLE_EXPECTED_1" not in results
    assert "u međuvremenu izmenjen" in body


def test_a_long_printed_output_is_cut_and_says_so(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    limit = load_settings(REPO_CONFIG).submissions.result_output_max_chars
    assignment_id = _seed_assignment(db, valid_class_code)
    db.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s",
        (TEST_FILE, assignment_id),
    )
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "prvi", "failed", output="x" * (limit + 50))

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "x" * limit in body and "x" * (limit + 1) not in body
    assert "Ispis tvog programa je skraćen." in body


def test_a_nul_the_program_printed_shows_as_the_nul_symbol(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    """Ticket 067: stored by the worker's own call, then shown where it was."""
    assignment_id = _seed_assignment(db, valid_class_code)
    db.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s",
        (TEST_FILE, assignment_id),
    )
    submission_id = _seed_submission(db, assignment_id, student_id, "running")
    printed = JudgeResult("prvi", "failed", "VISIBLE_EXPECTED_1\x00\n", 5)
    assert finish_job(
        db, submission_id, 0, [printed], time_limit_ms=1000, memory_limit_mb=64
    )

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "VISIBLE_EXPECTED_1␀\n" in body
    assert "\x00" not in body


def test_a_build_that_failed_does_not_claim_the_program_printed_nothing(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    db.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s",
        (TEST_FILE, assignment_id),
    )
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "prvi", "compile_error", output="")

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "VISIBLE_INPUT_1" in body
    assert "Program nije ništa ispisao." not in body


THREE_TESTS = """\
cases:
  - name: prvi
    input: "1"
    expected_output: "1"
  - name: drugi
    input: "2"
    expected_output: "2"
  - name: treci
    input: "3"
    expected_output: "3"
  - name: HIDDEN_NAME_55
    hidden: true
    input: "4"
    expected_output: "4"
"""
THREE_RESULTS = [
    ("prvi", "failed", False, "x"),
    ("drugi", "failed", False, "y"),
    ("treci", "passed", False, "3"),
    ("HIDDEN_NAME_55", "failed", True, "z"),
]


def _results_region(body: str) -> str:
    """The results region of S-6; the task and the editor come before it (FR-91)."""
    return body.split('class="hr-split__side')[1]


def _open_rows(body: str) -> list[str]:
    """The names of the tests that start open."""
    rows = body.split('<details class="hr-testcase"')[1:]
    return [row.split("hr-tests__num")[1] for row in rows if row.startswith(" open>")]


def test_the_test_the_hint_names_is_the_only_one_open(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    body = _page(
        enrolled,
        db,
        valid_class_code,
        student_id,
        THREE_TESTS,
        THREE_RESULTS,
        ("drugi",),
    )

    opened = _open_rows(body)
    assert len(opened) == 1 and "drugi" in opened[0]
    assert _results_region(body).count("<details") == 3


@pytest.mark.parametrize(
    "hint", [None, ("HIDDEN_NAME_55",)], ids=["no hint", "hint on hidden test"]
)
def test_without_a_visible_target_the_first_failing_test_is_open(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    hint: tuple[str | None] | None,
) -> None:
    body = _page(
        enrolled, db, valid_class_code, student_id, THREE_TESTS, THREE_RESULTS, hint
    )

    opened = _open_rows(body)
    assert len(opened) == 1 and "prvi" in opened[0]


def test_the_results_run_error_hint_tests_actions_and_the_editor_comes_before_them(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    crashing = [("prvi", "error", False, "x"), *THREE_RESULTS[1:]]
    body = _page(
        enrolled, db, valid_class_code, student_id, THREE_TESTS, crashing, ("prvi",)
    )

    order = [
        body.index(marker)
        for marker in (
            'class="hr-split__task"',
            'class="hr-split__code"',
            'id="predaja"',
            'class="hr-split__side',
            'id="greska"',
            'id="savet-s"',
            'id="testovi-h"',
            "Skriveni testovi",
        )
    ]
    assert order == sorted(order)


def test_the_score_leads_the_results_region(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    body = _page(enrolled, db, valid_class_code, student_id, THREE_TESTS, THREE_RESULTS)

    region = _results_region(body)
    assert region.index("hr-scorehead") < region.index('id="testovi-h"')
    assert "od 4 testova prošlo" in region
    assert "Zadatak je rešen" not in body


def test_the_error_message_nests_only_in_the_test_that_crashed(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    """Ticket 170 and 192: test 1 has wrong output (it opens first), test 2 crashed."""
    results = [("prvi", "failed", False, "x"), ("drugi", "error", False, "y")]
    body = _page(enrolled, db, valid_class_code, student_id, THREE_TESTS, results)

    first_area = body[body.index('id="first-area"') : body.index('id="hint-area"')]
    assert 'id="greska"' not in first_area
    tests_area = body[body.index('id="tests-area"') :]
    drugi = tests_area[tests_area.index("drugi") :]
    assert 'id="greska"' in drugi[: drugi.index("</details>")]


TRACE_A = "Traceback (most recent call last):\n  File \"solution.py\", line 3, in <module>\nNameError: name 'aaa' is not defined\n"
TRACE_B = 'Traceback (most recent call last):\n  File "solution.py", line 5, in <module>\nZeroDivisionError: division by zero\n'
HIDDEN_TRACE = "ValueError: invalid literal for int(): 'HIDDEN_INPUT_77'\n"


def _page_with_stderr(
    client: FlaskClient,
    db: psycopg.Connection,
    class_code: str,
    student_id: int,
    results: list[tuple[str, str, bool, str]],
    stderr: dict[str, str],
) -> str:
    assignment_id = _seed_assignment(db, class_code)
    db.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s",
        (THREE_TESTS, assignment_id),
    )
    submission_id = _seed_submission(db, assignment_id, student_id)
    for name, outcome, hidden, output in results:
        _seed_result(db, submission_id, name, outcome, hidden=hidden, output=output)
        db.execute(
            "UPDATE test_results SET stderr_tail = %s WHERE submission_id = %s AND test_name = %s",
            (stderr.get(name, ""), submission_id, name),
        )
    db.commit()
    return str(client.get(f"/results/{submission_id}").data.decode())


def test_each_visible_crash_shows_its_own_message_in_its_own_row(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    results = [("prvi", "error", False, ""), ("drugi", "error", False, "")]
    body = _page_with_stderr(
        enrolled,
        db,
        valid_class_code,
        student_id,
        results,
        {"prvi": TRACE_A, "drugi": TRACE_B},
    )

    assert body.count('class="hr-trace"') == 2
    assert 'id="greska" class="hr-trace" data-error-line="3"' in body
    assert 'id="greska-2" class="hr-trace" data-error-line="5"' in body
    assert body.count('id="greska"') == 1
    assert "NameError" in body and "ZeroDivisionError" in body
    tests_area = body[body.index('id="tests-area"') :]
    drugi = tests_area[tests_area.index("drugi") :]
    assert "ZeroDivisionError" in drugi[: drugi.index("</details>")]
    first_area = body[body.index('id="first-area"') : body.index('id="hint-area"')]
    assert "NameError" in first_area and "ZeroDivisionError" not in first_area


def test_a_hidden_crash_shows_no_message_even_when_every_case_is_hidden(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    results = [("prvi", "passed", False, "1"), ("HIDDEN_NAME_55", "error", True, "")]
    body = _page_with_stderr(
        enrolled,
        db,
        valid_class_code,
        student_id,
        results,
        {"HIDDEN_NAME_55": HIDDEN_TRACE},
    )
    assert "hr-trace" not in body
    assert HIDDEN_INPUT not in body

    all_hidden = TEST_FILE.replace("name: prvi", "name: prvi\n    hidden: true")
    all_hidden = all_hidden.replace("name: drugi", "name: drugi\n    hidden: true")
    assignment_id = _seed_assignment(db, valid_class_code)
    db.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s",
        (all_hidden, assignment_id),
    )
    submission_id = _seed_submission(db, assignment_id, student_id)
    for name in ("prvi", "drugi"):
        _seed_result(db, submission_id, name, "error", hidden=True, output="")
        db.execute(
            "UPDATE test_results SET stderr_tail = %s WHERE submission_id = %s AND test_name = %s",
            (HIDDEN_TRACE, submission_id, name),
        )
    db.commit()
    page = enrolled.get(f"/results/{submission_id}").data.decode()
    assert "hr-trace" not in page
    assert HIDDEN_INPUT not in page
