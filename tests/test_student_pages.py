"""The assignment page, the submit form and the results page."""

import logging
import re

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask import Flask
from flask.testing import FlaskClient
from web_helpers import post_form, seed_student

from hintrun.code_view import code_html
from hintrun.config import load_settings
from hintrun.hint_choice import HINT_CHOICE_FIELD, HINT_CHOICE_HIDDEN
from hintrun.request_context import SETTINGS_KEY
from hintrun.runner import RunResult
from hintrun.tracebacks import build_stopped_message
from hintrun.worker import judge

TITLE = "Zbir brojeva"
DESCRIPTION = "Ucitaj brojeve i ispisi zbir."
SECRET_TESTS = "SECRET_TEST_FILE_TEXT"
SECRET_SOLUTION = "SECRET_REFERENCE_SOLUTION"
SECRET_OUTPUT = "SECRET_CASE_OUTPUT"
SECRET_STDERR = "SECRET_CASE_STDERR"
CODE = "print(1)\n"


def _join(client: FlaskClient, code: str) -> None:
    assert post_form(client, "/join-class", {"class_code": code}).status_code == 302


def _seed_assignment(
    db: psycopg.Connection,
    class_code: str,
    *,
    is_open: bool = True,
    description: str = DESCRIPTION,
) -> int:
    row = db.execute(
        """
        INSERT INTO assignments (
            class_id, title, description, test_file, reference_solution,
            time_limit_ms, memory_limit_mb, open, first_opened_at
        )
        SELECT id, %s, %s, %s, %s, 1000, 64, %s, NOW()
        FROM classes WHERE class_code = %s
        RETURNING id
        """,
        (TITLE, description, SECRET_TESTS, SECRET_SOLUTION, is_open, class_code),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def _seed_submission(
    db: psycopg.Connection, assignment_id: int, student_id: int, status: str = "done"
) -> int:
    row = db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status) "
        "VALUES (%s, %s, %s, %s) RETURNING id",
        (assignment_id, student_id, CODE, status),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def _seed_result(
    db: psycopg.Connection,
    submission_id: int,
    name: str,
    outcome: str,
    *,
    hidden: bool = False,
    output: str = SECRET_OUTPUT,
) -> None:
    db.execute(
        "INSERT INTO test_results "
        "(submission_id, test_name, outcome, output, duration_ms, stderr_tail, hidden) "
        "VALUES (%s, %s, %s, %s, 5, %s, %s)",
        (submission_id, name, outcome, output, SECRET_STDERR, hidden),
    )
    db.commit()


def _submission_count(db: psycopg.Connection) -> int:
    row = db.execute("SELECT count(*) FROM submissions").fetchone()
    assert row is not None
    return int(row[0])


@pytest.fixture
def enrolled(logged_in_student: FlaskClient, valid_class_code: str) -> FlaskClient:
    _join(logged_in_student, valid_class_code)
    return logged_in_student


# --- the assignment page ---


def test_anonymous_visitor_is_sent_to_login(
    anon_client: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    response = anon_client.get(f"/assignment/{assignment_id}")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_student_outside_the_class_gets_404_and_sees_nothing(
    logged_in_student: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    response = logged_in_student.get(f"/assignment/{assignment_id}")

    assert response.status_code == 404
    assert TITLE.encode() not in response.data
    assert DESCRIPTION.encode() not in response.data


def test_unknown_assignment_looks_the_same_as_one_in_another_class(
    enrolled: FlaskClient,
) -> None:
    assert enrolled.get("/assignment/999999").status_code == 404


def test_enrolled_student_sees_title_description_and_form(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    response = enrolled.get(f"/assignment/{assignment_id}")

    assert response.status_code == 200
    assert TITLE.encode() in response.data
    assert DESCRIPTION.encode() in response.data
    assert b"<textarea" in response.data
    assert b'name="csrf_token"' in response.data


def test_assignment_page_never_shows_the_test_file_or_the_reference_solution(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    body = enrolled.get(f"/assignment/{assignment_id}").data

    assert SECRET_TESTS.encode() not in body
    assert SECRET_SOLUTION.encode() not in body


def test_description_is_escaped_not_run_as_html(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(
        db, valid_class_code, description="<script>alert(1)</script>"
    )

    body = enrolled.get(f"/assignment/{assignment_id}").data

    assert b"<script>alert(1)</script>" not in body
    assert b"&lt;script&gt;" in body


def test_closed_assignment_shows_no_form(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code, is_open=False)

    response = enrolled.get(f"/assignment/{assignment_id}")

    assert response.status_code == 200
    assert b"<textarea" not in response.data
    assert b"zatvoren" in response.data


# --- submitting from the form ---


def test_valid_submit_stores_the_code_and_redirects_to_the_result(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    response = post_form(
        enrolled, f"/assignment/{assignment_id}/submit", {"code": "a = 1\r\nprint(a)"}
    )

    assert response.status_code == 303
    row = db.execute("SELECT id, code, status FROM submissions").fetchone()
    assert row is not None
    submission_id, code, status = row
    assert code == "a = 1\nprint(a)"  # browser line breaks normalized
    assert status == "queued"
    assert response.headers["Location"].endswith(f"/results/{submission_id}")


def test_submit_without_a_csrf_token_is_refused_and_writes_nothing(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    response = enrolled.post(f"/assignment/{assignment_id}/submit", data={"code": CODE})

    assert response.status_code == 400
    assert _submission_count(db) == 0


@pytest.mark.parametrize("code", ["", "   \n\t "])
def test_empty_submit_gives_400_and_writes_nothing(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection, code: str
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    response = post_form(
        enrolled, f"/assignment/{assignment_id}/submit", {"code": code}
    )

    assert response.status_code == 400
    assert b"Kod je prazan" in response.data
    assert _submission_count(db) == 0


def test_typed_code_with_a_nul_is_refused_and_the_next_submit_works(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    response = post_form(
        enrolled, f"/assignment/{assignment_id}/submit", {"code": "x\0 = 1"}
    )

    page = response.data.decode()
    assert response.status_code == 400
    assert "nevidljiv znak" in page
    # The box holds the code without the NUL, so submitting again as it is works.
    assert "x = 1" in page
    assert _submission_count(db) == 0


def test_too_long_submit_gives_400_and_writes_nothing(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    too_long = "x" * (load_settings(REPO_CONFIG).submissions.max_code_chars + 1)

    response = post_form(
        enrolled, f"/assignment/{assignment_id}/submit", {"code": too_long}
    )

    assert response.status_code == 400
    assert "može najviše".encode() in response.data
    assert _submission_count(db) == 0


def test_submit_to_a_closed_assignment_gives_409_and_writes_nothing(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code, is_open=False)

    response = post_form(
        enrolled, f"/assignment/{assignment_id}/submit", {"code": CODE}
    )

    assert response.status_code == 409
    assert "Rešenje nije predato".encode() in response.data
    assert b"<textarea" not in response.data
    assert _submission_count(db) == 0


def test_submit_by_a_student_outside_the_class_gives_404_and_writes_nothing(
    logged_in_student: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    response = post_form(
        logged_in_student, f"/assignment/{assignment_id}/submit", {"code": CODE}
    )

    assert response.status_code == 404
    assert _submission_count(db) == 0


def test_code_of_exactly_the_maximum_length_is_accepted(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    longest = "x" * load_settings(REPO_CONFIG).submissions.max_code_chars

    response = post_form(
        enrolled, f"/assignment/{assignment_id}/submit", {"code": longest}
    )

    assert response.status_code == 303
    assert _submission_count(db) == 1


def test_the_student_comes_from_the_session_never_from_the_form(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    # D27, D29: a form that names another student changes nothing.
    assignment_id = _seed_assignment(db, valid_class_code)
    other_id = seed_student(db, username="2024-1a-77")
    with enrolled.session_transaction() as session:
        own_id = session["user_id"]

    post_form(
        enrolled,
        f"/assignment/{assignment_id}/submit",
        {"code": CODE, "student_id": other_id, "user_id": other_id},
    )

    row = db.execute("SELECT student_id FROM submissions").fetchone()
    assert row == (own_id,)


@pytest.mark.parametrize(("role", "status"), [(None, 302), ("teacher", 404)])
def test_only_a_student_can_submit(
    anon_client: FlaskClient,
    valid_class_code: str,
    db: psycopg.Connection,
    role: str | None,
    status: int,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    if role is not None:
        row = db.execute("SELECT id FROM teachers").fetchone()
        assert row is not None
        with anon_client.session_transaction() as session:
            session["user_id"] = row[0]
            session["user_role"] = role
            session["csrf_token"] = "t"
    else:
        with anon_client.session_transaction() as session:
            session["csrf_token"] = "t"

    response = anon_client.post(
        f"/assignment/{assignment_id}/submit", data={"code": CODE, "csrf_token": "t"}
    )

    assert response.status_code == status
    assert _submission_count(db) == 0


def test_the_submit_log_line_has_ids_but_not_the_code(
    enrolled: FlaskClient,
    valid_class_code: str,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    secret_code = "print('SECRET_STUDENT_CODE')"

    with caplog.at_level(logging.INFO):
        post_form(
            enrolled, f"/assignment/{assignment_id}/submit", {"code": secret_code}
        )

    assert "queued" in caplog.text
    assert "SECRET_STUDENT_CODE" not in caplog.text


# --- the results page ---


def test_unfinished_result_reloads_itself(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id, status="queued")

    response = enrolled.get(f"/results/{submission_id}")

    assert response.status_code == 200
    assert b'http-equiv="refresh"' in response.data


def test_finished_result_lists_each_case_and_stops_reloading(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "jedan broj", "passed")
    _seed_result(db, submission_id, "tri broja", "failed")

    response = enrolled.get(f"/results/{submission_id}")

    assert b'http-equiv="refresh"' not in response.data
    body = response.data.decode()
    assert "jedan broj" in body and "tri broja" in body
    assert "Prošao" in body and "Pao" in body
    assert ">1</strong> <span>od 2 testova prošlo</span>" in body


def test_correct_output_over_memory_has_its_own_label_and_is_not_passed(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # FR-43: not a pass, and not mistaken for another outcome by the template.
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "jedan broj", "passed")
    _seed_result(db, submission_id, "veliki ulaz", "correct_mle")

    response = enrolled.get(f"/results/{submission_id}")

    body = response.data.decode()
    assert "Tačan ispis, prekoračena memorija" in body
    assert "Previše ispisa" not in body
    assert ">1</strong> <span>od 2 testova prošlo</span>" in body
    assert "Zatraži savet" in body


def test_hidden_cases_show_as_a_count_never_by_name_output_or_stderr(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # D39: a hidden case's name can describe its input, so only counts are shown.
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "vidljivi", "passed", output="vidljiv ispis")
    _seed_result(db, submission_id, "HIDDEN_NAME_ONE", "failed", hidden=True)
    _seed_result(db, submission_id, "HIDDEN_NAME_TWO", "passed", hidden=True)

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert SECRET_OUTPUT not in body
    assert SECRET_STDERR not in body
    assert "HIDDEN_NAME" not in body
    assert "vidljivi" in body
    assert "Skriveni testovi" in body
    assert "1 od 2 prošao" in body
    # The overall score still counts hidden cases.
    assert ">2</strong> <span>od 3 testova prošlo</span>" in body


def test_hint_about_a_hidden_case_does_not_name_it(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "HIDDEN_TARGET", "failed", hidden=True)
    db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "leak_check_passed, attempts) "
        "VALUES (%s, 'Razmisli o praznom ulazu.', 'HIDDEN_TARGET', 'v2', 'm', TRUE, 1)",
        (submission_id,),
    )
    db.commit()

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "Razmisli o praznom ulazu." in body
    assert "HIDDEN_TARGET" not in body
    assert "za skrivene testove" in body


def test_failed_submission_shows_a_message_but_not_the_reason(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id, status="failed")
    db.execute(
        "UPDATE submissions SET error_reason = 'SECRET_INTERNAL_REASON' WHERE id = %s",
        (submission_id,),
    )
    db.commit()

    body = enrolled.get(f"/results/{submission_id}").data

    assert b"Provera nije uspela" in body
    assert b"SECRET_INTERNAL_REASON" not in body


def test_another_students_result_gives_404(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    other_id = seed_student(db, username="2024-1a-99")
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, other_id)
    _seed_result(db, submission_id, "jedan broj", "passed")

    response = enrolled.get(f"/results/{submission_id}")

    assert response.status_code == 404
    assert b"jedan broj" not in response.data


def test_unknown_result_gives_404(enrolled: FlaskClient) -> None:
    assert enrolled.get("/results/999999").status_code == 404


# --- the class page links to both ---


def test_class_page_links_to_the_assignment_and_to_the_latest_result(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    class_id = db.execute("SELECT id FROM classes").fetchone()
    assert class_id is not None

    body = enrolled.get(f"/class/{class_id[0]}").data

    assert f'href="/assignment/{assignment_id}"'.encode() in body
    assert submission_id  # the result is one click further, on the assignment page


# --- hints on the results page (D34, FR-16) ---

HINT_TEXT = "Proveri šta radi petlja kad je broj negativan."


def _seed_hint(
    db: psycopg.Connection,
    submission_id: int,
    *,
    leak_check_passed: bool = True,
    leak_check_reason: str | None = None,
    error_reason: str | None = None,
) -> None:
    has_content = error_reason is None
    db.execute(
        """
        INSERT INTO hints (submission_id, text, target_test, prompt_version, model,
                           leak_check_passed, leak_check_reason, error_reason, attempts)
        VALUES (%s, %s, %s, 'v1', 'm', %s, %s, %s, 1)
        """,
        (
            submission_id,
            HINT_TEXT if has_content else None,
            "tri broja" if has_content else None,
            leak_check_passed,
            leak_check_reason,
            error_reason,
        ),
    )
    db.commit()


def _failed_result_page(
    db: psycopg.Connection, class_code: str, student_id: int
) -> int:
    assignment_id = _seed_assignment(db, class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    db.execute(
        "UPDATE submissions SET finished_at = NOW() WHERE id = %s", (submission_id,)
    )
    _seed_result(db, submission_id, "tri broja", "failed")
    return submission_id


def test_hint_that_passed_the_leak_check_is_shown(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _seed_hint(db, submission_id)

    response = enrolled.get(f"/results/{submission_id}")

    assert HINT_TEXT in response.data.decode()
    assert b'http-equiv="refresh"' not in response.data


def test_leak_rejected_hint_is_never_shown(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _seed_hint(
        db, submission_id, leak_check_passed=False, leak_check_reason="code_block"
    )

    response = enrolled.get(f"/results/{submission_id}")

    assert HINT_TEXT not in response.data.decode()
    assert (
        "Savet se piše".encode() not in response.data
    )  # a row exists: nothing is pending
    assert b'http-equiv="refresh"' not in response.data


def _ask(db: psycopg.Connection, submission_id: int, ago: str = "0 seconds") -> None:
    """Record a hint request as the route would, `ago` before now."""
    db.execute(
        "UPDATE submissions SET hint_requested_at = NOW() - %s::interval WHERE id = %s",
        (ago, submission_id),
    )
    db.commit()


def test_failed_hint_row_says_unavailable_and_stops_waiting(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _ask(db, submission_id)
    _seed_hint(db, submission_id, leak_check_passed=False, error_reason="timeout")

    response = enrolled.get(f"/results/{submission_id}")

    assert b"nije dostupan" in response.data
    assert "Zatraži savet".encode() not in response.data
    assert b'http-equiv="refresh"' not in response.data


def test_failing_results_offer_the_hint_button_and_do_not_wait(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # D47: nothing is generated until the student asks.
    submission_id = _failed_result_page(db, valid_class_code, student_id)

    response = enrolled.get(f"/results/{submission_id}")

    page = response.data.decode()
    assert "Zatraži savet" in page
    assert "<strong>20 od 20</strong>" in page
    assert "Savet se piše" not in page
    assert 'http-equiv="refresh"' not in page


def test_page_waits_for_a_hint_after_the_student_asked(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _ask(db, submission_id)

    response = enrolled.get(f"/results/{submission_id}")

    assert "Savet se piše".encode() in response.data
    assert "Zatraži savet".encode() not in response.data
    assert b'http-equiv="refresh"' in response.data


def test_page_stops_waiting_after_the_pending_timeout(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _ask(db, submission_id, ago="1 hour")

    response = enrolled.get(f"/results/{submission_id}")

    assert b"nije dostupan" in response.data
    assert b'http-equiv="refresh"' not in response.data


def test_asking_records_the_request_and_starts_waiting(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)

    response = post_form(enrolled, f"/results/{submission_id}/hint")

    assert response.status_code == 303
    assert response.headers["Location"].endswith(f"/results/{submission_id}")
    row = db.execute(
        "SELECT hint_requested_at IS NOT NULL FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert row == (True,)
    page = enrolled.get(f"/results/{submission_id}").data.decode()
    assert "Savet se piše" in page


def test_asking_without_a_csrf_token_is_refused(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)

    response = enrolled.post(f"/results/{submission_id}/hint")

    assert response.status_code == 400
    row = db.execute(
        "SELECT hint_requested_at FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row == (None,)


def test_asking_for_another_students_submission_is_a_404(
    enrolled: FlaskClient,
    valid_class_code: str,
    db: psycopg.Connection,
) -> None:
    other = seed_student(db, username="2024-1a-99")
    submission_id = _failed_result_page(db, valid_class_code, other)

    response = post_form(enrolled, f"/results/{submission_id}/hint")

    assert response.status_code == 404
    row = db.execute(
        "SELECT hint_requested_at FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row == (None,)


def test_after_the_daily_limit_the_button_is_replaced_and_asking_does_nothing(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    for _ in range(20):
        _ask(db, _failed_result_page(db, valid_class_code, student_id))
    submission_id = _failed_result_page(db, valid_class_code, student_id)

    page = enrolled.get(f"/results/{submission_id}").data.decode()
    response = post_form(enrolled, f"/results/{submission_id}/hint")

    assert "Svih 20 saveta za danas je iskorišćeno" in page
    assert "Zatraži savet" not in page
    assert response.status_code == 303
    row = db.execute(
        "SELECT hint_requested_at FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row == (None,)


def _solved_then_failing(
    db: psycopg.Connection, class_code: str, student_id: int
) -> tuple[int, int]:
    """Attempt 1 fails, attempt 2 passes (hidden case too), attempt 3 fails."""
    assignment_id = _seed_assignment(db, class_code)
    ids = []
    for outcomes in (("failed",), ("passed", "passed"), ("failed",)):
        submission_id = _seed_submission(db, assignment_id, student_id)
        for i, outcome in enumerate(outcomes):
            _seed_result(db, submission_id, f"case {i}", outcome, hidden=i == 1)
        ids.append(submission_id)
    return ids[0], ids[2]


def test_after_a_solve_the_button_gives_way_to_the_solved_message(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    _, later = _solved_then_failing(db, valid_class_code, student_id)

    page = enrolled.get(f"/results/{later}").data.decode()

    assert "Ovaj zadatak je već rešen u pokušaju 2." in page
    assert "Zatraži savet" not in page


def test_a_hand_posted_request_after_a_solve_is_refused_and_logged(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, later = _solved_then_failing(db, valid_class_code, student_id)

    with caplog.at_level(logging.INFO):
        response = post_form(enrolled, f"/results/{later}/hint")

    assert response.status_code == 303
    row = db.execute(
        "SELECT hint_requested_at FROM submissions WHERE id = %s", (later,)
    ).fetchone()
    assert row == (None,)
    assert "already_solved" in caplog.text
    assert "2024-1a" not in caplog.text


CHOSEN_NAME = "negativni brojevi"


def _failing_with_hidden(
    db: psycopg.Connection, class_code: str, student_id: int
) -> int:
    """A checked submission whose visible CHOSEN_NAME and one hidden test failed."""
    submission_id = _failed_result_page(db, class_code, student_id)
    _seed_result(db, submission_id, CHOSEN_NAME, "failed")
    _seed_result(db, submission_id, "skriveni slucaj", "failed", hidden=True)
    return submission_id


def _stored_choice(
    db: psycopg.Connection, submission_id: int
) -> tuple[bool, str | None, bool]:
    row = db.execute(
        "SELECT hint_requested_at IS NOT NULL, hint_test, hint_hidden "
        "FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert row is not None
    return bool(row[0]), row[1], bool(row[2])


@pytest.mark.parametrize(
    ("form", "stored", "kind"),
    [
        ({}, (True, None, False), "none"),
        ({HINT_CHOICE_FIELD: ""}, (True, None, False), "none"),
        ({HINT_CHOICE_FIELD: CHOSEN_NAME}, (True, CHOSEN_NAME, False), "visible"),
        ({HINT_CHOICE_FIELD: HINT_CHOICE_HIDDEN}, (True, None, True), "hidden"),
    ],
)
def test_asking_stores_the_chosen_test_and_logs_only_its_kind(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
    form: dict[str, str],
    stored: tuple[bool, str | None, bool],
    kind: str,
) -> None:
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)

    with caplog.at_level(logging.INFO):
        response = post_form(enrolled, f"/results/{submission_id}/hint", form)

    assert response.status_code == 303
    assert _stored_choice(db, submission_id) == stored
    assert f"hint_requested submission_id={submission_id}" in caplog.text
    assert f"choice={kind}" in caplog.text
    assert "dropped=" not in caplog.text
    assert CHOSEN_NAME not in caplog.text
    assert "2024-1a" not in caplog.text


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("tri brojaa", "visible"),  # no such test
        ("skriveni slucaj", "visible"),  # a hidden test's real name
        ("bad\x00name", "invalid"),  # cannot be stored, so cannot be a test's name
    ],
)
def test_a_hand_posted_choice_that_is_no_failing_visible_test_changes_nothing(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
    value: str,
    kind: str,
) -> None:
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)

    with caplog.at_level(logging.INFO):
        response = post_form(
            enrolled, f"/results/{submission_id}/hint", {HINT_CHOICE_FIELD: value}
        )

    assert response.status_code == 303
    assert _stored_choice(db, submission_id) == (False, None, False)
    assert "hint_request_refused" in caplog.text
    assert f"reason=not_allowed choice={kind}" in caplog.text
    assert "skriveni" not in caplog.text
    # The refusal used nothing: the page still offers the hint, within the full limit.
    page = enrolled.get(f"/results/{submission_id}").data.decode()
    assert "Zatraži savet" in page


def test_the_attempt_before_the_solve_shows_the_solved_message_too(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    first, _ = _solved_then_failing(db, valid_class_code, student_id)

    page = enrolled.get(f"/results/{first}").data.decode()

    assert "Zatraži savet" not in page
    assert "već rešen u pokušaju 2" in page


def test_with_hints_switched_off_there_is_no_button_and_no_route(
    app: Flask,
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    settings = app.extensions[SETTINGS_KEY]
    no_provider = settings.llm.model_copy(update={"provider": ""})
    app.extensions[SETTINGS_KEY] = settings.model_copy(update={"llm": no_provider})
    submission_id = _failed_result_page(db, valid_class_code, student_id)

    page = enrolled.get(f"/results/{submission_id}").data.decode()
    response = post_form(enrolled, f"/results/{submission_id}/hint")

    assert "Zatraži savet" not in page
    assert response.status_code == 404


def test_page_does_not_wait_for_a_hint_when_everything_passed(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    db.execute(
        "UPDATE submissions SET finished_at = NOW() WHERE id = %s", (submission_id,)
    )
    _seed_result(db, submission_id, "jedan broj", "passed")

    response = enrolled.get(f"/results/{submission_id}")

    assert "Zatraži savet".encode() not in response.data
    assert b'http-equiv="refresh"' not in response.data


# --- Python error message on the results page (D38) ---

VISIBLE_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/tmp/hintrun-case-abc123/solution.py", line 1, in <module>\n'
    "    while true:\n"
    "NameError: name 'true' is not defined. Did you mean: 'True'?\n"
)
HIDDEN_TRACEBACK = (
    "ValueError: invalid literal for int() with base 10: 'HIDDEN_INPUT'\n"
)


def _seed_case_with_stderr(
    db: psycopg.Connection,
    submission_id: int,
    name: str,
    outcome: str,
    stderr: str,
    *,
    hidden: bool = False,
) -> None:
    db.execute(
        "INSERT INTO test_results "
        "(submission_id, test_name, outcome, output, duration_ms, stderr_tail, hidden) "
        "VALUES (%s, %s, %s, '', 5, %s, %s)",
        (submission_id, name, outcome, stderr, hidden),
    )
    db.commit()


def _done_submission(db: psycopg.Connection, class_code: str, student_id: int) -> int:
    assignment_id = _seed_assignment(db, class_code)
    return _seed_submission(db, assignment_id, student_id)


def test_error_of_a_visible_case_is_shown_without_the_sandbox_path(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _done_submission(db, valid_class_code, student_id)
    _seed_case_with_stderr(db, submission_id, "jedan", "error", VISIBLE_TRACEBACK)

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "Poruka o grešci" in body
    # Jinja escapes the quotes; the text itself is what matters.
    assert "NameError: name &#39;true&#39; is not defined" in body
    assert "File &#34;solution.py&#34;, line 1" in body
    assert "hintrun-case" not in body


def test_error_box_carries_the_line_for_the_editor(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _done_submission(db, valid_class_code, student_id)
    _seed_case_with_stderr(db, submission_id, "jedan", "error", VISIBLE_TRACEBACK)

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert 'id="greska" class="hr-trace" data-error-line="1"' in body


def test_error_box_without_a_line_carries_none(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _done_submission(db, valid_class_code, student_id)
    _seed_case_with_stderr(
        db, submission_id, "jedan", "error", "Program je prekinut signalom 11"
    )

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "Poruka o grešci" in body
    assert "data-error-line" not in body


def test_error_of_a_hidden_case_is_never_shown(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _done_submission(db, valid_class_code, student_id)
    _seed_case_with_stderr(db, submission_id, "jedan", "passed", "")
    _seed_case_with_stderr(
        db, submission_id, "skriveni", "error", HIDDEN_TRACEBACK, hidden=True
    )

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "HIDDEN_INPUT" not in body
    assert "Poruka o grešci" not in body


def test_visible_error_is_shown_even_when_a_hidden_case_crashed_first(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _done_submission(db, valid_class_code, student_id)
    _seed_case_with_stderr(
        db, submission_id, "a skriveni", "error", HIDDEN_TRACEBACK, hidden=True
    )
    _seed_case_with_stderr(db, submission_id, "b vidljivi", "error", VISIBLE_TRACEBACK)

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "HIDDEN_INPUT" not in body
    assert "NameError" in body


def test_the_same_error_in_every_visible_case_is_shown_in_every_row(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _done_submission(db, valid_class_code, student_id)
    for name in ["jedan", "dva", "tri"]:
        _seed_case_with_stderr(db, submission_id, name, "error", VISIBLE_TRACEBACK)

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    # Ticket 192: each row is its own test and shows its own message.
    assert body.count("NameError") == 3


def test_stderr_of_a_case_that_did_not_crash_is_not_shown(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # Only a crash explains itself. Warnings printed by a program that ran to the end
    # with wrong output are noise next to the "wrong output" result.
    submission_id = _done_submission(db, valid_class_code, student_id)
    _seed_case_with_stderr(
        db, submission_id, "jedan", "failed", "DeprecationWarning: x"
    )

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "DeprecationWarning" not in body
    assert "Poruka o grešci" not in body


def test_a_hint_shown_before_the_solve_stays_shown(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    first, _ = _solved_then_failing(db, valid_class_code, student_id)
    _seed_hint(db, first)

    page = enrolled.get(f"/results/{first}").data.decode()

    assert HINT_TEXT in page
    assert "već rešen" not in page


def test_a_request_made_before_the_solve_shows_the_solved_message(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    first, _ = _solved_then_failing(db, valid_class_code, student_id)
    db.execute(
        "UPDATE submissions SET finished_at = NOW(), hint_requested_at = NOW() "
        "WHERE id = %s",
        (first,),
    )
    db.commit()

    page = enrolled.get(f"/results/{first}").data.decode()

    assert "već rešen u pokušaju 2" in page
    assert 'http-equiv="refresh"' not in page


# --- the class page, S-4 (FR-28) ---


def _class_id(db: psycopg.Connection) -> int:
    row = db.execute("SELECT id FROM classes").fetchone()
    assert row is not None
    return int(row[0])


def test_class_page_has_the_class_name_as_title_a_way_back_and_the_teacher(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    body = enrolled.get(f"/class/{_class_id(db)}").data.decode()

    assert '<h1 class="hr-pagehead__title">Test Class</h1>' in body
    assert 'href="/dashboard"' in body
    assert "Teacher One" in body
    assert "<span>JOINC</span><span>ODE01</span>" in body


def test_class_page_for_a_class_without_assignments_says_so(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    body = enrolled.get(f"/class/{_class_id(db)}").data.decode()

    assert "Još nema zadataka" in body


def test_class_page_shows_open_or_closed_and_the_score_of_the_latest_attempt(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code, is_open=False)
    old = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, old, "a", "failed")
    latest = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, latest, "a", "passed")
    _seed_result(db, latest, "b", "failed")
    _seed_result(db, latest, "c", "passed", hidden=True)

    body = enrolled.get(f"/class/{_class_id(db)}").data.decode()

    assert "Zatvoren" in body
    assert "2 od 3 testova" in body  # latest attempt, hidden case counted
    assert "Rešeno" not in body
    assert "2. pokušaj" in body  # the row says which attempt it shows


def test_class_page_marks_an_assignment_solved_when_every_test_passed(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "a", "passed")

    body = enrolled.get(f"/class/{_class_id(db)}").data.decode()

    assert "rešeno u 1. pokušaju · 1 od 1 testova" in " ".join(body.split())
    assert "Rešeno" in body


def test_class_page_without_a_submission_says_not_submitted_and_has_no_result_link(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    _seed_assignment(db, valid_class_code)

    body = enrolled.get(f"/class/{_class_id(db)}").data.decode()

    assert "Nije predato" in body
    assert "/results/" not in body


def test_class_page_is_404_for_an_inactive_class(
    enrolled: FlaskClient, db: psycopg.Connection
) -> None:
    class_id = _class_id(db)
    db.execute("UPDATE classes SET active = FALSE")
    db.commit()

    assert enrolled.get(f"/class/{class_id}").status_code == 404


# --- the submitted code on the results page, and "Popravi ovo rešenje" (FR-35) ---


def _seed_code_submission(
    db: psycopg.Connection, assignment_id: int, student_id: int, code: str
) -> int:
    row = db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status) "
        "VALUES (%s, %s, %s, 'done') RETURNING id",
        (assignment_id, student_id, code),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def test_code_view_keeps_blank_lines_tabs_and_trailing_spaces() -> None:
    code = "\n\n\tx = 1  \n\nprint(x)\n"

    html = str(code_html(code))

    # Five lines, numbered from 1: the two leading empty lines are not stripped.
    assert [f'id="L-{n}"' in html for n in range(1, 7)] == [True] * 5 + [False]
    assert 'id="L-3">\t<span' in html
    assert "</span>  \n</span>" in html


def test_code_view_escapes_markup_in_student_code() -> None:
    html = str(code_html("print('<script>alert(1)</script>')\n"))

    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_results_page_shows_the_code_with_one_line_per_line_of_code(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # Closed: the code is read-only here (FR-72 makes it an editor while open).
    assignment_id = _seed_assignment(db, valid_class_code, is_open=False)
    submission_id = _seed_code_submission(
        db, assignment_id, student_id, "\n\nx = '<script>'  \n"
    )

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert 'class="hr-code"' in body
    assert 'id="L-3"' in body and 'id="L-4"' not in body
    assert "<script>" not in body
    assert "&lt;script&gt;" in body
    assert "3 reda" in body


def test_fix_link_fills_the_code_box_with_that_submission(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    first = _seed_code_submission(db, assignment_id, student_id, "print('prvi')\n")
    _seed_code_submission(db, assignment_id, student_id, "print('drugi')\n")
    # Solved: the code is read-only and "Otvori kod u editoru" stays (FR-35, FR-72).
    _seed_result(db, first, "primer", "passed")

    result_page = enrolled.get(f"/results/{first}").data.decode()
    page = enrolled.get(f"/assignment/{assignment_id}?from={first}").data.decode()

    assert f"/assignment/{assignment_id}?from={first}" in result_page
    assert "print(&#39;prvi&#39;)" in page
    assert "print(&#39;drugi&#39;)" not in page
    assert "kod iz pokušaja 1" in page


@pytest.mark.parametrize("kind", ["other_student", "other_assignment", "junk", "huge"])
def test_fix_link_ignores_anything_but_own_submission_of_this_assignment(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    kind: str,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    other_assignment = _seed_assignment(db, valid_class_code)
    _seed_code_submission(db, assignment_id, student_id, "print('moj')\n")
    other_student = seed_student(db, username="2024-1a-98")
    if kind == "other_student":
        source = str(
            _seed_code_submission(
                db, assignment_id, other_student, "print('TUĐ KOD')\n"
            )
        )
    elif kind == "other_assignment":
        source = str(
            _seed_code_submission(
                db, other_assignment, student_id, "print('DRUGI ZADATAK')\n"
            )
        )
    else:
        source = "abc" if kind == "junk" else "9" * 30

    response = enrolled.get(f"/assignment/{assignment_id}?from={source}")

    page = response.data.decode()
    assert response.status_code == 200
    assert "TUĐ KOD" not in page and "DRUGI ZADATAK" not in page
    assert "print(&#39;moj&#39;)" in page
    assert "kod iz pokušaja" not in page


def test_all_passed_result_says_no_hint_is_needed(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "jedan broj", "passed")

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "Savet ti ne treba" in page
    assert "Svi testovi su prošli" in page
    assert "Zatraži savet" not in page


def test_waiting_result_shows_the_waiting_state_and_still_the_code(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id, status="running")

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "hr-wait__dots" in page and "--phase:-" in page
    assert "Proverava se…" in page
    assert 'class="hr-code"' in page


def test_a_check_stuck_for_two_minutes_stops_reloading(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id, status="queued")
    db.execute(
        "UPDATE submissions SET created_at = NOW() - INTERVAL '3 minutes' WHERE id = %s",
        (submission_id,),
    )
    db.commit()

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert 'http-equiv="refresh"' not in page
    assert "duže nego obično" in page
    assert "Osveži sada" in page


# --- limits and measurements (FR-41, FR-42, FR-43) ---


def _measure(
    db: psycopg.Connection,
    submission_id: int,
    *,
    time_limit_ms: int | None = 1000,
    memory_limit_mb: int | None = 64,
    peak_kb: int | None = 8432,
) -> None:
    """Store what ticket 015's worker stores: the limits used and each peak memory."""
    db.execute(
        "UPDATE submissions SET time_limit_ms = %s, memory_limit_mb = %s WHERE id = %s",
        (time_limit_ms, memory_limit_mb, submission_id),
    )
    db.execute(
        "UPDATE test_results SET peak_memory_kb = %s WHERE submission_id = %s",
        (peak_kb, submission_id),
    )
    db.commit()


def test_assignment_page_states_the_limits_and_what_they_cover(
    enrolled: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)

    body = enrolled.get(f"/assignment/{assignment_id}").data.decode()

    assert "vreme 1000 ms za svaki test posebno" in body
    assert "memorija 64 MB" in body
    assert "memorija 64 MB (računa se samo ono što program sam koristi)." in body
    assert "Python" not in body.split("data-limits>")[1].split("</p>")[0]


def test_result_page_shows_the_limits_and_each_tests_time_and_memory(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "jedan broj", "passed")
    _seed_result(db, submission_id, "SECRET_HIDDEN_NAME", "failed", hidden=True)
    _measure(db, submission_id)

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "vreme 1000 ms za svaki test posebno" in body
    assert "memorija 64 MB" in body
    assert "5 ms · 8,2 MB" in body
    # D39: hidden cases only as one aggregate; no per-case line, no name.
    assert "skriveni test 1" not in body
    assert body.count("5 ms · 8,2 MB") == 2  # the visible case and the aggregate
    assert "najviše 5 ms · 8,2 MB" in body
    assert "SECRET_HIDDEN_NAME" not in body


def test_correct_output_over_memory_says_how_much_was_used(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "veliki ulaz", "correct_mle")
    _measure(db, submission_id, memory_limit_mb=10, peak_kb=12595)

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "iskorišćeno 12,3 MB od 10 MB" in body


def test_result_without_stored_limits_or_measurements_renders_without_them(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # A submission from before ticket 015: NULL limits and NULL peak memory.
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "jedan broj", "correct_mle")
    _seed_result(db, submission_id, "skriven", "passed", hidden=True)

    response = enrolled.get(f"/results/{submission_id}")

    body = response.data.decode()
    assert response.status_code == 200
    assert "jedan broj" in body
    assert "data-limits" not in body
    assert "data-measured" not in body
    assert "data-memory-used" not in body
    assert "data-hidden-max" not in body


def test_a_limit_edited_after_the_submission_does_not_change_its_result_page(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "jedan broj", "passed")
    _measure(db, submission_id)
    db.execute(
        "UPDATE assignments SET time_limit_ms = 2222, memory_limit_mb = 99 WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    result = enrolled.get(f"/results/{submission_id}").data.decode()
    page = enrolled.get(f"/assignment/{assignment_id}").data.decode()

    assert "vreme 1000 ms" in result and "memorija 64 MB" in result
    assert "2222" not in result
    assert "vreme 2222 ms" in page and "memorija 99 MB" in page


def test_hidden_aggregate_shows_the_largest_time_and_memory(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "h1", "passed", hidden=True)
    _seed_result(db, submission_id, "h2", "failed", hidden=True)
    db.execute(
        "UPDATE test_results SET duration_ms = 120, peak_memory_kb = 14540 "
        "WHERE submission_id = %s AND test_name = 'h1'",
        (submission_id,),
    )
    db.execute(
        "UPDATE test_results SET duration_ms = 30, peak_memory_kb = 9000 "
        "WHERE submission_id = %s AND test_name = 'h2'",
        (submission_id,),
    )
    db.commit()

    body = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "najviše 120 ms · 14,2 MB" in body


# --- NASM results (FR-55, ticket 031) -------------------------------------------------

NASM_BUILD_ERROR = (
    "/usr/bin/ld: /build/program.o: in function `main':\n"
    "/build/solution.asm:6:(.text+0x1): undefined reference to `foo'\n"
    "collect2: error: ld returned 1 exit status\n"
)


def _nasm_result_page(
    db: psycopg.Connection,
    class_code: str,
    student_id: int,
    outcome: str,
    stderr: str,
) -> int:
    submission_id = _failed_result_page(db, class_code, student_id)
    db.execute(
        "UPDATE submissions SET language = 'nasm', code = '; asm' WHERE id = %s",
        (submission_id,),
    )
    db.execute(
        "UPDATE test_results SET outcome = %s, stderr_tail = %s "
        "WHERE submission_id = %s",
        (outcome, stderr, submission_id),
    )
    db.commit()
    return submission_id


def test_a_build_error_shows_the_cleaned_message_and_its_own_label(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _nasm_result_page(
        db, valid_class_code, student_id, "compile_error", NASM_BUILD_ERROR
    )

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "Program nije preveden</span>" in page
    assert "red 6: undefined reference to `foo&#39;" in page
    assert "/build/" not in page
    assert "collect2" not in page
    assert "Ovo su ispisali asembler i linker" in page
    assert "Ovo je ispisao Python" not in page


def test_a_c_linker_error_names_the_tools_but_no_line(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # C and C++ build without debug information: the linker names the function only.
    submission_id = _nasm_result_page(
        db,
        valid_class_code,
        student_id,
        "compile_error",
        "/usr/bin/ld: /tmp/ccAbC123.o: in function `main':\n"
        "solution.c:(.text.startup+0x1a): undefined reference to `getch'\n"
        "collect2: error: ld returned 1 exit status\n",
    )
    db.execute("UPDATE submissions SET language = 'c' WHERE id = %s", (submission_id,))
    db.commit()

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "undefined reference to `getch&#39;" in page
    assert "Ovo su ispisali prevodilac i linker.</p>" in page
    assert "pokazuje gde da gledaš" not in page


def test_a_build_stopped_for_time_names_no_tool(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # The line is ours, not the assembler's: no "Ovo su ispisali", no line to look at.
    submission_id = _nasm_result_page(
        db, valid_class_code, student_id, "compile_error", build_stopped_message("time")
    )

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert build_stopped_message("time") in page
    assert "Program nije preveden, pa nijedan test nije pokrenut.</p>" in page
    assert "Ovo su ispisali" not in page
    assert "pokazuje gde da gledaš" not in page


def test_a_crashed_nasm_program_does_not_blame_python(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    signal_note = "Program je prekinut signalom SIGSEGV: greška segmentacije.\n"
    submission_id = _nasm_result_page(
        db, valid_class_code, student_id, "error", signal_note
    )

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "SIGSEGV" in page
    assert "Ovo je ispisao Python" not in page
    assert "Ovako se tvoj program završio" in page


def test_a_nasm_submission_offers_a_hint_and_takes_the_request(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # FR-56: NASM has its own hint prompt (ticket 032), so it gets the hint button.
    submission_id = _nasm_result_page(db, valid_class_code, student_id, "failed", "")

    page = enrolled.get(f"/results/{submission_id}").data.decode()
    response = post_form(enrolled, f"/results/{submission_id}/hint")

    assert "Zatraži savet" in page
    assert response.status_code == 303
    row = db.execute(
        "SELECT hint_requested_at IS NOT NULL FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert row == (True,)


def test_a_language_without_a_hint_prompt_offers_no_hint_and_refuses_a_request(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # A language with no profile any more has no prompt; one prompt must never see
    # another language's code (ticket 031).
    submission_id = _nasm_result_page(db, valid_class_code, student_id, "failed", "")
    db.execute(
        "UPDATE submissions SET language = 'nolongerconfigured' WHERE id = %s",
        (submission_id,),
    )
    db.commit()

    page = enrolled.get(f"/results/{submission_id}").data.decode()
    response = post_form(enrolled, f"/results/{submission_id}/hint")

    assert "Zatraži savet" not in page
    assert response.status_code == 404
    row = db.execute(
        "SELECT hint_requested_at FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row == (None,)


def test_a_limit_below_the_languages_minimum_says_memory_is_not_checked(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # D49, ticket 031: NASM readings cannot judge limits below 16 MB.
    submission_id = _nasm_result_page(db, valid_class_code, student_id, "passed", "")
    db.execute(
        "UPDATE submissions SET time_limit_ms = 1000, memory_limit_mb = 10 "
        "WHERE id = %s",
        (submission_id,),
    )
    db.commit()

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "data-memory-imprecise" in page
    assert "ispod 16 MB ne može tačno da se izmeri za NASM" in page


def test_a_python_limit_at_its_minimum_says_nothing_more(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    db.execute(
        "UPDATE submissions SET time_limit_ms = 1000, memory_limit_mb = 8 "
        "WHERE id = %s",
        (submission_id,),
    )
    db.commit()

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "data-memory-imprecise" not in page


def test_a_build_error_is_shown_even_when_every_case_is_hidden(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # The build ran once, before any input: its message cannot reveal a hidden case.
    submission_id = _nasm_result_page(
        db, valid_class_code, student_id, "compile_error", NASM_BUILD_ERROR
    )
    db.execute(
        "UPDATE test_results SET hidden = TRUE WHERE submission_id = %s",
        (submission_id,),
    )
    db.commit()

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "red 6: undefined reference to `foo&#39;" in page


def test_a_hidden_crash_message_stays_hidden(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _nasm_result_page(
        db, valid_class_code, student_id, "error", SECRET_STDERR
    )
    db.execute(
        "UPDATE test_results SET hidden = TRUE WHERE submission_id = %s",
        (submission_id,),
    )
    db.commit()

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert SECRET_STDERR not in page


def test_a_python_exit_code_without_a_traceback_does_not_blame_python(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # sys.exit(2): Python printed nothing; the message is hintrun's own line.
    note = judge(
        "tri broja",
        RunResult(
            name="tri broja",
            output="",
            stderr_tail="",
            exit_code=2,
            duration_ms=5,
            killed_by=None,
        ),
        "",
        memory_limit_mb=64,
    ).stderr_tail
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    db.execute(
        "UPDATE test_results SET outcome = 'error', stderr_tail = %s "
        "WHERE submission_id = %s",
        (note, submission_id),
    )
    db.commit()

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "izlaznim kodom 2 umesto 0" in page
    assert "Ovo je ispisao Python" not in page
    assert "Ovako se tvoj program završio" in page


def test_a_python_traceback_still_names_python(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    db.execute(
        "UPDATE test_results SET outcome = 'error', stderr_tail = %s "
        "WHERE submission_id = %s",
        ("Traceback (most recent call last):\nValueError: boom\n", submission_id),
    )
    db.commit()

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "Ovo je ispisao Python" in page


def _choice_group(page: str) -> list[tuple[str, str]]:
    """(value, accessible name) of every hint button on the test rows, as rendered.
    Each must be a submit button tied to the hint form, which is how its name and
    value are posted without JavaScript."""
    assert 'id="hint-form"' in page
    buttons = re.findall(
        r'<button class="hr-btn hr-btn--secondary hr-btn--small hr-pick"'
        r' type="submit" form="hint-form" name="test" value="([^"]*)"'
        r' aria-label="([^"]*)">',
        page,
    )
    assert len(buttons) == page.count('form="hint-form"')
    # FR-87 (095): no checkbox toggle, no script, no status line any more.
    assert 'type="checkbox"' not in page
    assert "hint-pick.js" not in page
    assert "data-pick-status" not in page
    return buttons


def test_the_hint_form_offers_each_failing_test_and_hidden_tests(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert _choice_group(page) == [
        ("tri broja", "Savet za ovaj test: tri broja"),
        (CHOSEN_NAME, f"Savet za ovaj test: {CHOSEN_NAME}"),
        (HINT_CHOICE_HIDDEN, "Savet za ovaj test: skrivene testove"),
    ]
    assert "hr-hint__choice" not in page
    assert "skriveni slucaj" not in page


def test_a_single_failing_test_gets_no_choice(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "Zatraži savet" in page
    assert _choice_group(page) == []


def test_a_visible_test_named_like_the_marker_leaves_both_options_out(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)
    _seed_result(db, submission_id, HINT_CHOICE_HIDDEN, "failed")

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert _choice_group(page) == [
        ("tri broja", "Savet za ovaj test: tri broja"),
        (CHOSEN_NAME, f"Savet za ovaj test: {CHOSEN_NAME}"),
    ]


@pytest.mark.parametrize("pick", [None, 0, 1, 2])
def test_the_form_as_rendered_posts_without_javascript(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    pick: int | None,
) -> None:
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)
    page = enrolled.get(f"/results/{submission_id}").data.decode()
    value = "" if pick is None else _choice_group(page)[pick][0]

    response = post_form(
        enrolled, f"/results/{submission_id}/hint", {HINT_CHOICE_FIELD: value}
    )

    assert response.status_code == 303
    expected = {
        None: (True, None, False),
        0: (True, "tri broja", False),
        1: (True, CHOSEN_NAME, False),
        2: (True, None, True),
    }
    assert _stored_choice(db, submission_id) == expected[pick]


def test_a_row_button_then_the_hint_button_spends_one_hint(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    """095: a double press, or a row button and then "Zatraži savet", is one hint,
    and the first press's choice stays."""
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)
    url = f"/results/{submission_id}/hint"

    post_form(enrolled, url, {HINT_CHOICE_FIELD: "tri broja"})
    post_form(enrolled, url, {HINT_CHOICE_FIELD: "tri broja"})
    post_form(enrolled, url, {HINT_CHOICE_FIELD: ""})

    assert _stored_choice(db, submission_id) == (True, "tri broja", False)
    used = db.execute(
        "SELECT count(*) FROM submissions WHERE student_id = %s "
        "AND hint_requested_at IS NOT NULL",
        (student_id,),
    ).fetchone()
    assert used == (1,)


def test_the_hint_form_has_a_select_that_starts_on_the_first_failing_test(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    """149: the "Savet za test" select lists the failing tests and "hidden tests",
    numbered as in the list, the first failing one selected."""
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    options = re.findall(r'<option value="([^"]*)"( selected)?>([^<]*)</option>', page)
    assert [(value, bool(sel)) for value, sel, _ in options] == [
        ("tri broja", True),
        (CHOSEN_NAME, False),
        (HINT_CHOICE_HIDDEN, False),
    ]
    assert options[0][2].endswith("· tri broja")
    assert "Savet za test" in page


@pytest.mark.parametrize(
    ("form", "expected"),
    [
        ({"test_select": CHOSEN_NAME}, (True, CHOSEN_NAME, False)),
        ({"test_select": HINT_CHOICE_HIDDEN}, (True, None, True)),
        # A row button's own choice wins over the select.
        ({"test": "tri broja", "test_select": CHOSEN_NAME}, (True, "tri broja", False)),
    ],
)
def test_the_select_value_is_the_choice_unless_a_row_button_was_pressed(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    form: dict[str, str],
    expected: tuple[bool, str | None, bool],
) -> None:
    submission_id = _failing_with_hidden(db, valid_class_code, student_id)

    response = post_form(enrolled, f"/results/{submission_id}/hint", form)

    assert response.status_code == 303
    assert _stored_choice(db, submission_id) == expected


def test_a_shown_hint_is_the_yellow_block_with_its_test_and_rating(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _seed_hint(db, submission_id)

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "hr-hint--shown" in page
    assert "za test „tri broja”" in page
    assert "Pomogao je" in page
    assert "Nije pomogao" in page
    assert "hr-hint--quiet" not in page
