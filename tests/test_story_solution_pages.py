"""The form's story and solution buttons (FR-119, FR-120, ticket 190): the page side of
the "restory" and "solve" actions, which are tested in test_assignment_ai_restory_action
and test_assignment_ai_solve_action. A run's rows are written by hand here."""

import json
from typing import Any

import psycopg
from flask.testing import FlaskClient
from staff_helpers import seed_assignment, seed_class_with_student
from test_check_pages import (
    description_of,
    make_run,
    make_text_assignment,
    me_of,
    step_one,
)
from test_tests_generation_pages import (
    SOLUTION,
    make_assignment,
    run_closed,
    step_two,
)
from web_helpers import post_form

from hintrun.assignment_ai.restory_action import paragraphs, restoried

STORY_TEXT = "Marko voli žabe.\n\nIspiši broj žaba.\n\nUlaz: broj n."
PLAIN_TEXT = "Ispiši broj žaba.\n\nUlaz: broj n."
OPENING = "Ana voli da broji korake na treningu."
NEW_SOLUTION = "n = int(input())\nprint(n + 1)\n"


def restory_run(
    db: psycopg.Connection,
    assignment_id: int,
    text: str,
    *,
    replaced: int = 1,
    status: str = "done",
) -> int:
    result = restoried(text, paragraphs(text), replaced, OPENING, 1)
    return make_run(
        db,
        assignment_id,
        me_of(db),
        "restory",
        status=status,
        result=result if status == "done" else None,
        request={"title": "T", "description": text, "kind": "stdin", "theme": "sport"},
    )


def solve_result(**changes: Any) -> dict[str, Any]:
    return {
        "code": NEW_SOLUTION,
        "outcome": "passed",
        "input": "1",
        "expected": "1",
        "output": None,
        "detail": None,
        "attempts": 1,
    } | changes


def solve_run(db: psycopg.Connection, assignment_id: int, **changes: Any) -> int:
    return make_run(
        db,
        assignment_id,
        me_of(db),
        "solve",
        result=solve_result(**changes),
        request={"title": "T", "description": "x", "language": "python"},
    )


def change_rows(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute(
        "SELECT step, action, undone_at IS NOT NULL FROM assignment_changes ORDER BY id"
    ).fetchall()


def solution_of(db: psycopg.Connection, assignment_id: int) -> str:
    row = db.execute(
        "SELECT reference_solution FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row is not None
    return str(row[0])


def make_stdin_assignment_with_text(db: psycopg.Connection) -> int:
    assignment_id = make_assignment(db, me_of(db))
    db.execute(
        "UPDATE assignments SET description = %s WHERE id = %s",
        (PLAIN_TEXT, assignment_id),
    )
    db.commit()
    return assignment_id


# --- step 1: the story ----------------------------------------------------------------


def test_the_button_says_pretvori_without_a_story_and_promeni_with_one(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), PLAIN_TEXT)
    page_plain = step_one(logged_in_teacher, assignment_id)
    db.execute("UPDATE assignments SET description = %s", (STORY_TEXT,))
    db.commit()
    page_storied = step_one(logged_in_teacher, assignment_id)

    assert "Pretvori u priču" in page_plain and "Promeni priču" not in page_plain
    assert "Promeni priču" in page_storied
    assert "Piše novi uvod od najviše 4 rečenice · oko 0,002 USD" in page_plain
    assert "preostalo 0,050 USD" in page_plain
    assert 'name="story_theme"' in page_plain
    for idea in ("sport", "muzika", "igrice", "putovanja"):
        assert f'data-theme-idea="{idea}"' in page_plain


def test_the_story_button_is_disabled_without_a_text(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), "  ")

    page = step_one(logged_in_teacher, assignment_id)
    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/restory/run", {}
    )

    assert "Prvo napišite tekst zadatka." in page
    assert response.status_code == 303
    assert db.execute("SELECT count(*) FROM assignment_ai_runs").fetchone() == (0,)


def test_the_story_run_is_queued_from_the_stored_text_and_the_typed_theme_only(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), STORY_TEXT)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/restory/run",
        {"story_theme": "  sport \n  i muzika  "},
    )

    assert response.status_code == 303
    row = db.execute(
        "SELECT action, status, request FROM assignment_ai_runs"
    ).fetchone()
    assert row is not None and row[:2] == ("restory", "queued")
    assert row[2] == {
        "title": row[2]["title"],
        "description": STORY_TEXT,
        "kind": "stdin",
        "theme": "sport i muzika",
    }
    assert "AI piše novi uvod priče" in step_one(logged_in_teacher, assignment_id)


def test_the_poll_reloads_the_page_when_the_story_run_has_ended(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), STORY_TEXT)
    restory_run(db, assignment_id, STORY_TEXT, status="running")
    url = f"/teacher/assignment/{assignment_id}/restory/panel"

    assert "hx-get" in logged_in_teacher.get(url).data.decode()

    db.execute("UPDATE assignment_ai_runs SET status = 'done', result = '{}'")
    db.commit()
    assert logged_in_teacher.get(url).headers.get("HX-Refresh") == "true"


def test_the_result_shows_the_struck_paragraph_the_opening_and_the_locked_rest(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), STORY_TEXT)
    restory_run(db, assignment_id, STORY_TEXT)

    page = step_one(logged_in_teacher, assignment_id)

    assert '<p class="hr-story__old">Marko voli žabe.</p>' in page
    assert OPENING in page
    assert "Ispiši broj žaba." in page.split("Ostaje isto, od ovog mesta")[1]
    assert "najviše 4 rečenice" in page.lower() or "Najviše 4 rečenice" in page
    for label in ("Prihvati priču", "Druga priča", "Zanemari"):
        assert label in page
    # The next run asks for the same theme again.
    assert 'name="story_theme" value="sport"' in page


def test_accepting_saves_the_text_keeps_the_change_and_undo_brings_the_old_one_back(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), STORY_TEXT)
    run_id = restory_run(db, assignment_id, STORY_TEXT)
    accept = f"/teacher/assignment/{assignment_id}/restory/{run_id}/accept"

    response = post_form(logged_in_teacher, accept, {"description": STORY_TEXT})

    assert response.status_code == 303
    assert description_of(db, assignment_id) == (
        OPENING + "\n\nIspiši broj žaba.\n\nUlaz: broj n."
    )
    assert change_rows(db) == [("tekst", "restory_accepted", False)]
    assert run_closed(db, run_id)
    change = db.execute("SELECT id FROM assignment_changes").fetchone()
    assert change is not None
    page = step_one(logged_in_teacher, assignment_id, f"?ai=story-accepted-{change[0]}")
    assert "Priča je upisana u tekst" in page and "Nova priča" in page

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/ai-changes/{change[0]}/undo",
        {},
    )

    assert description_of(db, assignment_id) == STORY_TEXT
    assert change_rows(db) == [("tekst", "restory_accepted", True)]


def test_accepting_after_the_text_changed_says_so_and_changes_nothing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), STORY_TEXT)
    run_id = restory_run(db, assignment_id, STORY_TEXT)
    db.execute(
        "UPDATE assignments SET description = %s WHERE id = %s",
        (STORY_TEXT + " Nešto novo.", assignment_id),
    )
    db.commit()

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/restory/{run_id}/accept",
        {},
    )

    assert response.headers["Location"].endswith("?ai=story-stale")
    assert description_of(db, assignment_id).endswith("Nešto novo.")
    assert change_rows(db) == []
    page = step_one(logged_in_teacher, assignment_id, "?ai=story-stale")
    assert "Tekst je izmenjen posle ovog predloga" in page
    assert "Prihvati priču" not in page and "Druga priča" in page


def test_typing_not_yet_saved_is_not_overwritten_by_an_accepted_story(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), STORY_TEXT)
    run_id = restory_run(db, assignment_id, STORY_TEXT)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/restory/{run_id}/accept",
        {"description": STORY_TEXT + " Još kucam."},
    )

    assert response.headers["Location"].endswith("?ai=story-stale")
    assert description_of(db, assignment_id) == STORY_TEXT


def test_browser_line_breaks_do_not_make_the_text_look_changed(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), STORY_TEXT)
    run_id = restory_run(db, assignment_id, STORY_TEXT)

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/restory/{run_id}/accept",
        {"description": STORY_TEXT.replace("\n", "\r\n")},
    )

    assert description_of(db, assignment_id).startswith(OPENING)


def test_ignoring_a_story_changes_nothing_and_a_second_run_closes_the_first(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_text_assignment(db, me_of(db), STORY_TEXT)
    first = restory_run(db, assignment_id, STORY_TEXT)
    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/restory/{first}/ignore",
        {},
    )
    assert run_closed(db, first)
    assert description_of(db, assignment_id) == STORY_TEXT
    assert change_rows(db) == []
    second = restory_run(db, assignment_id, STORY_TEXT)

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/restory/run",
        {"story_theme": "igrice"},
    )

    assert run_closed(db, second)
    assert db.execute(
        "SELECT count(*) FROM assignment_ai_runs WHERE status = 'queued'"
    ).fetchone() == (1,)


def test_another_teachers_story_run_is_not_found(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    mine = make_text_assignment(db, me, STORY_TEXT)
    run_id = restory_run(db, mine, STORY_TEXT)
    stranger = db.execute(
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES ('y@example.com', 'Y', 'y') RETURNING id"
    ).fetchone()
    assert stranger is not None
    class_id, _ = seed_class_with_student(db, stranger[0], "GEN0000008", "gen-8")
    theirs = seed_assignment(db, class_id, "")
    db.commit()

    foreign = post_form(
        logged_in_teacher, f"/teacher/assignment/{theirs}/restory/run", {}
    )
    stolen = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{theirs}/restory/{run_id}/accept",
        {},
    )

    assert foreign.status_code == 404 and stolen.status_code == 404


# --- step 2: the solution -------------------------------------------------------------


def test_step_two_has_the_solve_button_with_its_hint(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_stdin_assignment_with_text(db)

    page = step_two(logged_in_teacher, assignment_id)

    assert "Generiši rešenje" in page
    assert (
        "AI piše jedno rešenje iz teksta i pokreće ga na primeru · oko 0,004 USD"
        in page
    )
    assert "preostalo 0,050 USD" in page


def test_the_solve_button_is_disabled_without_a_text(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_assignment(db, me_of(db))
    db.execute("UPDATE assignments SET description = ' '")
    db.commit()

    page = step_two(logged_in_teacher, assignment_id)
    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/solve/run", {}
    )

    assert "Prvo napišite tekst zadatka." in page
    assert response.status_code == 303
    assert db.execute("SELECT count(*) FROM assignment_ai_runs").fetchone() == (0,)


def test_the_solve_run_is_queued_with_the_text_the_limits_and_the_example_only(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_stdin_assignment_with_text(db)

    response = post_form(
        logged_in_teacher, f"/teacher/assignment/{assignment_id}/solve/run", {}
    )

    assert response.status_code == 303
    row = db.execute(
        "SELECT action, status, request FROM assignment_ai_runs"
    ).fetchone()
    assert row is not None and row[:2] == ("solve", "queued")
    assert set(row[2]) == {
        "title",
        "description",
        "language",
        "time_limit_ms",
        "memory_limit_mb",
        "example",
    }
    assert row[2]["description"] == PLAIN_TEXT
    assert row[2]["example"] == {"input": "1\n", "output": "1\n"}
    assert SOLUTION not in json.dumps(row[2])
    assert "AI piše rešenje i pokreće ga na primeru" in step_two(
        logged_in_teacher, assignment_id
    )


def test_the_solve_result_shows_the_code_the_outcome_and_three_buttons(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_stdin_assignment_with_text(db)
    solve_run(db, assignment_id)

    page = step_two(logged_in_teacher, assignment_id)

    assert "Rešenje prolazi primer iz teksta." in page
    assert "print(n + 1)" in page
    for label in ("Prihvati rešenje", "Napravi ponovo", "Zanemari"):
        assert label in page
    assert "pitamo Vas pre toga" in page


def test_a_wrong_result_shows_the_expected_and_the_printed_output(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_stdin_assignment_with_text(db)
    solve_run(db, assignment_id, outcome="wrong", output="7", expected="2")

    page = step_two(logged_in_teacher, assignment_id)

    assert "ne daje očekivani izlaz" in page
    assert "Očekivano" in page and "Ispisano" in page


def test_accepting_over_a_solution_asks_first_then_replaces_as_one_change(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_stdin_assignment_with_text(db)
    run_id = solve_run(db, assignment_id)
    accept = f"/teacher/assignment/{assignment_id}/solve/{run_id}/accept"

    asked = post_form(logged_in_teacher, accept, {})

    assert asked.status_code == 200
    assert "Zameniti rešenje?" in asked.data.decode()
    assert solution_of(db, assignment_id) == SOLUTION
    assert change_rows(db) == []

    done = post_form(logged_in_teacher, accept, {"confirm": "1"})

    assert done.status_code == 303
    assert solution_of(db, assignment_id) == NEW_SOLUTION
    assert change_rows(db) == [("resenje", "solve_accepted", False)]
    assert run_closed(db, run_id)
    queued = db.execute(
        "SELECT status FROM reference_checks WHERE assignment_id = %s",
        (assignment_id,),
    ).fetchone()
    assert queued == ("queued",)


def test_undoing_an_accepted_solution_brings_the_old_one_back_and_checks_it(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_stdin_assignment_with_text(db)
    run_id = solve_run(db, assignment_id)
    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/solve/{run_id}/accept",
        {"confirm": "1"},
    )
    db.execute("DELETE FROM reference_checks")
    db.commit()
    change = db.execute("SELECT id FROM assignment_changes").fetchone()
    assert change is not None

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/ai-changes/{change[0]}/undo",
        {},
    )

    assert solution_of(db, assignment_id) == SOLUTION
    assert change_rows(db) == [("resenje", "solve_accepted", True)]
    assert db.execute(
        "SELECT status FROM reference_checks WHERE assignment_id = %s",
        (assignment_id,),
    ).fetchone() == ("queued",)


def test_accepting_with_no_solution_there_does_not_ask(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_stdin_assignment_with_text(db)
    db.execute(
        "UPDATE assignments SET reference_solution = '' WHERE id = %s", (assignment_id,)
    )
    db.commit()
    run_id = solve_run(db, assignment_id, outcome="no_example")

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/solve/{run_id}/accept",
        {},
    )

    assert response.status_code == 303
    assert solution_of(db, assignment_id) == NEW_SOLUTION


def test_ignoring_a_solution_changes_nothing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = make_stdin_assignment_with_text(db)
    run_id = solve_run(db, assignment_id)

    post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/solve/{run_id}/ignore",
        {},
    )

    assert run_closed(db, run_id)
    assert solution_of(db, assignment_id) == SOLUTION
    assert change_rows(db) == []
    assert "Prihvati rešenje" not in step_two(logged_in_teacher, assignment_id)
