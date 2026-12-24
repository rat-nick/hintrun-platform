"""Step 2 generates, reviews and adds tests; edit mode (FR-116, ticket 176): the page
side of the "tests" action. The action itself is tested in test_assignment_ai_tests_action;
here a run's rows are written by hand."""

import json
from typing import Any

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, post_form

from hintrun.reference_checks import queue_reference_check
from hintrun.test_case_form import CaseRow, to_test_file
from hintrun.testcases import EMPTY_WEB_FILE, parse_stdin_test_file

SOLUTION = "print(input())\n"
EXAMPLE = to_test_file([CaseRow("Primer", False, "1", "1")])
TWO_TESTS = to_test_file(
    [CaseRow("Primer", False, "1", "1"), CaseRow("drugi", True, "2", "2")]
)


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def make_assignment(
    db: psycopg.Connection,
    teacher_id: int,
    *,
    test_file: str = EXAMPLE,
    passes_example: bool = True,
) -> int:
    class_id, _ = seed_class_with_student(db, teacher_id, "GEN0000001", "gen-1")
    assignment_id = seed_assignment(db, class_id, test_file)
    db.execute(
        "UPDATE assignments SET reference_solution = %s, open = FALSE WHERE id = %s",
        (SOLUTION, assignment_id),
    )
    outcome = "passed" if passes_example else "failed"
    queue_reference_check(db, assignment_id)
    db.execute(
        "UPDATE reference_checks SET status = 'done', results = %s "
        "WHERE assignment_id = %s",
        (
            json.dumps(
                [
                    {
                        "name": "Primer",
                        "outcome": outcome,
                        "output": "1",
                        "duration_ms": 5,
                        "hidden": False,
                    }
                ]
            ),
            assignment_id,
        ),
    )
    db.commit()
    return assignment_id


def proposal(name: str, *, ok: bool = True, hidden: bool = True) -> dict[str, Any]:
    return {
        "name": name,
        "why": f"zašto {name}",
        "input": "5\n",
        "status": "ok" if ok else "failed",
        "expected_output": "5\n" if ok else None,
        "hidden": hidden,
        "reason": None if ok else "crash",
        "detail": None if ok else "ValueError: boom",
    }


def make_run(
    db: psycopg.Connection,
    assignment_id: int,
    teacher_id: int,
    *,
    status: str = "done",
    proposals: list[dict[str, Any]] | None = None,
    progress: dict[str, Any] | None = None,
) -> int:
    request = {"count": 6, "visible": 2, "edge_cases": True}
    result = {"proposals": proposals or [], "dropped": {}} if status == "done" else None
    row = db.execute(
        "INSERT INTO assignment_ai_runs (assignment_id, teacher_id, action, request, "
        "status, result, reason, progress, finished_at, cost) "
        "VALUES (%s, %s, 'tests', %s, %s, %s, %s, %s, "
        "CASE WHEN %s IN ('done', 'failed') THEN NOW() END, 0.002) RETURNING id",
        (
            assignment_id,
            teacher_id,
            json.dumps(request),
            status,
            json.dumps(result) if result is not None else None,
            "NoProposalsError" if status == "failed" else None,
            json.dumps(progress) if progress else None,
            status,
        ),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def step_two(client: FlaskClient, assignment_id: int, query: str = "") -> str:
    response = client.get(f"/teacher/assignment/{assignment_id}/edit/resenje{query}")
    return str(response.data.decode())
    return response.data.decode()


def stored_names(db: psycopg.Connection, assignment_id: int) -> list[tuple[str, bool]]:
    row = db.execute(
        "SELECT test_file FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row is not None
    return [(c.name, c.hidden) for c in parse_stdin_test_file(row[0]).cases]


def run_closed(db: psycopg.Connection, run_id: int) -> bool:
    row = db.execute(
        "SELECT closed_at IS NOT NULL FROM assignment_ai_runs WHERE id = %s", (run_id,)
    ).fetchone()
    assert row is not None
    return bool(row[0])


def url(assignment_id: int, tail: str) -> str:
    return f"/teacher/assignment/{assignment_id}/tests-ai/{tail}"


# --- the card ------------------------------------------------------------------------


def test_the_card_offers_the_counts_config_has_and_is_enabled_once_the_example_passes(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)

    body = step_two(logged_in_teacher, assignment_id)

    assert "Generiši testove" in body
    assert '<option value="12"' in body and '<option value="4"' in body
    assert "granične slučajeve" in body
    assert "Preostalo za ovaj zadatak: 0,050 USD" in body
    assert "Budžet za ovaj zadatak je potrošen" not in body
    generate = body.split(f'formaction="{url(assignment_id, "generate")}"')[1]
    assert "disabled" not in generate.split(">")[0]


def test_the_card_is_disabled_with_the_reason_until_the_solution_passes_the_example(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me, passes_example=False)

    body = step_two(logged_in_teacher, assignment_id)

    assert "Rešenje mora da prođe primer iz teksta." in body
    generate = body.split(f'formaction="{url(assignment_id, "generate")}"')[1]
    assert "disabled" in generate.split(">")[0]
    response = post_form(
        logged_in_teacher,
        url(assignment_id, "generate"),
        {"count": "6", "visible": "2"},
    )
    assert response.status_code == 303
    count = db.execute("SELECT count(*) FROM assignment_ai_runs").fetchone()
    assert count == (0,)


def test_the_card_is_absent_for_a_web_assignment(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    class_id, _ = seed_class_with_student(db, me, "GEN0000002", "gen-2")
    web_file = EMPTY_WEB_FILE
    assignment_id = seed_assignment(db, class_id, web_file)

    page = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}/edit/resenje")
    post = post_form(
        logged_in_teacher,
        url(assignment_id, "generate"),
        {"count": "6", "visible": "2"},
    )

    assert "Generiši testove" not in page.data.decode()
    assert post.status_code == 404


def test_a_count_the_card_does_not_offer_is_refused(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)

    response = post_form(
        logged_in_teacher,
        url(assignment_id, "generate"),
        {"count": "7", "visible": "2"},
    )

    assert response.status_code == 400


# --- queueing --------------------------------------------------------------------------


def test_generate_queues_a_run_from_the_stored_assignment_and_closes_old_proposals(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    old = make_run(db, assignment_id, me, proposals=[proposal("stari")])

    response = post_form(
        logged_in_teacher,
        url(assignment_id, "generate"),
        {"count": "6", "visible": "2", "edge_cases": "1"},
    )

    assert response.status_code == 303
    row = db.execute(
        "SELECT status, request FROM assignment_ai_runs WHERE id <> %s", (old,)
    ).fetchone()
    assert row is not None and row[0] == "queued"
    request = row[1]
    assert request["count"] == 6 and request["visible"] == 2
    assert request["edge_cases"] is True
    assert request["reference_solution"] == SOLUTION
    assert [t["name"] for t in request["existing"]] == ["Primer"]
    assert run_closed(db, old)


def test_a_run_that_is_waiting_shows_the_stage_list_and_polls(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    make_run(
        db,
        assignment_id,
        me,
        status="running",
        progress={"stage": "running", "current": 5, "total": 8},
    )

    body = step_two(logged_in_teacher, assignment_id)
    panel = logged_in_teacher.get(url(assignment_id, "panel"))

    assert "Pravim predloge testova" in body
    assert "AI je predložio 8 ulaza" in body
    assert "Pokrećem Vaše rešenje na ulazima: 5 od 8" in body
    assert f'hx-get="{url(assignment_id, "panel")}"' in body
    assert "prolazi primer iz teksta" in body and "Prikaži i izmeni" in body
    assert 'name="reference_solution"' in body  # still posted, only folded away
    assert panel.status_code == 200 and "hx-get" in panel.data.decode()


def test_the_poll_tells_the_page_to_reload_when_the_run_ended(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    make_run(db, assignment_id, me, proposals=[proposal("jedan")])

    panel = logged_in_teacher.get(url(assignment_id, "panel"))

    assert panel.headers.get("HX-Refresh") == "true"


def test_a_failed_run_says_so_in_one_line_with_try_again(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    make_run(db, assignment_id, me, status="failed")

    body = step_two(logged_in_teacher, assignment_id)

    assert "Predlozi testova nisu napravljeni." in body
    assert "AI nije predložio nijedan upotrebljiv ulaz." in body
    assert "Pokušaj ponovo" in body


# --- the review table --------------------------------------------------------------------


def test_the_review_table_has_a_row_per_proposal_and_a_failed_one_cannot_be_checked(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    run_id = make_run(
        db,
        assignment_id,
        me,
        proposals=[
            proposal("jedan", hidden=False),
            proposal("dva"),
            proposal("tri", ok=False),
        ],
    )

    body = step_two(logged_in_teacher, assignment_id)

    assert "Pregled predloga: 3 testa" in body
    assert 'name="pick" value="0"' in body and 'name="pick" value="2"' in body
    failed_box = body.split('name="pick" value="2"')[1].split(">")[0]
    assert "disabled" in failed_box and "checked" not in failed_box
    ok_box = body.split('name="pick" value="0"')[1].split(">")[0]
    assert "checked" in ok_box
    assert "Vaše rešenje je palo" in body and "ValueError: boom" in body
    assert "Dodaj 2 izabrana testa" in body
    assert "2 izabrano · 1 vidljiv · predlog je koštao 0,002 USD" in body
    for label in ("Predloži još", "Odbaci predloge"):
        assert label in body
    assert url(assignment_id, f"{run_id}/add") in body


def test_adding_appends_the_chosen_tests_closes_the_run_and_queues_the_check(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    run_id = make_run(
        db,
        assignment_id,
        me,
        proposals=[proposal("jedan"), proposal("dva"), proposal("tri")],
    )
    db.execute("DELETE FROM reference_checks")
    db.commit()

    response = post_form(
        logged_in_teacher,
        url(assignment_id, f"{run_id}/add"),
        {
            "pick": ["0", "2"],
            "input-0": "7",
            "expected-0": "7",
            "visible-0": "1",
            "input-2": "5",
            "expected-2": "5",
        },
    )

    assert response.status_code == 303
    assert stored_names(db, assignment_id) == [
        ("Primer", False),
        ("jedan", False),
        ("tri", True),
    ]
    stored = db.execute("SELECT test_file FROM assignments").fetchone()
    assert stored is not None
    case = parse_stdin_test_file(stored[0]).cases[1]
    assert case.input == "7\n" and case.expected_output == "7\n"
    assert run_closed(db, run_id)
    queued = db.execute(
        "SELECT status FROM reference_checks WHERE assignment_id = %s", (assignment_id,)
    ).fetchone()
    assert queued == ("queued",)
    kept = db.execute(
        "SELECT step, action, run_id, before ->> 'test_file', after ->> 'test_file' "
        "FROM assignment_changes WHERE assignment_id = %s",
        (assignment_id,),
    ).fetchall()
    assert kept == [("resenje", "tests_added", run_id, EXAMPLE, stored[0])]
    after = step_two(logged_in_teacher, assignment_id, "?ai=added-2")
    assert "Dodato: 2 testa." in after
    assert "Pregled predloga" not in after


def test_a_failed_proposal_posted_by_hand_is_refused_and_nothing_is_added(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    run_id = make_run(
        db, assignment_id, me, proposals=[proposal("jedan"), proposal("pao", ok=False)]
    )

    response = post_form(
        logged_in_teacher,
        url(assignment_id, f"{run_id}/add"),
        {"pick": ["0", "1"], "expected-1": "1"},
    )

    assert response.status_code == 400
    assert stored_names(db, assignment_id) == [("Primer", False)]
    assert not run_closed(db, run_id)


def test_nothing_chosen_adds_nothing_and_a_name_that_repeats_is_refused(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    run_id = make_run(
        db, assignment_id, me, proposals=[proposal("Primer"), proposal("drugi")]
    )

    none = post_form(logged_in_teacher, url(assignment_id, f"{run_id}/add"), {})
    repeated = post_form(
        logged_in_teacher, url(assignment_id, f"{run_id}/add"), {"pick": ["0"]}
    )

    assert none.headers["Location"].endswith("?ai=add-nothing_picked")
    assert repeated.headers["Location"].endswith("?ai=add-invalid")
    assert stored_names(db, assignment_id) == [("Primer", False)]
    assert not run_closed(db, run_id)


def test_discarding_closes_the_proposals_and_changes_no_test(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    run_id = make_run(db, assignment_id, me, proposals=[proposal("jedan")])

    response = post_form(logged_in_teacher, url(assignment_id, f"{run_id}/dismiss"), {})

    assert response.status_code == 303
    assert run_closed(db, run_id)
    assert stored_names(db, assignment_id) == [("Primer", False)]
    again = post_form(logged_in_teacher, url(assignment_id, f"{run_id}/dismiss"), {})
    assert again.status_code == 404


def test_a_run_of_another_teachers_assignment_is_not_found(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    mine = make_assignment(db, me)
    other_teacher = db.execute(
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES ('x@example.com', 'X', 'x') RETURNING id"
    ).fetchone()
    assert other_teacher is not None
    class_id, _ = seed_class_with_student(db, other_teacher[0], "GEN0000009", "gen-9")
    theirs = seed_assignment(db, class_id, EXAMPLE)
    run_id = make_run(db, theirs, other_teacher[0], proposals=[proposal("jedan")])

    response = post_form(logged_in_teacher, url(mine, f"{run_id}/add"), {"pick": "0"})
    foreign = post_form(logged_in_teacher, url(theirs, f"{run_id}/add"), {"pick": "0"})

    assert response.status_code == 404 and foreign.status_code == 404


def test_next_does_not_wipe_the_tests_when_the_page_showed_no_editor(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    # Regression: a page that shows proposals instead of the rows posts no tests, and
    # that is "keep what is stored", not "no tests".
    assignment_id = make_assignment(db, me, test_file=TWO_TESTS)
    make_run(db, assignment_id, me, status="running")

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit/resenje",
        {
            "step": "resenje",
            "go": "podesavanja",
            "reference_solution": SOLUTION,
            "reference_language": "python",
        },
    )

    assert response.status_code == 303
    assert stored_names(db, assignment_id) == [("Primer", False), ("drugi", True)]


# --- budget ------------------------------------------------------------------------------


def test_at_the_assignments_budget_the_buttons_are_disabled_with_the_reason(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    run_id = make_run(db, assignment_id, me, proposals=[proposal("jedan")])
    db.execute("UPDATE assignment_ai_runs SET cost = 0.05 WHERE id = %s", (run_id,))
    db.commit()

    body = step_two(logged_in_teacher, assignment_id)

    assert "Budžet za ovaj zadatak je potrošen" in body
    more = body.split(f'formaction="{url(assignment_id, "generate")}"')[1]
    assert "disabled" in more.split(">")[0]
    response = post_form(
        logged_in_teacher,
        url(assignment_id, "generate"),
        {"count": "6", "visible": "2"},
    )
    assert response.headers["Location"].endswith("?ai=blocked-assignment_budget")


# --- edit mode ------------------------------------------------------------------------------


def test_an_assignment_with_submissions_shows_its_tests_in_the_edit_table(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me, test_file=TWO_TESTS)
    student = db.execute("SELECT id FROM students").fetchone()
    assert student is not None
    seed_submission(
        db, assignment_id, student[0], {"Primer": "passed", "drugi": "passed"}
    )

    body = step_two(logged_in_teacher, assignment_id)

    assert "Zadatak ima 1 predaju" in body
    assert "Izmena testova važi za nove predaje" in body
    assert "Testovi: 2, od toga 1 vidljiv" in body
    assert 'name="keep-0"' in body and 'name="keep-1"' in body
    for label in ("Sačuvaj testove", "Predloži nove testove"):
        assert label in body
    assert 'name="case-0-name"' not in body


def test_saving_the_edit_table_switches_a_test_off_and_keeps_old_results(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me, test_file=TWO_TESTS)
    student = db.execute("SELECT id FROM students").fetchone()
    assert student is not None
    seed_submission(
        db, assignment_id, student[0], {"Primer": "passed", "drugi": "passed"}
    )
    db.execute("DELETE FROM reference_checks")
    db.commit()

    response = post_form(
        logged_in_teacher,
        url(assignment_id, "save"),
        {"name-0": "Primer", "keep-0": "1", "name-1": "drugi"},
    )

    assert response.status_code == 303
    assert stored_names(db, assignment_id) == [("Primer", True)]
    results = db.execute("SELECT count(*) FROM test_results").fetchone()
    assert results == (2,)
    queued = db.execute("SELECT status FROM reference_checks").fetchone()
    assert queued == ("queued",)


def test_saving_with_every_test_off_or_a_stale_list_changes_nothing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me, test_file=TWO_TESTS)
    student = db.execute("SELECT id FROM students").fetchone()
    assert student is not None
    seed_submission(db, assignment_id, student[0], {"Primer": "passed"})

    all_off = post_form(
        logged_in_teacher,
        url(assignment_id, "save"),
        {"name-0": "Primer", "name-1": "drugi"},
    )
    stale = post_form(
        logged_in_teacher,
        url(assignment_id, "save"),
        {"name-0": "Primer", "keep-0": "1"},
    )

    assert all_off.headers["Location"].endswith("?ai=save-invalid")
    assert stale.headers["Location"].endswith("?ai=save-invalid")
    assert stored_names(db, assignment_id) == [("Primer", False), ("drugi", True)]


def test_generated_tests_can_be_added_after_submissions_and_the_old_results_stay(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    assignment_id = make_assignment(db, me)
    student = db.execute("SELECT id FROM students").fetchone()
    assert student is not None
    seed_submission(db, assignment_id, student[0], {"Primer": "passed"})
    run_id = make_run(db, assignment_id, me, proposals=[proposal("novi")])

    response = post_form(
        logged_in_teacher, url(assignment_id, f"{run_id}/add"), {"pick": "0"}
    )

    assert response.status_code == 303
    assert stored_names(db, assignment_id) == [("Primer", False), ("novi", True)]
    results = db.execute("SELECT count(*) FROM test_results").fetchone()
    assert results == (1,)
