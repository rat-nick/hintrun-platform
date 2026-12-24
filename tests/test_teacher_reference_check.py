"""The reference check panel on the teacher's assignment page (FR-82, ticket 066)."""

import json

import psycopg
from flask.testing import FlaskClient
from staff_helpers import (
    seed_assignment,
    seed_class_with_student,
    seed_other_teacher,
    teacher_id_of,
)
from test_teacher_routes import assignment_form
from web_helpers import EMAIL, post_form

from hintrun.reference_checks import queue_reference_check


def _case(
    name: str, outcome: str, output: str = "1", **extra: object
) -> dict[str, object]:
    return {
        "name": name,
        "outcome": outcome,
        "output": output,
        "duration_ms": 5,
        "hidden": name.startswith("SECRET"),
        **extra,
    }


def _assignment_with_check(
    db: psycopg.Connection,
    teacher_id: int,
    status: str = "queued",
    results: list[dict[str, object]] | None = None,
) -> int:
    class_id, _ = seed_class_with_student(db, teacher_id, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    db.execute(
        "UPDATE assignments SET reference_solution = 'print(1)' WHERE id = %s",
        (assignment_id,),
    )
    queue_reference_check(db, assignment_id)
    db.execute(
        "UPDATE reference_checks SET status = %s, results = %s WHERE assignment_id = %s",
        (status, json.dumps(results) if results is not None else None, assignment_id),
    )
    db.commit()
    return assignment_id


def _page(client: FlaskClient, assignment_id: int) -> str:
    response = client.get(f"/teacher/assignment/{assignment_id}/tekst")
    assert response.status_code == 200
    return str(response.data.decode())


def test_a_waiting_check_shows_waiting_and_polls(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _assignment_with_check(db, teacher_id_of(db, EMAIL))
    html = _page(logged_in_teacher, assignment_id)
    assert "Provera rešenja" in html
    assert "U redu čeka" in html
    assert f"/teacher/assignment/{assignment_id}/reference-check" in html
    assert 'hx-trigger="every 1s"' in html
    # htmx itself must be on the page, or the attributes do nothing (found in e2e).
    assert "vendor/htmx.min.js" in html

    db.execute("UPDATE reference_checks SET status = 'running'")
    db.commit()
    assert "Proverava se" in _page(logged_in_teacher, assignment_id)


def test_a_finished_check_stops_polling(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    results = [_case("visible one", "passed"), _case("SECRET_HIDDEN_CASE", "passed")]
    assignment_id = _assignment_with_check(
        db, teacher_id_of(db, EMAIL), "done", results
    )
    fragment = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/reference-check"
    ).data.decode()
    assert "hx-get" not in fragment
    assert "Rešenje prolazi svih 2 testa." in fragment


def test_a_check_that_passed_all_says_so_in_one_line(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    results = [_case("visible one", "passed"), _case("SECRET_HIDDEN_CASE", "passed")]
    assignment_id = _assignment_with_check(
        db, teacher_id_of(db, EMAIL), "done", results
    )
    html = _page(logged_in_teacher, assignment_id)
    assert "Rešenje prolazi svih 2 testa." in html
    panel = html.split("provera-resenja")[1].split("</section>")[0]
    assert "Očekivani izlaz" not in panel


def test_failing_cases_show_name_hidden_outcome_expected_and_actual(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    results = [
        _case("visible one", "passed"),
        _case("SECRET_HIDDEN_CASE", "failed", output="WRONG_ANSWER", output_cut=True),
    ]
    assignment_id = _assignment_with_check(
        db, teacher_id_of(db, EMAIL), "done", results
    )
    html = _page(logged_in_teacher, assignment_id)
    assert "ne prolazi 1 od 2 testa" in html
    assert "SECRET_HIDDEN_CASE" in html
    assert "skriven" in html
    assert "Pao" in html
    assert "Očekivani izlaz" in html
    assert "Izlaz rešenja" in html
    assert "WRONG_ANSWER" in html
    assert "Izlaz rešenja je skraćen" in html
    assert "hx-get" not in html


def test_a_failed_check_shows_a_reason_and_what_to_do(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _assignment_with_check(db, teacher_id_of(db, EMAIL), "failed")
    db.execute("UPDATE reference_checks SET error_reason = 'unknown language'")
    db.commit()
    html = _page(logged_in_teacher, assignment_id)
    assert "Provera nije uspela" in html
    assert "sačuvajte zadatak ponovo" in html
    # The internal reason is for the log, not the teacher.
    assert "unknown language" not in html


def test_no_panel_without_a_reference_solution(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "s-1"
    )
    assignment_id = seed_assignment(db, class_id)
    assert "Provera rešenja" not in _page(logged_in_teacher, assignment_id)
    response = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/reference-check"
    )
    assert response.status_code == 404


def test_another_teachers_check_is_a_404(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    other_id = seed_other_teacher(db)
    assignment_id = _assignment_with_check(db, other_id)
    response = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/reference-check"
    )
    assert response.status_code == 404


def test_saving_the_form_lands_on_the_page_with_the_panel(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "s-1"
    )
    assignment_id = seed_assignment(db, class_id)
    form = assignment_form(reference_solution="print(3)")

    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/edit", form
    )

    assert response.status_code == 303
    assert response.headers["Location"].endswith(
        f"/teacher/assignment/{assignment_id}/tekst"
    )
    page = logged_in_teacher.get(response.headers["Location"]).data.decode()
    assert 'id="provera-resenja"' in page
    assert "U redu čeka" in page


WEB_TESTS = """\
kind: http
database: |
  CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL);
cases:
  - name: profil
    steps:
      - method: GET
        path: /me
        expect: {status: 200}
"""


def _set_check(
    db: psycopg.Connection,
    assignment_id: int,
    status: str,
    results: list[dict[str, object]],
) -> None:
    db.execute(
        "UPDATE assignments SET reference_solution = 'x' WHERE id = %s",
        (assignment_id,),
    )
    queue_reference_check(db, assignment_id)
    db.execute(
        "UPDATE reference_checks SET status = %s, results = %s WHERE assignment_id = %s",
        (status, json.dumps(results), assignment_id),
    )
    db.commit()


def test_a_cut_web_answer_shows_as_cut_text_not_as_a_stdin_case(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "s-1"
    )
    assignment_id = seed_assignment(db, class_id, WEB_TESTS)
    cut = _case("profil", "failed", output='{"responses": [', output_cut=True)
    _set_check(db, assignment_id, "done", [cut])

    html = _page(logged_in_teacher, assignment_id)

    assert "Odgovor rešenja je skraćen" in html
    assert "Test ne očekuje nikakav izlaz" not in html


def test_a_correct_output_over_the_memory_limit_is_not_called_unfinished(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    results = [_case("visible one", "correct_mle"), _case("SECRET_HIDDEN_CASE", "tle")]
    assignment_id = _assignment_with_check(
        db, teacher_id_of(db, EMAIL), "done", results
    )
    html = _page(logged_in_teacher, assignment_id)
    assert "tačan, ali je rešenje prekoračilo ograničenje memorije" in html
    assert html.count("nije dovršilo ovaj test") == 1


def test_a_check_waiting_for_minutes_says_the_page_no_longer_refreshes(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _assignment_with_check(db, teacher_id_of(db, EMAIL))
    db.execute("UPDATE reference_checks SET created_at = NOW() - interval '3 minutes'")
    db.commit()
    html = _page(logged_in_teacher, assignment_id)
    assert "više ne osvežava sama" in html
    assert "hx-get" not in html


def test_a_waiting_panel_whose_check_was_replaced_is_told_to_reload(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "s-1"
    )
    assignment_id = seed_assignment(db, class_id)
    response = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/reference-check",
        headers={"HX-Request": "true"},
    )
    assert response.headers["HX-Refresh"] == "true"
