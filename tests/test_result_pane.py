"""Ticket 148: the result side of S-6: the score with its segments, the first line that
differs, the hidden summary and the solved panel with the next assignment (FR-110)."""

import datetime

import psycopg
from conftest import REPO_CONFIG
from flask.testing import FlaskClient
from test_result_test_detail import _page, _results_region
from test_student_pages import (
    _seed_assignment,
    _seed_result,
    _seed_submission,
    enrolled,  # noqa: F401  (fixture)
)

from hintrun.config import load_settings, school_today
from hintrun.judging import first_difference, outputs_match

SIX_TESTS = (
    "cases:\n"
    + "".join(
        f'  - name: t{i}\n    input: "{i}"\n    expected_output: "{i}"\n'
        for i in range(1, 5)
    )
    + '  - name: h1\n    hidden: true\n    input: "5"\n    expected_output: "5"\n'
    + '  - name: h2\n    hidden: true\n    input: "6"\n    expected_output: "6"\n'
)

SIX_RESULTS = [
    ("t1", "failed", False, "9"),
    ("t2", "passed", False, "2"),
    ("t3", "error", False, ""),
    ("t4", "passed", False, "4"),
    ("h1", "failed", True, "x"),
    ("h2", "passed", True, "6"),
]


def test_first_difference_uses_the_same_normalisation_as_the_judge() -> None:
    assert first_difference("1\n2  \r\n", "1\n2") is None
    assert first_difference("1\n3", "1\n2") == 2
    assert first_difference("6", "5") == 1
    # An output that stops early differs at the line after its last one.
    assert first_difference("1", "1\n2") == 2
    assert first_difference("1\n2\n3", "1\n2") == 3
    for actual, expected in (("a\n\n", "a"), ("a b", "a  b"), (" a", "a"), ("", "")):
        assert (first_difference(actual, expected) is None) == outputs_match(
            actual, expected
        )


def test_segments_are_one_per_test_hidden_ones_last(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    body = _page(enrolled, db, valid_class_code, student_id, SIX_TESTS, SIX_RESULTS)

    region = _results_region(body)
    marks = [
        part.split('"')[0] for part in region.split("hr-segs__seg hr-segs__seg--")[1:]
    ]
    # Visible tests in order, then the hidden ones passed first: never which one failed.
    assert marks == ["fail", "pass", "halt", "pass", "pass", "fail"]
    assert "od 6 testova prošlo" in region
    assert "Provereno" in region and "pre " in region


def test_the_first_failing_test_is_open_and_says_where_it_differs(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    body = _page(enrolled, db, valid_class_code, student_id, SIX_TESTS, SIX_RESULTS)

    region = _results_region(body)
    assert region.count('<details class="hr-testcase" open>') == 1
    assert region.index("Prvi red se razlikuje.") < region.index("Skriveni testovi")
    # The crashed test has no "differs" line: there is no output to compare.
    assert region.count("se razlikuje.") == 1
    assert "1 od 2 prošao" in region


def test_a_later_line_is_named_by_its_number(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    tests = 'cases:\n  - name: a\n    input: ""\n    expected_output: "1\\n2\\n3"\n'
    results = [("a", "failed", False, "1\n2\n4")]

    body = _page(enrolled, db, valid_class_code, student_id, tests, results)

    assert "Red 3 se razlikuje." in body


def _add_assignment(
    db: psycopg.Connection,
    class_code: str,
    title: str,
    lesson_date: datetime.date | None,
) -> int:
    row = db.execute(
        """
        INSERT INTO assignments (class_id, title, description, test_file,
            reference_solution, time_limit_ms, memory_limit_mb, open, lesson_date)
        SELECT id, %s, 'opis', 'cases: []', 'x', 1000, 64, TRUE, %s
        FROM classes WHERE class_code = %s RETURNING id
        """,
        (title, lesson_date, class_code),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def _solved_page(
    client: FlaskClient, db: psycopg.Connection, class_code: str, student_id: int
) -> str:
    assignment_id = _seed_assignment(db, class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "t", "passed", output="1")
    return client.get(f"/results/{submission_id}").get_data(as_text=True)


def test_solved_links_to_the_danas_assignment_first(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    today = school_today(load_settings(REPO_CONFIG))
    older = _add_assignment(
        db, valid_class_code, "STARIJI_ZADATAK", today - datetime.timedelta(days=3)
    )
    danas = _add_assignment(db, valid_class_code, "DANASNJI_ZADATAK", today)

    body = _solved_page(enrolled, db, valid_class_code, student_id)

    assert "Zadatak je rešen" in body
    assert f'href="/assignment/{danas}"' in body
    assert "Sledeći zadatak: DANASNJI_ZADATAK" in body
    assert f'href="/assignment/{older}"' not in _results_region(body)


def test_solved_without_another_open_task_goes_back_to_the_predmet(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    body = _solved_page(enrolled, db, valid_class_code, student_id)

    region = _results_region(body)
    assert "Zadatak je rešen" in region
    assert "Sledeći zadatak" not in region
    assert "Nazad na predmet" in region


def test_the_head_and_tab_name_the_attempt(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    body = _page(enrolled, db, valid_class_code, student_id, SIX_TESTS, SIX_RESULTS)

    assert "Rezultat · pokušaj 1" in body
    assert "Otvoren" in body
    assert "Svi pokušaji (1)" in body
