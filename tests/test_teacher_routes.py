import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    TEST_FILE,
    enroll,
    make_admin,
    seed_assignment,
    seed_class_with_student,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import (
    EMAIL,
    PASSWORD,
    USERNAME,
    log_in,
    post_form,
    seed_student,
    seed_teacher,
)

from hintrun.passwords import verify_password
from hintrun.teacher_db import update_assignment
from hintrun.testcases import parse_stdin_test_file

NEW_PASSWORD = "brand new pass"


def chip(code: str) -> str:
    """How a class code is drawn: two groups of five, split in the markup only."""
    return f"<span>{code[:5]}</span><span>{code[5:]}</span>"


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    """The logged-in teacher's id."""
    return teacher_id_of(db, EMAIL)


def assignment_form(**overrides: str) -> dict[str, str]:
    form = {
        "title": "Zbir dva broja",
        "description": "Učitaj dva broja i ispiši zbir.",
        "reference_solution": "",
        "time_limit_ms": "1000",
        "memory_limit_mb": "128",
        "case_count": "2",
        "case-0-name": "mali brojevi",
        "case-0-input": "1\r\n2",
        "case-0-expected": "3",
        "case-1-name": "skriveni",
        "case-1-hidden": "on",
        "case-1-input": "-1\r\n1",
        "case-1-expected": "0",
        "action": "save",
    }
    form.update(overrides)
    return form


def count(db: psycopg.Connection, table: str) -> int:
    row = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()  # noqa: S608 - test constant
    assert row is not None
    return int(row[0])


# --- access ---


def test_anonymous_is_sent_to_login(anon_client: FlaskClient) -> None:
    response = anon_client.get("/teacher/")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")


def test_student_gets_404(logged_in_student: FlaskClient) -> None:
    assert logged_in_student.get("/teacher/").status_code == 404


def test_teacher_sees_own_classes_only(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    seed_class_with_student(db, me, "MINE000001", "s-1")
    other_class, _ = seed_class_with_student(
        db, seed_other_teacher(db), "THEIRS0001", "s-2"
    )

    body = logged_in_teacher.get("/teacher/").data.decode()

    assert chip("MINE000001") in body
    assert chip("THEIRS0001") not in body
    assert logged_in_teacher.get(f"/teacher/class/{other_class}").status_code == 404


def test_other_teachers_assignment_submission_and_student_are_404(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    other_class, other_student = seed_class_with_student(
        db, seed_other_teacher(db), "THEIRS0001", "s-2"
    )
    assignment_id = seed_assignment(db, other_class)
    submission_id = seed_submission(
        db, assignment_id, other_student, {"visible one": "passed"}
    )

    for url in (
        f"/teacher/assignment/{assignment_id}",
        f"/teacher/assignment/{assignment_id}/edit",
        f"/teacher/submission/{submission_id}",
        f"/teacher/class/{other_class}/student/{other_student}/password",
    ):
        assert logged_in_teacher.get(url).status_code == 404, url

    # Writes are refused the same way, and change nothing.
    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/open", {"open": "0"}
    )
    assert response.status_code == 404
    row = db.execute(
        "SELECT open FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row == (True,)


def test_admin_sees_every_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    make_admin(db, me)
    other_class, _ = seed_class_with_student(
        db, seed_other_teacher(db), "THEIRS0001", "s-2"
    )

    assert chip("THEIRS0001") in logged_in_teacher.get("/teacher/").data.decode()
    assert logged_in_teacher.get(f"/teacher/class/{other_class}").status_code == 200


def test_post_without_csrf_token_is_refused(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    response = logged_in_teacher.post("/teacher/classes", data={"name": "1a"})
    assert response.status_code == 400
    assert count(db, "classes") == 0


def test_deleted_teacher_is_logged_out(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    db.execute("DELETE FROM teachers")
    db.commit()

    response = logged_in_teacher.get("/teacher/")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")


# --- classes ---


def test_create_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    response = post_form(logged_in_teacher, "/teacher/classes", {"name": "  I-3  "})

    assert response.status_code == 303
    row = db.execute("SELECT id, name, teacher_id, class_code FROM classes").fetchone()
    assert row is not None
    assert row[1:3] == ("I-3", me)
    assert len(row[3]) == 10
    assert response.headers["Location"].endswith(f"/teacher/class/{row[0]}")


@pytest.mark.parametrize("name", ["", "   ", "a" * 101])
def test_invalid_class_name_creates_nothing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, name: str
) -> None:
    response = post_form(logged_in_teacher, "/teacher/classes", {"name": name})
    assert response.status_code == 400
    assert count(db, "classes") == 0


def test_class_page_lists_students_and_assignments(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "2526-1a-07")
    seed_assignment(db, class_id)

    body = logged_in_teacher.get(f"/teacher/class/{class_id}/zadaci").data.decode()
    students = logged_in_teacher.get(f"/teacher/class/{class_id}/ucenici")

    assert "2526-1a-07" in students.data.decode()
    assert "Zbir" in body


# --- creating assignments ---


def test_create_assignment_stores_a_valid_closed_assignment(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(reference_solution="print(int(input()) + int(input()))"),
    )

    assert response.status_code == 303
    row = db.execute(
        "SELECT title, open, test_file, reference_solution, time_limit_ms FROM assignments"
    ).fetchone()
    assert row is not None
    title, is_open, test_file, reference, time_limit_ms = row
    assert (title, is_open, time_limit_ms) == ("Zbir dva broja", False, 1000)
    assert reference == "print(int(input()) + int(input()))"
    cases = parse_stdin_test_file(test_file).cases
    assert [(c.name, c.hidden, c.input, c.expected_output) for c in cases] == [
        ("mali brojevi", False, "1\n2\n", "3\n"),
        ("skriveni", True, "-1\n1\n", "0\n"),
    ]


def test_empty_reference_solution_is_stored_as_none(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(reference_solution="  \r\n"),
    )
    row = db.execute("SELECT reference_solution FROM assignments").fetchone()
    assert row == (None,)


def test_add_case_redraws_the_form_and_writes_nothing(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit/resenje",
        assignment_form(action="add_case", step="resenje"),
    )

    body = response.data.decode()
    assert response.status_code == 200
    assert 'name="case_count" value="3"' in body
    assert "mali brojevi" in body  # what was typed is kept
    assert count(db, "assignments") == 1


def test_remove_case_drops_that_row_and_writes_nothing(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit/resenje",
        assignment_form(remove_case="0", step="resenje"),
    )

    body = response.data.decode()
    assert 'name="case_count" value="1"' in body
    assert "mali brojevi" not in body
    assert 'value="skriveni"' in body
    assert count(db, "assignments") == 1


def test_invalid_assignment_shows_every_problem_and_writes_nothing(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(
            title="", time_limit_ms="abc", **{"case-1-name": "mali brojevi"}
        ),
    )

    body = response.data.decode()
    assert response.status_code == 400
    assert "Unesite naslov." in body
    assert "Vremensko ograničenje mora biti" in body
    assert "Ovaj naziv već ima drugi test." in body
    assert count(db, "assignments") == 0


def test_refused_form_has_a_linked_summary_and_marks_the_case(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    body = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit/resenje",
        assignment_form(step="resenje", **{"case-1-name": "mali brojevi"}),
    ).data.decode()

    assert "<title>Greška: Izmena zadatka" in body
    assert "Zadatak nije sačuvan: 1 greška" in body
    assert '<a href="#case-1-name">Test 2, naziv: Ovaj naziv' in body
    assert 'id="case-1-name"' in body and 'id="case-2"' in body
    assert body.count("hr-case--error") == 1  # only the second case is marked


def test_the_default_button_comes_first_and_add_says_nothing_is_saved(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    body = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit/resenje",
        assignment_form(action="add_case", step="resenje"),
    ).data.decode()

    assert 'name="action" value="save" class="hr-sr"' in body
    assert body.index('value="save" class="hr-sr"') < body.index('name="remove_case"')
    assert "Dodat je test 3. Ništa još nije sačuvano." in body


def test_limits_above_the_sandbox_are_refused(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(time_limit_ms="999999", memory_limit_mb="999999"),
    )

    assert response.status_code == 400
    assert count(db, "assignments") == 0


def test_cannot_create_an_assignment_in_another_teachers_class(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    other_class, _ = seed_class_with_student(
        db, seed_other_teacher(db), "THEIRS0001", "s-2"
    )

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{other_class}/assignments/new",
        assignment_form(),
    )

    assert response.status_code == 404
    assert count(db, "assignments") == 0


# --- editing and opening ---


def test_edit_changes_fields_and_cases_while_there_are_no_submissions(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit",
        assignment_form(title="Novi naslov"),
    )

    assert response.status_code == 303
    row = db.execute("SELECT title, test_file FROM assignments").fetchone()
    assert row is not None
    assert row[0] == "Novi naslov"
    assert [c.name for c in parse_stdin_test_file(row[1]).cases] == [
        "mali brojevi",
        "skriveni",
    ]


def test_edit_page_shows_the_stored_cases(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    body = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/edit/resenje"
    ).data.decode()

    assert 'value="visible one"' in body
    assert 'value="SECRET_HIDDEN_CASE"' in body


def test_cases_are_locked_once_there_are_submissions(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    # FR-5b: posted cases are ignored; other fields still change.
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student_id)

    page = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/edit"
    ).data.decode()
    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit",
        assignment_form(title="Novi naslov"),
    )

    assert 'name="case-0-name"' not in page
    assert response.status_code == 303
    row = db.execute("SELECT title, test_file FROM assignments").fetchone()
    assert row == ("Novi naslov", TEST_FILE)


def test_cases_after_submissions_are_edited_in_a_table_with_their_visibility(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    # FR-116 (ticket 176): the tests of an assignment with submissions are not rows to
    # type in but a table to switch on and off, with the warning above it.
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student_id)

    body = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/edit/resenje"
    ).data.decode()

    assert "Zadatak je otvoren i ima 1 predaju" in body
    assert "Stare predaje zadržavaju svoj rezultat" in body
    assert body.count('name="keep-') == 2
    assert "Skriven" in body and "Vidljiv" in body


def test_update_assignment_refuses_a_new_test_file_after_a_submission(
    db: psycopg.Connection,
) -> None:
    # The route checks has_submissions when the page loads; this is the check under the
    # lock, for a submission that arrives while the teacher is editing.
    teacher_id = seed_teacher(db)
    class_id, student_id = seed_class_with_student(db, teacher_id, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student_id)

    saved = update_assignment(
        db,
        assignment_id,
        title="x",
        description="y",
        reference_solution=None,
        time_limit_ms=1000,
        memory_limit_mb=128,
        test_file="cases: []",
        editor_completion=False,
        hints_enabled=True,
        lesson_date=None,
    )
    db.rollback()

    assert saved is None
    row = db.execute("SELECT title, test_file FROM assignments").fetchone()
    assert row == ("Zbir", TEST_FILE)


def test_open_and_close(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/open", {"open": "0"}
    )
    closed = db.execute("SELECT open FROM assignments").fetchone()
    db.commit()
    post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/open", {"open": "1"}
    )
    opened = db.execute("SELECT open FROM assignments").fetchone()

    assert (closed, opened) == ((False,), (True,))


# --- statistics and submissions ---


def test_assignment_page_shows_progress_and_hardest_test_first(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, solver = seed_class_with_student(db, me, "MINE000001", "solver-01")
    assignment_id = seed_assignment(db, class_id)
    struggler = seed_student(db, username="struggler-02")
    enroll(db, struggler, class_id)
    seed_submission(
        db,
        assignment_id,
        solver,
        {"visible one": "failed", "SECRET_HIDDEN_CASE": "passed"},
    )
    seed_submission(
        db,
        assignment_id,
        solver,
        {"visible one": "passed", "SECRET_HIDDEN_CASE": "passed"},
    )
    seed_submission(
        db,
        assignment_id,
        struggler,
        {"visible one": "passed", "SECRET_HIDDEN_CASE": "failed"},
    )

    body = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}").data.decode()

    assert "Rešeno" in body  # the solver solved it on the second attempt
    # Only the unsolved student counts (143): the hidden test fails for her.
    assert body.index("SECRET_HIDDEN_CASE") < body.index("visible one")
    assert "1 od 1 pada" in body and "0 od 1 pada" in body


def test_correct_output_over_memory_is_not_solved_and_is_labelled(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    # FR-43: not solved for progress (FR-24), not passed for the per-test rates (FR-26).
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db,
        assignment_id,
        student_id,
        {"visible one": "passed", "SECRET_HIDDEN_CASE": "correct_mle"},
    )

    progress = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}")
    detail = logged_in_teacher.get(f"/teacher/submission/{submission_id}")

    assert "Rešeno" not in progress.data.decode()
    assert "1/2" in progress.data.decode()
    assert "Tačan ispis, prekoračena memorija" in detail.data.decode()


def test_assignment_page_marks_hidden_tests_and_links_each_last_submission(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    silent = seed_student(db, username="silent-02")
    enroll(db, silent, class_id)
    submission_id = seed_submission(
        db,
        assignment_id,
        student_id,
        {"visible one": "passed", "SECRET_HIDDEN_CASE": "failed"},
    )

    body = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}").data.decode()

    assert "Skriven</span>" in body and "Vidljiv</span>" in body
    assert ", primer" in body
    assert f'href="/teacher/submission/{submission_id}"' in body
    assert "nije predao" in body  # the student with no attempt is listed too


def test_submission_page_shows_code_hidden_names_and_a_rejected_hint(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db,
        assignment_id,
        student_id,
        {"visible one": "passed", "SECRET_HIDDEN_CASE": "failed"},
        code="print('STUDENT_CODE')",
    )
    db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "leak_check_passed, leak_check_reason, attempts) VALUES "
        "(%s, 'REJECTED_HINT_TEXT', 'SECRET_HIDDEN_CASE', 'v2', 'm', FALSE, 'code_block', 1)",
        (submission_id,),
    )
    db.commit()

    body = logged_in_teacher.get(f"/teacher/submission/{submission_id}").data.decode()

    assert "STUDENT_CODE" in body
    assert "SECRET_HIDDEN_CASE" in body
    assert "REJECTED_HINT_TEXT" in body
    assert "Odbijen, učenik ga nije video" in body
    assert "Pravilo: blok koda" in body
    # Never the highlighter: the yellow styles are for a hint the student can read.
    assert "hr-hintlog--rejected" in body
    assert "hr-hintlog--shown" not in body and "hr-tag--hint" not in body


@pytest.mark.parametrize("used_reference", [True, False])
def test_submission_page_marks_a_hint_made_with_the_reference_as_the_experiment(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    used_reference: bool,
) -> None:
    # FR-50: half the hints get the reference at random; the teacher must see why.
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db, assignment_id, student_id, {"visible one": "failed"}
    )
    db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "used_reference_solution, leak_check_passed, attempts) VALUES "
        "(%s, 'A hint.', 'visible one', 'v2', 'm', %s, TRUE, 1)",
        (submission_id, used_reference),
    )
    db.commit()

    body = logged_in_teacher.get(f"/teacher/submission/{submission_id}").data.decode()

    assert ("uz rešenje (eksperiment)</span>" in body) is used_reference
    assert ("rešenje zadatka koje ste uneli" in body) is used_reference
    assert "uz rešenje</span>" not in body


def test_submission_page_lists_attempts_newest_first_with_hint_states(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    first = seed_submission(
        db,
        assignment_id,
        student_id,
        {"visible one": "failed", "SECRET_HIDDEN_CASE": "failed"},
    )
    second = seed_submission(
        db,
        assignment_id,
        student_id,
        {"visible one": "passed", "SECRET_HIDDEN_CASE": "failed"},
    )
    db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "leak_check_passed, leak_check_reason, attempts) VALUES "
        "(%s, 'x', 'visible one', 'v2', 'm', FALSE, 'code_block', 1)",
        (first,),
    )
    db.commit()

    body = logged_in_teacher.get(f"/teacher/submission/{second}").data.decode()

    table = body[body.index("Svi pokušaji") :]
    assert table.index(f"submission/{first}") > 0
    assert "(ova predaja)" in table
    assert "Odbijen" in table and "Nije tražen" in table


def test_unfinished_submission_page_refreshes_and_shows_waiting(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(db, assignment_id, student_id)
    db.execute(
        "UPDATE submissions SET status = 'queued' WHERE id = %s", (submission_id,)
    )
    db.commit()

    body = logged_in_teacher.get(f"/teacher/submission/{submission_id}").data.decode()

    assert 'http-equiv="refresh"' in body
    assert "hr-wait" in body and "Na čekanju" in body


# --- student passwords ---


def stored_hash(db: psycopg.Connection, student_id: int) -> str:
    row = db.execute(
        "SELECT password_hash FROM students WHERE id = %s", (student_id,)
    ).fetchone()
    assert row is not None
    return str(row[0])


def test_reset_password_of_a_student_in_my_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/student/{student_id}/password",
        {"password": NEW_PASSWORD, "confirmation": NEW_PASSWORD, "confirm": "1"},
    )

    assert response.status_code == 200
    assert verify_password(stored_hash(db, student_id), NEW_PASSWORD)
    assert NEW_PASSWORD not in response.data.decode()


@pytest.mark.parametrize(
    ("password", "confirmation"),
    [
        ("short", "short"),
        (NEW_PASSWORD, NEW_PASSWORD + "x"),
        ("bad,comma!", "bad,comma!"),
    ],
)
def test_invalid_new_password_changes_nothing(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    password: str,
    confirmation: str,
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    before = stored_hash(db, student_id)

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/student/{student_id}/password",
        {"password": password, "confirmation": confirmation, "confirm": "1"},
    )

    assert response.status_code == 400
    assert stored_hash(db, student_id) == before


def test_cannot_reset_a_student_who_is_not_in_the_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    # The student exists, but in another teacher's class (D40).
    my_class, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    _, their_student = seed_class_with_student(
        db, seed_other_teacher(db), "THEIRS0001", "s-2"
    )
    before = stored_hash(db, their_student)

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{my_class}/student/{their_student}/password",
        {"password": NEW_PASSWORD, "confirmation": NEW_PASSWORD, "confirm": "1"},
    )

    assert response.status_code == 404
    assert stored_hash(db, their_student) == before


def test_student_can_log_in_with_the_new_password(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", USERNAME)
    post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/student/{student_id}/password",
        {"password": NEW_PASSWORD, "confirmation": NEW_PASSWORD, "confirm": "1"},
    )
    post_form(logged_in_teacher, "/logout")

    assert log_in(logged_in_teacher, USERNAME, PASSWORD).status_code == 401  # old one
    assert log_in(logged_in_teacher, USERNAME, NEW_PASSWORD).status_code == 302


# --- limits and measurements (FR-41, FR-42, FR-43) ---


def measure(
    db: psycopg.Connection,
    submission_id: int,
    *,
    time_limit_ms: int | None = 1000,
    memory_limit_mb: int | None = 64,
    peak_kb: int | None = 8432,
) -> None:
    db.execute(
        "UPDATE submissions SET time_limit_ms = %s, memory_limit_mb = %s WHERE id = %s",
        (time_limit_ms, memory_limit_mb, submission_id),
    )
    db.execute(
        "UPDATE test_results SET peak_memory_kb = %s WHERE submission_id = %s",
        (peak_kb, submission_id),
    )
    db.commit()


def test_assignment_page_states_the_limits(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    body = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/tekst"
    ).data.decode()

    assert "vreme 1000 ms za svaki test posebno" in body
    assert "memorija 128 MB" in body
    assert "računa se samo ono što program sam koristi)." in body


def test_submission_page_shows_the_run_limits_and_every_tests_measurements(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db,
        assignment_id,
        student_id,
        {"visible one": "passed", "SECRET_HIDDEN_CASE": "correct_mle"},
    )
    measure(db, submission_id, memory_limit_mb=8, peak_kb=9421)

    body = logged_in_teacher.get(f"/teacher/submission/{submission_id}").data.decode()

    assert "vreme 1000 ms za svaki test posebno" in body
    assert "memorija 8 MB" in body
    assert body.count("5 ms · 9,2 MB") == 2  # the hidden test too
    assert "iskorišćeno 9,2 MB od 8 MB" in body


def test_submission_without_stored_limits_or_measurements_renders_without_them(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db, assignment_id, student_id, {"visible one": "correct_mle"}
    )

    response = logged_in_teacher.get(f"/teacher/submission/{submission_id}")

    body = response.data.decode()
    assert response.status_code == 200
    assert "data-limits" not in body
    assert "data-memory-used" not in body
    assert "5 ms</span>" in body  # the time the page always showed


def test_limit_edited_after_the_submission_does_not_change_its_page(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db, assignment_id, student_id, {"visible one": "passed"}
    )
    measure(db, submission_id)
    db.execute(
        "UPDATE assignments SET time_limit_ms = 2222, memory_limit_mb = 99 WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    body = logged_in_teacher.get(f"/teacher/submission/{submission_id}").data.decode()

    assert "vreme 1000 ms" in body and "memorija 64 MB" in body
    assert "2222" not in body


def test_form_help_text_names_the_minimum_limits(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)

    body = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/edit/podesavanja"
    ).data.decode()

    assert "500 do 10.000" in body
    assert "8 do 256" in body


def test_limits_below_the_minimum_are_refused_with_a_message(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(time_limit_ms="100", memory_limit_mb="4"),
    )

    body = response.data.decode()
    assert response.status_code == 400
    assert "ne može biti manje od 500 ms" in body
    assert "ne može biti manje od 8 MB" in body
    assert count(db, "assignments") == 0


def test_limits_at_the_minimum_are_accepted(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")

    response = post_form(
        logged_in_teacher,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(time_limit_ms="500", memory_limit_mb="8"),
    )

    assert response.status_code == 303
    assert count(db, "assignments") == 1


def test_old_assignment_below_the_minimum_keeps_its_value_but_cannot_go_lower(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(db, class_id)
    db.execute(
        "UPDATE assignments SET time_limit_ms = 200, memory_limit_mb = 4 WHERE id = %s",
        (assignment_id,),
    )
    db.commit()
    url = f"/teacher/assignment/{assignment_id}/edit"

    unchanged = post_form(
        logged_in_teacher,
        url,
        assignment_form(title="Nov naslov", time_limit_ms="200", memory_limit_mb="4"),
    )
    lower = post_form(
        logged_in_teacher,
        url,
        assignment_form(time_limit_ms="100", memory_limit_mb="4"),
    )

    assert unchanged.status_code == 303
    assert lower.status_code == 400
    assert "ne može biti manje od 500 ms" in lower.data.decode()
    row = db.execute(
        "SELECT time_limit_ms, memory_limit_mb FROM assignments"
    ).fetchone()
    assert row == (200, 4)
