"""The attempt history, S-7 (FR-36), and its links from S-4, S-5 and S-6."""

import re

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import seed_assignment
from web_helpers import USERNAME, post_form, seed_student

from hintrun.db_submissions import get_attempts
from hintrun.student_routes import attempts_label, best_result


@pytest.fixture
def enrolled(logged_in_student: FlaskClient, valid_class_code: str) -> FlaskClient:
    post_form(logged_in_student, "/join-class", {"class_code": valid_class_code})
    return logged_in_student


def _class_id(db: psycopg.Connection) -> int:
    row = db.execute("SELECT id FROM classes").fetchone()
    assert row is not None
    return int(row[0])


def _student_id(db: psycopg.Connection, username: str = USERNAME) -> int:
    row = db.execute(
        "SELECT id FROM students WHERE username = %s", (username,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def _submit(
    db: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    minutes_ago: int,
    outcomes: list[str] | None = None,
    status: str = "done",
) -> int:
    """A submission made `minutes_ago` minutes ago with one result row per outcome."""
    row = db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status, created_at) "
        "VALUES (%s, %s, 'print(1)', %s, now() - make_interval(mins => %s)) RETURNING id",
        (assignment_id, student_id, status, minutes_ago),
    ).fetchone()
    assert row is not None
    submission_id = int(row[0])
    for index, outcome in enumerate(outcomes or []):
        db.execute(
            "INSERT INTO test_results (submission_id, test_name, outcome, output, "
            "duration_ms, hidden) VALUES (%s, %s, %s, 'out', 5, %s)",
            (submission_id, f"t{index}", outcome, index == 0),
        )
    db.commit()
    return submission_id


def _hint(db: psycopg.Connection, submission_id: int, *, shown: bool) -> None:
    """A hint that passed the leak check (shown) or was rejected by it (not shown)."""
    db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "attempts, leak_check_passed) VALUES (%s, 'tip', 't1', 'v1', 'm', 1, %s)",
        (submission_id, shown),
    )
    db.commit()


def _page(client: FlaskClient, assignment_id: int) -> str:
    response = client.get(f"/assignment/{assignment_id}/attempts")
    assert response.status_code == 200
    return str(response.data.decode())


def test_attempts_are_newest_first_and_numbered_from_the_first_submission(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))
    student = _student_id(db)
    # Inserted out of order on purpose: numbering follows time, not insert order.
    newest = _submit(db, assignment, student, 1, ["passed", "passed"])
    oldest = _submit(db, assignment, student, 30, ["failed", "passed"])
    middle = _submit(db, assignment, student, 10, ["failed", "failed"])

    rows = get_attempts(db, student, assignment)

    assert [(r.submission_id, r.attempt) for r in rows] == [
        (newest, 3),
        (middle, 2),
        (oldest, 1),
    ]
    page = _page(enrolled, assignment)
    assert page.index(f"/results/{newest}") < page.index(f"/results/{middle}")
    assert page.index(f"/results/{middle}") < page.index(f"/results/{oldest}")
    assert "3 pokušaja" in page
    assert "najbolji rezultat 2 od 2" in page


def test_numbers_match_the_result_page(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))
    student = _student_id(db)
    _submit(db, assignment, student, 20, ["failed"])
    second = _submit(db, assignment, student, 5, ["passed"])

    assert [r.attempt for r in get_attempts(db, student, assignment)] == [2, 1]
    assert "Pokušaj 2" in enrolled.get(f"/results/{second}").data.decode()


def test_a_row_shows_status_and_tests_passed_out_of_all_hidden_included(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))
    student = _student_id(db)
    _submit(db, assignment, student, 3, ["passed", "failed", "passed", "error"])
    _submit(db, assignment, student, 2, status="queued")
    _submit(db, assignment, student, 1, status="failed")

    page = _page(enrolled, assignment)

    assert "2 od 4" in page
    assert "Provereno" in page
    assert "Na čekanju" in page
    assert "Greška pri proveri" in page


def test_only_the_own_submissions_are_listed(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))
    mine = _submit(db, assignment, _student_id(db), 10, ["passed"])
    other_student = seed_student(db, username="2024-1a-77")
    theirs = _submit(db, assignment, other_student, 5, ["failed"])
    other_first = _submit(db, assignment, other_student, 20, ["failed"])

    page = _page(enrolled, assignment)

    assert f"/results/{mine}" in page
    assert f"/results/{theirs}" not in page
    assert f"/results/{other_first}" not in page
    assert "1 pokušaj" in page
    # The other student's submissions do not shift my numbers.
    assert [r.attempt for r in get_attempts(db, _student_id(db), assignment)] == [1]


def test_a_hint_that_passed_the_leak_check_counts_as_shown_a_rejected_one_does_not(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))
    student = _student_id(db)
    shown = _submit(db, assignment, student, 30, ["failed"])
    rejected = _submit(db, assignment, student, 20, ["failed"])
    none = _submit(db, assignment, student, 10, ["failed"])
    _hint(db, shown, shown=True)
    _hint(db, rejected, shown=False)

    by_id = {
        r.submission_id: r.hint_shown for r in get_attempts(db, student, assignment)
    }

    assert by_id == {shown: True, rejected: False, none: False}
    page = _page(enrolled, assignment)
    assert page.count("Prikazan") == 1
    assert page.count("Nema saveta") == 2


def test_a_failed_hint_does_not_count_and_the_page_never_says_why(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))
    student = _student_id(db)
    submission = _submit(db, assignment, student, 5, ["failed"])
    db.execute(
        "INSERT INTO hints (submission_id, prompt_version, model, attempts, error_reason) "
        "VALUES (%s, 'v1', 'm', 1, 'invalid_output')",
        (submission,),
    )
    db.commit()

    page = _page(enrolled, assignment).lower()

    assert not get_attempts(db, student, assignment)[0].hint_shown
    for word in ("odbijen", "rejected", "leak", "invalid_output"):
        assert word not in page


def test_no_attempts_shows_the_empty_state(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))

    page = _page(enrolled, assignment)

    assert "Još nema pokušaja" in page
    assert "<table" not in page


def test_a_student_outside_the_class_gets_404(
    logged_in_student: FlaskClient, db: psycopg.Connection, valid_class_code: str
) -> None:
    assignment = seed_assignment(db, _class_id(db))

    assert (
        logged_in_student.get(f"/assignment/{assignment}/attempts").status_code == 404
    )
    assert logged_in_student.get("/assignment/999999/attempts").status_code == 404


def test_anonymous_visitor_is_sent_to_login(
    anon_client: FlaskClient, db: psycopg.Connection, valid_class_code: str
) -> None:
    assignment = seed_assignment(db, _class_id(db))

    response = anon_client.get(f"/assignment/{assignment}/attempts")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_history_is_one_query_however_many_attempts(
    db_url: str, enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))
    student = _student_id(db)
    for minutes in range(12, 0, -1):
        _hint(
            db,
            _submit(db, assignment, student, minutes, ["failed", "passed"]),
            shown=True,
        )
    statements: list[str] = []

    class Counting(psycopg.Cursor):  # type: ignore[type-arg,unused-ignore]
        def execute(self, query, params=None, **kwargs):  # type: ignore[no-untyped-def]
            statements.append(str(query))
            return super().execute(query, params, **kwargs)

    with psycopg.connect(db_url, cursor_factory=Counting) as counting:
        rows = get_attempts(counting, student, assignment)

    assert len(rows) == 12
    assert len(statements) == 1


def test_assignment_page_shows_the_latest_attempt_and_links_to_all(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))
    student = _student_id(db)
    ids = [_submit(db, assignment, student, 40 - n, ["failed"]) for n in range(7)]

    page = enrolled.get(f"/assignment/{assignment}").data.decode()

    assert f"/assignment/{assignment}/attempts" in page
    assert "Svi pokušaji (7)" in page
    # FR-91: the results region holds the latest attempt, the table is on its own page.
    assert "Poslednji pokušaj: 7" in page
    assert f"/results/{ids[6]}" in page
    assert f"/results/{ids[5]}" not in page


def test_assignment_page_without_attempts_shows_the_empty_state_and_no_link(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))

    page = enrolled.get(f"/assignment/{assignment}").data.decode()

    assert "Još nema pokušaja" in page
    assert "Svi pokušaji" not in page


def test_the_result_page_links_to_the_history(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    # The predmet page (FR-108) links each row to the assignment only; the history is
    # one click further.
    assignment = seed_assignment(db, _class_id(db))
    submission = _submit(db, assignment, _student_id(db), 5, ["failed", "passed"])

    result_page = enrolled.get(f"/results/{submission}").data.decode()

    assert f"/assignment/{assignment}/attempts" in result_page


def test_plural_and_best_result_helpers(db: psycopg.Connection) -> None:
    assert [attempts_label(n) for n in (1, 2, 4, 5, 11, 21, 22)] == [
        "1 pokušaj",
        "2 pokušaja",
        "4 pokušaja",
        "5 pokušaja",
        "11 pokušaja",
        "21 pokušaj",
        "22 pokušaja",
    ]
    assert best_result([]) is None


def test_the_table_rows_carry_the_attempt_numbers_in_order(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    assignment = seed_assignment(db, _class_id(db))
    student = _student_id(db)
    for minutes in (30, 20, 10):
        _submit(db, assignment, student, minutes, ["passed"])

    page = _page(enrolled, assignment)

    numbers = re.findall(r'<th scope="row" data-label="Pokušaj">(\d+)</th>', page)
    assert numbers == ["3", "2", "1"]
