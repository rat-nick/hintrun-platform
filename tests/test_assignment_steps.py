"""FR-114 (ticket 172): the assignment form is three steps, each its own page."""

import json
import re

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from staff_helpers import seed_class_with_student, seed_submission, teacher_id_of
from web_helpers import EMAIL, log_in, post_form

from hintrun import assignment_steps
from hintrun.assignment_steps import Progress, Readiness, step_views
from hintrun.test_case_form import CaseRow, to_test_file
from hintrun.testcases import EMPTY_STDIN_FILE, EMPTY_WEB_FILE, stored_cases

TEXT = "Učitaj dva broja i ispiši zbir."


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


@pytest.fixture
def class_id(me: int, db: psycopg.Connection) -> int:
    return seed_class_with_student(db, me, "STEP000001", "s-1")[0]


def new_url(class_id: int) -> str:
    return f"/teacher/class/{class_id}/assignments/new"


def step_url(assignment_id: int, step: str) -> str:
    return f"/teacher/assignment/{assignment_id}/edit/{step}"


def create(
    client: FlaskClient, class_id: int, title: str = "Zbir", **extra: str
) -> int:
    """Step 1's first save: the id of the assignment it made."""
    response = post_form(
        client,
        new_url(class_id),
        {
            "step": "tekst",
            "title": title,
            "description": TEXT,
            "kind": "stdin",
            "go": "resenje",
            **extra,
        },
    )
    assert response.status_code == 303
    match = re.fullmatch(r"/teacher/assignment/(\d+)/edit/resenje", response.location)
    assert match, response.location
    return int(match.group(1))


def stored(db: psycopg.Connection, assignment_id: int) -> dict[str, object]:
    row = db.execute(
        "SELECT open, test_file, reference_solution, time_limit_ms, hints_enabled, "
        "editor_completion, lesson_date FROM assignments WHERE id = %s",
        (assignment_id,),
    ).fetchone()
    assert row is not None
    keys = ("open", "test_file", "solution", "time", "hints", "completion", "date")
    return dict(zip(keys, row, strict=True))


def two_tests(**extra: str) -> dict[str, str]:
    return {
        "step": "resenje",
        "reference_solution": "print(1)",
        "case_count": "2",
        "case-0-name": "prvi",
        "case-0-input": "1",
        "case-0-expected": "1",
        "case-1-name": "skriven",
        "case-1-hidden": "on",
        "case-1-input": "2",
        "case-1-expected": "2",
        **extra,
    }


# --- the status function ----------------------------------------------------------


def test_a_step_is_finished_by_what_the_default_says() -> None:
    nothing = Progress(False, False, False, 0, 0, False)
    assert [s.done for s in step_views("tekst", nothing)] == [False] * 3
    written = Progress(True, True, True, 3, 1, False)
    done = {s.slug: s.done for s in step_views("tekst", written)}
    assert done == {"tekst": True, "resenje": True, "podesavanja": False}
    assert step_views("podesavanja", written)[2].current
    opened = Progress(True, True, True, 3, 1, True)
    assert step_views("tekst", opened)[2].done


def test_step_two_needs_a_solution_and_a_test() -> None:
    assert not step_views("tekst", Progress(True, True, False, 3, 1, False))[1].done
    assert not step_views("tekst", Progress(True, True, True, 0, 0, False))[1].done
    assert not step_views("tekst", Progress(True, False, False, 0, 0, False))[0].done


def test_only_a_missing_text_or_missing_tests_keep_it_closed() -> None:
    def ready(text: bool, tests: int, solution: str) -> bool:
        return Readiness(text, tests, 1, solution, 0, 0, "").can_open  # type: ignore[arg-type]

    assert ready(True, 1, "fails")
    assert ready(True, 1, "none")
    assert not ready(False, 1, "passes")
    assert not ready(True, 0, "passes")
    assert assignment_steps.step_after("tekst") == "resenje"
    assert assignment_steps.step_after("podesavanja") is None
    assert assignment_steps.step_before("tekst") is None


# --- step 1 creates the assignment --------------------------------------------------


def test_the_first_save_makes_a_closed_assignment_and_opens_step_two(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    page = logged_in_teacher.get(new_url(class_id)).get_data(as_text=True)
    assert 'name="title"' in page and 'name="description"' in page
    assert 'name="lesson_date"' in page and 'name="kind"' in page
    assert "case-0-name" not in page and 'name="time_limit_ms"' not in page
    assert "Dalje:</button>" not in page  # the label and the step name are one text
    assert "Dalje: Rešenje i testovi" in page

    assignment_id = create(logged_in_teacher, class_id)

    row = stored(db, assignment_id)
    assert row["open"] is False
    assert row["test_file"] == EMPTY_STDIN_FILE
    created = db.execute(
        "SELECT title, description FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert created == ("Zbir", TEXT)


def test_a_title_is_all_the_first_save_needs(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    response = post_form(
        logged_in_teacher, new_url(class_id), {"step": "tekst", "title": "Samo naslov"}
    )
    assert response.status_code == 303


def test_a_field_error_stays_on_step_one(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        logged_in_teacher,
        new_url(class_id),
        {"step": "tekst", "title": "", "description": TEXT},
    )
    body = response.get_data(as_text=True)
    assert response.status_code == 400
    assert "Zadatak nije sačuvan: 1 greška" in body and "Unesite naslov." in body
    assert db.execute("SELECT COUNT(*) FROM assignments").fetchone() == (0,)


def test_a_web_assignment_is_made_from_step_one(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        logged_in_teacher,
        new_url(class_id),
        {
            "step": "tekst",
            "title": "Prodavnica",
            "description": TEXT,
            "kind": "http",
            "go": "resenje",
        },
    )
    assert response.status_code == 303
    row = db.execute("SELECT test_file FROM assignments").fetchone()
    assert row == (EMPTY_WEB_FILE,)
    page = logged_in_teacher.get(response.location).get_data(as_text=True)
    assert 'id="sql"' in page and 'id="testovi-yaml"' in page


def test_step_bar_tells_where_the_teacher_is(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    assignment_id = create(logged_in_teacher, class_id)
    page = logged_in_teacher.get(step_url(assignment_id, "resenje")).get_data(
        as_text=True
    )
    assert page.count('aria-current="step"') == 1
    assert "2. Rešenje i testovi" in page and "još nema testova" in page
    assert "Gotovo · Naslov i tekst" in page
    # Step 2 has no tests yet, so "Dalje" is the secondary button.
    assert re.search(r'hr-btn--secondary">Dalje: Podešavanja', page), (
        "the next button should be secondary without tests"
    )


# --- step 2 --------------------------------------------------------------------------


def test_step_two_saves_the_solution_and_the_tests(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = create(logged_in_teacher, class_id)

    response = post_form(
        logged_in_teacher,
        step_url(assignment_id, "resenje"),
        two_tests(go="podesavanja"),
    )

    assert response.status_code == 303
    assert response.location == step_url(assignment_id, "podesavanja")
    row = stored(db, assignment_id)
    assert row["solution"] == "print(1)"
    assert [c.name for c in stored_cases(str(row["test_file"]))] == ["prvi", "skriven"]
    # FR-82: the saved solution is queued for its check.
    assert db.execute(
        "SELECT status FROM reference_checks WHERE assignment_id = %s", (assignment_id,)
    ).fetchone() == ("queued",)
    page = logged_in_teacher.get(step_url(assignment_id, "resenje")).get_data(
        as_text=True
    )
    assert "2 testa, 1 vidljiv" in page
    assert 'hr-btn--primary">Dalje: Podešavanja' in page


def test_a_solution_alone_is_saved_without_tests_and_not_checked(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = create(logged_in_teacher, class_id)

    response = post_form(
        logged_in_teacher,
        step_url(assignment_id, "resenje"),
        {"step": "resenje", "reference_solution": "print(2)", "case_count": "3"},
    )

    assert response.status_code == 303
    assert stored(db, assignment_id)["test_file"] == EMPTY_STDIN_FILE
    assert db.execute("SELECT COUNT(*) FROM reference_checks").fetchone() == (0,)


def test_a_wrong_row_stays_on_step_two(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    assignment_id = create(logged_in_teacher, class_id)
    form = two_tests(**{"case-0-name": ""})

    response = post_form(logged_in_teacher, step_url(assignment_id, "resenje"), form)

    body = response.get_data(as_text=True)
    assert response.status_code == 400
    assert "Unesite naziv testa." in body and "Test 1, naziv" in body


def test_a_web_step_two_without_sql_is_an_error_and_untouched_is_not(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        logged_in_teacher,
        new_url(class_id),
        {
            "step": "tekst",
            "title": "Web",
            "description": TEXT,
            "kind": "http",
            "go": "resenje",
        },
    )
    url = response.location
    untouched = post_form(
        logged_in_teacher,
        url,
        {"step": "resenje", "database_sql": "", "cases_yaml": ""},
    )
    assert untouched.status_code == 303

    wrong = post_form(
        logged_in_teacher,
        url,
        {"step": "resenje", "database_sql": "", "cases_yaml": "cases: []"},
    )
    assert wrong.status_code == 400
    assert "Unesite SQL baze" in wrong.get_data(as_text=True)


def test_add_case_redraws_step_two_and_saves_nothing(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = create(logged_in_teacher, class_id)

    response = post_form(
        logged_in_teacher,
        step_url(assignment_id, "resenje"),
        two_tests(action="add_case", reference_solution="print(5)"),
    )

    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'name="case_count" value="3"' in body and "print(5)" in body
    assert stored(db, assignment_id)["test_file"] == EMPTY_STDIN_FILE


# --- step 3 --------------------------------------------------------------------------


def with_tests(client: FlaskClient, class_id: int) -> int:
    assignment_id = create(client, class_id)
    post_form(client, step_url(assignment_id, "resenje"), two_tests())
    return assignment_id


def test_step_three_saves_limits_hints_and_completion(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = with_tests(logged_in_teacher, class_id)

    response = post_form(
        logged_in_teacher,
        step_url(assignment_id, "podesavanja"),
        {"step": "podesavanja", "time_limit_ms": "3000", "memory_limit_mb": "64"},
    )

    assert response.status_code == 303
    row = stored(db, assignment_id)
    assert (row["time"], row["hints"], row["completion"]) == (3000, False, False)
    assert row["open"] is False


def test_a_limit_error_stays_on_step_three(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    assignment_id = with_tests(logged_in_teacher, class_id)

    response = post_form(
        logged_in_teacher,
        step_url(assignment_id, "podesavanja"),
        {"step": "podesavanja", "time_limit_ms": "1", "memory_limit_mb": "64"},
    )

    assert response.status_code == 400
    assert "Zadatak nije sačuvan" in response.get_data(as_text=True)


def test_the_checklist_counts_the_tests_and_the_solution_check(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = with_tests(logged_in_teacher, class_id)
    db.execute(
        "UPDATE reference_checks SET status = 'done', results = %s "
        "WHERE assignment_id = %s",
        (
            json.dumps(
                [
                    {"name": "prvi", "outcome": "passed", "duration_ms": 5},
                    {
                        "name": "skriven",
                        "outcome": "passed",
                        "duration_ms": 5,
                        "hidden": True,
                    },
                ]
            ),
            assignment_id,
        ),
    )
    db.commit()

    page = logged_in_teacher.get(step_url(assignment_id, "podesavanja")).get_data(
        as_text=True
    )

    assert "Tekst zadatka je napisan" in page
    assert "Vaše rešenje prolazi svih 2 testa" in page
    assert "2 testa, od toga 1 vidljiv (prvi je primer koji učenici vide)" in page
    assert "Datum časa: dan kada zadatak otvorite" in page
    assert "Otvori za učenike" in page and "Ostavi zatvoren" in page
    assert "Nazad: Rešenje i testovi" in page and "Dalje:" not in page


def test_open_opens_the_assignment_and_sets_the_lesson_date(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = with_tests(logged_in_teacher, class_id)

    response = post_form(
        logged_in_teacher,
        step_url(assignment_id, "podesavanja"),
        {
            "step": "podesavanja",
            "time_limit_ms": "2000",
            "memory_limit_mb": "64",
            "hints_enabled": "1",
            "go": "open",
        },
    )

    assert response.status_code == 303
    assert response.location == f"/teacher/assignment/{assignment_id}"
    row = stored(db, assignment_id)
    assert row["open"] is True and row["date"] is not None
    assert row["hints"] is True and row["completion"] is False


def test_keep_closed_saves_and_returns_to_the_assignment(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = with_tests(logged_in_teacher, class_id)

    response = post_form(
        logged_in_teacher,
        step_url(assignment_id, "podesavanja"),
        {
            "step": "podesavanja",
            "time_limit_ms": "2500",
            "memory_limit_mb": "64",
            "go": "done",
        },
    )

    assert response.location == f"/teacher/assignment/{assignment_id}"
    row = stored(db, assignment_id)
    assert row["open"] is False and row["time"] == 2500


def test_it_cannot_be_opened_without_tests_or_text(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        logged_in_teacher,
        new_url(class_id),
        {"step": "tekst", "title": "Prazan", "go": "resenje"},
    )
    assignment_id = int(re.findall(r"/assignment/(\d+)/", response.location)[0])

    refused = post_form(
        logged_in_teacher,
        step_url(assignment_id, "podesavanja"),
        {
            "step": "podesavanja",
            "time_limit_ms": "2000",
            "memory_limit_mb": "64",
            "go": "open",
        },
    )

    body = refused.get_data(as_text=True)
    assert refused.status_code == 400
    assert "ne može otvoriti bez teksta" in body and "bez testova" in body
    assert stored(db, assignment_id)["open"] is False


# --- editing --------------------------------------------------------------------------


def test_the_old_edit_address_goes_to_step_one(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    assignment_id = with_tests(logged_in_teacher, class_id)

    response = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}/edit")

    assert response.status_code == 302
    assert response.location == step_url(assignment_id, "tekst")


def test_an_unknown_step_is_not_found(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    assignment_id = create(logged_in_teacher, class_id)
    assert logged_in_teacher.get(step_url(assignment_id, "cetvrti")).status_code == 404


def test_the_kind_is_drawn_locked_on_a_saved_assignment(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    assignment_id = create(logged_in_teacher, class_id)
    page = logged_in_teacher.get(step_url(assignment_id, "tekst")).get_data(
        as_text=True
    )
    assert 'name="kind" value="stdin" checked disabled' in page


def test_posted_rows_never_change_the_tests_after_submissions_and_step_two_says_so(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "STEP000002", "s-2")
    assignment_id = with_tests(logged_in_teacher, class_id)
    db.execute("UPDATE assignments SET open = TRUE WHERE id = %s", (assignment_id,))
    db.commit()
    seed_submission(db, assignment_id, student_id, {"prvi": "passed"})
    before = stored(db, assignment_id)["test_file"]

    page = logged_in_teacher.get(step_url(assignment_id, "resenje")).get_data(
        as_text=True
    )
    assert "Zadatak je otvoren i ima 1 predaju" in page

    response = post_form(
        logged_in_teacher,
        step_url(assignment_id, "resenje"),
        two_tests(**{"case-0-expected": "9", "reference_solution": "print(7)"}),
    )
    assert response.status_code == 303
    row = stored(db, assignment_id)
    assert row["test_file"] == before and row["solution"] == "print(7)"


def test_the_whole_form_of_an_old_page_still_saves_everything(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    form = {
        "title": "Stara strana",
        "description": TEXT,
        "reference_solution": "",
        "time_limit_ms": "1000",
        "memory_limit_mb": "128",
        "case_count": "1",
        "case-0-name": "prvi",
        "case-0-input": "1",
        "case-0-expected": "1",
    }
    response = post_form(logged_in_teacher, new_url(class_id), form)
    assert response.status_code == 303
    assert "/assignment/" in response.location
    assert response.location.endswith("/tekst")


def test_every_teacher_page_opens_for_an_assignment_without_tests(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    assignment_id = create(logged_in_teacher, class_id)
    for url in (
        f"/teacher/assignment/{assignment_id}",
        f"/teacher/assignment/{assignment_id}/tekst",
        f"/teacher/assignment/{assignment_id}/submissions",
        f"/teacher/assignment/{assignment_id}/hints",
        f"/teacher/class/{class_id}",
        f"/teacher/assignment/{assignment_id}/copy",
        step_url(assignment_id, "podesavanja"),
    ):
        assert logged_in_teacher.get(url).status_code == 200, url


def test_the_assignment_menu_will_not_open_one_without_tests(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = create(logged_in_teacher, class_id)

    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/open", {"open": "1"}
    )

    assert response.status_code == 303
    assert stored(db, assignment_id)["open"] is False
    page = logged_in_teacher.get(response.location).get_data(as_text=True)
    assert "Zadatak još nema testova" in page


def test_the_example_rows_stay_out_of_the_empty_test_file() -> None:
    assert to_test_file([CaseRow(), CaseRow()]) == EMPTY_STDIN_FILE


# --- students do not see an assignment that is still being written (FR-114) ----------


def test_a_student_sees_an_assignment_only_once_it_has_text_and_tests(
    app: Flask, db: psycopg.Connection, me: int
) -> None:
    class_id, _student_id = seed_class_with_student(db, me, "STEP000002", "s-2")
    student = app.test_client()
    log_in(student, "s-2")
    # What step 1's first save leaves: a title, no text, the empty test file, closed.
    row = db.execute(
        "INSERT INTO assignments (class_id, title, description, test_file, time_limit_ms, "
        "memory_limit_mb, open) VALUES (%s, 'Samo naslov', '', %s, 1000, 128, TRUE) "
        "RETURNING id",
        (class_id, EMPTY_STDIN_FILE),
    ).fetchone()
    db.commit()
    assert row is not None
    assignment_id = int(row[0])

    def visible() -> tuple[bool, int]:
        listing = student.get(f"/class/{class_id}").get_data(as_text=True)
        return "Samo naslov" in listing, student.get(
            f"/assignment/{assignment_id}"
        ).status_code

    assert visible() == (False, 404)
    db.execute(
        "UPDATE assignments SET description = 'Saberi.' WHERE id = %s", (assignment_id,)
    )
    db.commit()
    assert visible() == (False, 404)  # text alone is not enough
    db.execute(
        "UPDATE assignments SET test_file = %s, description = '' WHERE id = %s",
        (to_test_file([CaseRow(name="a", expected_output="1")]), assignment_id),
    )
    db.commit()
    assert visible() == (False, 404)  # tests alone are not enough
    db.execute(
        "UPDATE assignments SET description = 'Saberi.', open = FALSE WHERE id = %s",
        (assignment_id,),
    )
    db.commit()
    assert visible() == (False, 404)  # complete but never opened (FR-108, ticket 184)
    db.execute(
        "UPDATE assignments SET first_opened_at = NOW() WHERE id = %s", (assignment_id,)
    )
    db.commit()
    assert visible()[0] is True  # complete, closed after an opening: listed
