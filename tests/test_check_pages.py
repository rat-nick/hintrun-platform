"""The form's two checks, "Proveri jasnoću teksta" (step 1) and "Proveri moje rešenje"
(step 2) (FR-117, ticket 180): the page side of the "clarity" and "own_check" actions,
which are tested in test_assignment_ai_clarity_action and
test_assignment_ai_own_check_action. A run's rows are written by hand here."""

import json
import re
from typing import Any

import psycopg
from flask.testing import FlaskClient
from staff_helpers import seed_assignment, seed_class_with_student, teacher_id_of
from test_tests_generation_pages import (
    EXAMPLE,
    SOLUTION,
    make_assignment,
    run_closed,
    step_two,
)
from web_helpers import EMAIL, post_form

from hintrun.assignment_ai.checks import insert_addition

TEXT = "Prvi pasus.\n\nUlaz: broj n.\n\nIzlaz: zbir."


def step_one(client: FlaskClient, assignment_id: int, query: str = "") -> str:
    response = client.get(f"/teacher/assignment/{assignment_id}/edit/tekst{query}")
    return str(response.data.decode())


def me_of(db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def make_text_assignment(db: psycopg.Connection, teacher_id: int, text: str) -> int:
    assignment_id = make_assignment(db, teacher_id)
    db.execute(
        "UPDATE assignments SET description = %s WHERE id = %s", (text, assignment_id)
    )
    db.commit()
    return assignment_id


def entry(title: str, addition: str, *, after: str | None = None) -> dict[str, Any]:
    insert_at = None if after is None else TEXT.index(after) + len(after)
    return {
        "title": title,
        "why": f"zašto {title}",
        "field": "tekst",
        "addition": addition,
        "after": after,
        "insert_at": insert_at,
    }


def make_run(
    db: psycopg.Connection,
    assignment_id: int,
    teacher_id: int,
    action: str,
    *,
    status: str = "done",
    result: dict[str, Any] | None = None,
    request: dict[str, Any] | None = None,
) -> int:
    row = db.execute(
        "INSERT INTO assignment_ai_runs (assignment_id, teacher_id, action, request, "
        "status, result, reason, finished_at, cost) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, "
        "CASE WHEN %s IN ('done', 'failed') THEN NOW() END, 0.001) RETURNING id",
        (
            assignment_id,
            teacher_id,
            action,
            json.dumps(request or {"description": TEXT}),
            status,
            json.dumps(result) if result is not None else None,
            "UnreadableAnswerError" if status == "failed" else None,
            status,
        ),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def description_of(db: psycopg.Connection, assignment_id: int) -> str:
    row = db.execute(
        "SELECT description FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row is not None
    return str(row[0])


def comparison(differing: int, *, compared: int = 10) -> dict[str, Any]:
    differs = differing > 0
    return {
        "inputs": compared,
        "compared": compared,
        "agreed": compared - differing,
        "differing": differing,
        "unsettled": 0,
        "cases": [
            {
                "input": "3\n-2\n5\n1",
                "teacher_output": "6",
                "teacher_reason": None,
                "second_output": "4",
            }
        ]
        if differs
        else [],
        "dropped": {},
        "cause": "Vaše rešenje preskače negativne brojeve." if differs else None,
        "line": 2 if differs else None,
        "addition": "Brojevi mogu biti negativni." if differs else None,
        "addition_label": "negativni brojevi" if differs else None,
        "after": "Ulaz: broj n." if differs else None,
        "insert_at": TEXT.index("Ulaz: broj n.") + len("Ulaz: broj n.")
        if differs
        else None,
    }


# --- inserting an addition ------------------------------------------------------------


def test_an_addition_goes_after_its_paragraph_and_nothing_else_changes() -> None:
    at = TEXT.index("Ulaz: broj n.") + len("Ulaz: broj n.")
    result = insert_addition(
        TEXT, "Novo.", insert_at=at, after="Ulaz: broj n.", checked_text=TEXT
    )
    assert result == "Prvi pasus.\n\nUlaz: broj n.\n\nNovo.\n\nIzlaz: zbir."


def test_an_addition_without_a_place_goes_at_the_end() -> None:
    assert (
        insert_addition(TEXT, "Novo.", insert_at=None, after=None, checked_text=TEXT)
        == TEXT + "\n\nNovo."
    )
    assert (
        insert_addition("A\n", "Novo.", insert_at=None, after=None, checked_text="A\n")
        == "A\n\nNovo."
    )
    assert (
        insert_addition("", "Novo.", insert_at=None, after=None, checked_text="")
        == "Novo."
    )


def test_after_the_text_changed_the_paragraph_is_found_again_from_its_words() -> None:
    at = TEXT.index("Ulaz: broj n.") + len("Ulaz: broj n.")
    edited = "Uvod koji je dodat.\n\n" + TEXT
    result = insert_addition(
        edited, "Novo.", insert_at=at, after="Ulaz: broj n.", checked_text=TEXT
    )
    assert result == (
        "Uvod koji je dodat.\n\nPrvi pasus.\n\nUlaz: broj n.\n\nNovo.\n\nIzlaz: zbir."
    )
    # Words that are gone: the end.
    assert insert_addition(
        "Drugo.", "Novo.", insert_at=at, after="Ulaz: broj n.", checked_text=TEXT
    ) == ("Drugo.\n\nNovo.")


# --- step 1: Proveri jasnoću teksta ---------------------------------------------------


def test_step_one_has_the_button_with_its_hint(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), TEXT)

    page = step_one(logged_in_teacher, assignment_id)

    assert "Proveri jasnoću teksta" in page
    assert "Traži mesta gde tekst dozvoljava dva čitanja · oko 0,001 USD" in page
    assert "Jasnoća teksta" not in page.replace("Proveri jasnoću teksta", "")


def test_the_button_is_disabled_without_a_text(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), "")

    page = step_one(logged_in_teacher, assignment_id)

    assert "Prvo napišite tekst zadatka." in page
    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/clarity/run", {}
    )
    assert response.status_code == 303
    assert db.execute("SELECT count(*) FROM assignment_ai_runs").fetchone() == (0,)


def test_the_check_is_queued_from_the_stored_title_and_text_only(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), TEXT)

    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/clarity/run", {}
    )

    assert response.status_code == 303
    row = db.execute(
        "SELECT action, status, request FROM assignment_ai_runs"
    ).fetchone()
    assert row is not None and row[:2] == ("clarity", "queued")
    assert set(row[2]) == {"title", "description", "kind", "language"}
    assert row[2]["description"] == TEXT
    assert SOLUTION not in json.dumps(row[2])
    assert "AI čita tekst zadatka" in step_one(logged_in_teacher, assignment_id)


def test_the_poll_reloads_the_page_when_the_run_has_ended(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, TEXT)
    make_run(db, assignment_id, me, "clarity", status="running")
    url = f"/teacher/assignment/{assignment_id}/clarity/panel"

    assert "hx-get" in logged_in_teacher.get(url).data.decode()

    db.execute("UPDATE assignment_ai_runs SET status = 'done', result = '{}'")
    db.commit()
    assert logged_in_teacher.get(url).headers.get("HX-Refresh") == "true"


def test_the_result_lists_each_entry_with_its_three_buttons(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, TEXT)
    make_run(
        db,
        assignment_id,
        me,
        "clarity",
        result={
            "entries": [
                entry("Granice", "Važi n do 1000."),
                entry("Raspored", "Svaki broj je u svom redu.", after="Ulaz: broj n."),
            ]
        },
    )

    page = step_one(logged_in_teacher, assignment_id)

    assert "Jasnoća teksta: 2 mesta za dopunu" in page
    assert "Granice" in page and "zašto Granice" in page
    assert "Važi n do 1000." in page and "kraj teksta" in page
    assert "AI predlog" in page
    assert page.count("Dodaj u tekst") == 2
    assert page.count("Izmeni pa dodaj") == 2 and page.count("Zanemari") == 2
    assert "provereno pre" in page and "Proveri ponovo" in page and "0,001 USD" in page


def test_a_run_with_no_entries_says_so_in_one_line(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, TEXT)
    make_run(db, assignment_id, me, "clarity", result={"entries": []})

    page = step_one(logged_in_teacher, assignment_id)

    assert "Nije nađeno nijedno mesto" in page
    assert "Dodaj u tekst" not in page


def test_adding_inserts_after_the_paragraph_saves_and_keeps_the_change(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, TEXT)
    run_id = make_run(
        db,
        assignment_id,
        me,
        "clarity",
        result={
            "entries": [
                entry("Granice", "Važi n do 1000."),
                entry("Raspored", "Svaki broj je u svom redu.", after="Ulaz: broj n."),
            ]
        },
    )

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/clarity/{run_id}/1/add",
        {},
    )

    assert response.status_code == 303
    assert description_of(db, assignment_id) == (
        "Prvi pasus.\n\nUlaz: broj n.\n\nSvaki broj je u svom redu.\n\nIzlaz: zbir."
    )
    kept = db.execute(
        "SELECT step, action, run_id, before ->> 'description', after ->> 'description' "
        "FROM assignment_changes"
    ).fetchall()
    assert kept == [
        ("tekst", "clarity_added", run_id, TEXT, description_of(db, assignment_id))
    ]
    assert not run_closed(db, run_id)
    page = step_one(logged_in_teacher, assignment_id, "?ai=check-added-0")
    assert "Granice" in page and "Raspored" not in page
    assert "Jasnoća teksta: 1 mesto za dopunu" in page
    assert "Dopuna teksta: jasnoća" in page


def test_an_edited_addition_goes_in_as_edited(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, TEXT)
    run_id = make_run(
        db, assignment_id, me, "clarity", result={"entries": [entry("G", "Važi n.")]}
    )

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/clarity/{run_id}/0/add",
        {"addition-0": "Važi 1 ≤ n ≤ 1000."},
    )

    assert description_of(db, assignment_id) == TEXT + "\n\nVaži 1 ≤ n ≤ 1000."


def test_the_text_as_typed_is_the_one_the_addition_goes_into(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, TEXT)
    run_id = make_run(
        db, assignment_id, me, "clarity", result={"entries": [entry("G", "Važi n.")]}
    )

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/clarity/{run_id}/0/add",
        {"description": TEXT + " Još nesačuvano."},
    )

    assert description_of(db, assignment_id) == TEXT + " Još nesačuvano.\n\nVaži n."
    change = db.execute("SELECT id FROM assignment_changes").fetchone()
    assert change is not None
    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/ai-changes/{change[0]}/undo",
        {},
    )
    # Poništi takes back the addition only, not the typing that came with the post.
    assert description_of(db, assignment_id) == TEXT + " Još nesačuvano."


def test_ignoring_changes_nothing_in_the_text_and_adding_twice_is_refused(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, TEXT)
    run_id = make_run(
        db, assignment_id, me, "clarity", result={"entries": [entry("G", "Važi n.")]}
    )
    base = f"/teacher/assignment/{assignment_id}/clarity/{run_id}/0"

    assert post_form(logged_in_teacher, f"{base}/ignore", {}).status_code == 303

    assert description_of(db, assignment_id) == TEXT
    assert db.execute("SELECT count(*) FROM assignment_changes").fetchone() == (0,)
    assert post_form(logged_in_teacher, f"{base}/add", {}).status_code == 404
    assert description_of(db, assignment_id) == TEXT


def test_an_addition_that_would_make_the_text_too_long_is_refused(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, "x" * 19990)
    run_id = make_run(
        db,
        assignment_id,
        me,
        "clarity",
        result={"entries": [entry("G", "y" * 100)]},
        request={"description": "x" * 19990},
    )

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/clarity/{run_id}/0/add",
        {},
    )

    assert description_of(db, assignment_id) == "x" * 19990
    assert db.execute("SELECT count(*) FROM assignment_changes").fetchone() == (0,)


def test_another_teachers_assignment_and_a_run_of_another_assignment_are_not_found(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    mine = make_text_assignment(db, me, TEXT)
    run_id = make_run(
        db, mine, me, "clarity", result={"entries": [entry("G", "Važi n.")]}
    )
    stranger = db.execute(
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES ('x@example.com', 'X', 'x') RETURNING id"
    ).fetchone()
    assert stranger is not None
    class_id, _ = seed_class_with_student(db, stranger[0], "GEN0000009", "gen-9")
    theirs = seed_assignment(db, class_id, EXAMPLE)
    db.execute("UPDATE assignments SET description = 'x' WHERE id = %s", (theirs,))
    db.commit()

    foreign = post_form(
        logged_in_teacher, f"/teacher/assignment/{theirs}/clarity/run", {}
    )
    stolen = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{theirs}/clarity/{run_id}/0/add",
        {},
    )

    assert foreign.status_code == 404 and stolen.status_code == 404


# --- step 2: Proveri moje rešenje -----------------------------------------------------


def test_step_two_has_the_button_under_the_example_line(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_assignment(db, me_of(db))

    page = step_two(logged_in_teacher, assignment_id)

    assert "Proveri moje rešenje" in page
    assert (
        "AI piše drugo rešenje samo iz teksta i poredi ga sa Vašim na 10 ulaza "
        "· oko 0,003 USD" in page
    )
    assert page.index("Proveri moje rešenje") > page.index('id="ref"')


def test_the_button_waits_for_the_example_to_pass(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_assignment(db, me_of(db), passes_example=False)

    page = step_two(logged_in_teacher, assignment_id)
    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/own-check/run", {}
    )

    own_check_url = f"/teacher/assignment/{assignment_id}/own-check/run"
    assert re.search(rf'formaction="{own_check_url}"[^>]*disabled', page)
    assert "Rešenje mora da prođe primer iz teksta." in page
    assert response.status_code == 303
    assert db.execute("SELECT count(*) FROM assignment_ai_runs").fetchone() == (0,)


def test_the_check_is_queued_with_the_solution_and_the_text(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_assignment(db, me_of(db))

    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/own-check/run", {}
    )

    assert response.status_code == 303
    row = db.execute(
        "SELECT action, status, request FROM assignment_ai_runs"
    ).fetchone()
    assert row is not None and row[:2] == ("own_check", "queued")
    assert row[2]["reference_solution"] == SOLUTION
    assert "AI piše drugo rešenje i poredi ga sa Vašim" in step_two(
        logged_in_teacher, assignment_id
    )


def test_agreement_is_one_green_line_with_the_compared_count(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_assignment(db, me)
    make_run(db, assignment_id, me, "own_check", result=comparison(0, compared=9))

    page = step_two(logged_in_teacher, assignment_id)

    assert "Drugo rešenje se slaže na svih 9 ulaza" in page
    assert "Ispraviću rešenje" not in page


def test_disagreement_shows_count_cause_table_and_the_two_buttons(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_assignment(db, me)
    result = comparison(3)
    make_run(db, assignment_id, me, "own_check", result=result)

    page = step_two(logged_in_teacher, assignment_id)

    assert "drugo rešenje se ne slaže na 3 od 10 ulaza" in page
    assert "Vaše rešenje preskače negativne brojeve." in page
    assert 'data-error-line="2"' in page and 'id="greska"' in page
    assert "Drugo rešenje" in page and "<pre" in page
    assert "i još 2 ulaza" in page and "provera je koštala 0,001 USD" in page
    assert "Ispraviću rešenje" in page and "Dopuni tekst: negativni brojevi" in page
    # Neither solution can be declared right.
    for button in ("Moje rešenje je tačno", "Drugo rešenje je tačno", "Zanemari"):
        assert button not in page


def test_after_a_disagreement_tests_are_not_generated(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_assignment(db, me)
    make_run(db, assignment_id, me, "own_check", result=comparison(2))

    page = step_two(logged_in_teacher, assignment_id)
    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/tests-ai/generate",
        {"count": "6", "visible": "2", "edge_cases": "1"},
    )

    assert "Drugo rešenje se ne slaže sa Vašim. Ispravite rešenje" in page
    assert 'class="hr-btn hr-btn--primary" disabled' in page
    assert response.status_code == 303
    assert db.execute(
        "SELECT count(*) FROM assignment_ai_runs WHERE action = 'tests'"
    ).fetchone() == (0,)


def test_a_later_run_that_agrees_lets_tests_be_generated_again(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_assignment(db, me)
    make_run(db, assignment_id, me, "own_check", result=comparison(2))
    make_run(db, assignment_id, me, "own_check", result=comparison(0))

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/tests-ai/generate",
        {"count": "6", "visible": "2", "edge_cases": "1"},
    )

    assert response.status_code == 303
    assert db.execute(
        "SELECT count(*) FROM assignment_ai_runs WHERE action = 'tests'"
    ).fetchone() == (1,)


def test_a_failed_run_after_a_disagreement_leaves_the_block(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_assignment(db, me)
    make_run(db, assignment_id, me, "own_check", result=comparison(2))
    make_run(db, assignment_id, me, "own_check", status="failed")

    page = step_two(logged_in_teacher, assignment_id)

    assert "Drugo rešenje se ne slaže sa Vašim. Ispravite rešenje" in page
    assert "Provera nije uspela." in page


def test_dopuni_tekst_adds_the_text_keeps_the_change_and_lifts_the_block(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, TEXT)
    run_id = make_run(db, assignment_id, me, "own_check", result=comparison(2))

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/own-check/{run_id}/add",
        {},
    )

    assert response.status_code == 303
    assert description_of(db, assignment_id) == (
        "Prvi pasus.\n\nUlaz: broj n.\n\nBrojevi mogu biti negativni.\n\nIzlaz: zbir."
    )
    assert db.execute(
        "SELECT step, action, run_id FROM assignment_changes"
    ).fetchall() == [("tekst", "own_check_added", run_id)]
    assert run_closed(db, run_id)
    page = step_two(logged_in_teacher, assignment_id)
    assert "Drugo rešenje se ne slaže sa Vašim" not in page
    assert "Ispraviću rešenje" not in page
    queued = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/tests-ai/generate",
        {"count": "6", "visible": "2", "edge_cases": "1"},
    )
    assert queued.status_code == 303
    assert db.execute(
        "SELECT count(*) FROM assignment_ai_runs WHERE action = 'tests'"
    ).fetchone() == (1,)


def test_undoing_the_addition_brings_the_block_back(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_text_assignment(db, me, TEXT)
    run_id = make_run(db, assignment_id, me, "own_check", result=comparison(2))
    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/own-check/{run_id}/add",
        {},
    )
    change = db.execute("SELECT id FROM assignment_changes").fetchone()
    assert change is not None
    change_id = change[0]

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/ai-changes/{change_id}/undo",
        {},
    )

    assert description_of(db, assignment_id) == TEXT
    assert "Drugo rešenje se ne slaže sa Vašim" in step_two(
        logged_in_teacher, assignment_id
    )
