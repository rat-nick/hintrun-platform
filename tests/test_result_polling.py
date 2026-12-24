"""The results page polls with htmx and reloads only when the state token moves
(ticket 022)."""

import psycopg
import pytest
from flask.testing import FlaskClient
from test_student_pages import (
    _ask,
    _failed_result_page,
    _join,
    _seed_assignment,
    _seed_hint,
    _seed_result,
    _seed_submission,
)
from web_helpers import EMAIL, PASSWORD, post_form, seed_student


@pytest.fixture
def enrolled(logged_in_student: FlaskClient, valid_class_code: str) -> FlaskClient:
    _join(logged_in_student, valid_class_code)
    return logged_in_student


def _poll(
    client: FlaskClient, submission_id: int, shown: str | None
) -> tuple[int, str]:
    url = f"/results/{submission_id}/poll"
    if shown is not None:
        url += f"?shown={shown}"
    response = client.get(url)
    return response.status_code, response.headers.get("HX-Refresh", "")


def _unchanged(client: FlaskClient, submission_id: int, shown: str) -> None:
    response = client.get(f"/results/{submission_id}/poll?shown={shown}")
    assert response.status_code == 204
    assert response.data == b""
    assert "HX-Refresh" not in response.headers


def _changed(client: FlaskClient, submission_id: int, shown: str) -> None:
    response = client.get(f"/results/{submission_id}/poll?shown={shown}")
    assert response.status_code == 200
    assert response.headers["HX-Refresh"] == "true"
    assert response.data == b""


def _swapped(client: FlaskClient, submission_id: int, shown: str) -> str:
    """Only the hint changed (ticket 121): fragments to swap, no reload."""
    response = client.get(f"/results/{submission_id}/poll?shown={shown}")
    assert response.status_code == 200
    assert "HX-Refresh" not in response.headers
    body = str(response.data.decode())
    assert 'id="hint-area" hx-swap-oob="innerHTML"' in body
    assert 'id="tests-area" hx-swap-oob="innerHTML"' in body
    assert "<textarea" not in body  # the editor is never part of the answer
    return body


def _checked(client: FlaskClient, submission_id: int, shown: str) -> str:
    """A waiting page whose check moved on (ticket 122): the regions to swap, no reload."""
    response = client.get(f"/results/{submission_id}/poll?shown={shown}")
    assert response.status_code == 200
    assert "HX-Refresh" not in response.headers
    body = str(response.data.decode())
    for region in ("result-announce",):
        assert f'id="{region}" hx-swap-oob="innerHTML"' in body
    assert "innerHTML:.hr-split__side" in body
    assert "innerHTML:.hr-split__code" in body
    return body


def _set_age(db: psycopg.Connection, submission_id: int, seconds: int) -> None:
    db.execute(
        "UPDATE submissions SET created_at = NOW() - make_interval(secs => %s) "
        "WHERE id = %s",
        (seconds, submission_id),
    )
    db.commit()


def _set_status(db: psycopg.Connection, submission_id: int, status: str) -> None:
    db.execute(
        "UPDATE submissions SET status = %s WHERE id = %s", (status, submission_id)
    )
    db.commit()


def test_unchanged_state_gives_204_and_status_moves_give_a_refresh(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id, status="queued"
    )
    _unchanged(enrolled, submission_id, "queued.hint-none")

    _set_status(db, submission_id, "running")
    assert "Proverava se" in _checked(enrolled, submission_id, "queued.hint-none")
    _unchanged(enrolled, submission_id, "running.hint-none")

    _set_status(db, submission_id, "done")
    body = _checked(enrolled, submission_id, "running.hint-none")
    assert 'data-result-state="done"' in body
    _unchanged(enrolled, submission_id, "done.hint-none")

    # Anything but a waiting page that moved is still a reload.
    _set_status(db, submission_id, "failed")
    _changed(enrolled, submission_id, "done.hint-none")


def test_crossing_slow_and_stopped_swaps_the_waiting_box(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id, status="queued"
    )

    _set_age(db, submission_id, 31)
    assert "hr-wait--slow" in _checked(enrolled, submission_id, "queued.hint-none")
    _unchanged(enrolled, submission_id, "queued-slow.hint-none")

    _set_age(db, submission_id, 121)
    stopped = _checked(enrolled, submission_id, "queued-slow.hint-none")
    assert "hx-get" not in stopped  # the box is drawn, but it no longer polls
    _unchanged(enrolled, submission_id, "queued-stopped.hint-none")


def test_a_finished_failed_check_swaps_in_the_editor(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    body = _checked(enrolled, submission_id, "running.hint-none")
    assert "<textarea" in body
    assert (
        "student-editor.min.js" in body
    )  # the script that starts it on the new element
    assert "0 / 1 testova prošlo" in body  # the announcement for screen readers


def test_a_finished_passed_check_swaps_in_read_only_code(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "tri broja", "passed")
    body = _checked(enrolled, submission_id, "running.hint-none")
    assert "<textarea" not in body
    assert 'id="kod-zadnji"' in body


def test_a_waiting_page_has_the_live_region_before_the_swap(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id, status="queued"
    )
    page = enrolled.get(f"/results/{submission_id}").data.decode()
    assert 'id="result-announce"' in page
    assert 'aria-live="polite"' in page.split('id="result-announce"')[1][:80]


def test_hint_state_changes_swap_the_hint_area(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _unchanged(enrolled, submission_id, "done.hint-available")

    _ask(db, submission_id)
    _swapped(enrolled, submission_id, "done.hint-available")
    _unchanged(enrolled, submission_id, "done.hint-pending")

    _seed_hint(db, submission_id)  # pending -> shown
    body = _swapped(enrolled, submission_id, "done.hint-pending")
    assert "hr-hint--shown" in body
    assert "hr-pick" not in body  # the "ask about this test" buttons are gone
    _unchanged(enrolled, submission_id, "done.hint-shown")
    # A change of the status itself still reloads the whole page.
    _changed(enrolled, submission_id, "failed.hint-pending")


def test_failed_hint_ends_pending_with_a_swap(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _ask(db, submission_id)
    _seed_hint(db, submission_id, leak_check_passed=False, error_reason="timeout")

    body = _swapped(enrolled, submission_id, "done.hint-pending")
    assert "Savet nije dostupan" in body
    _unchanged(enrolled, submission_id, "done.hint-unavailable")


@pytest.mark.parametrize("shown", [None, "", "garbage", "queued;drop"])
def test_missing_or_garbage_shown_gives_a_refresh(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    shown: str | None,
) -> None:
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id, status="queued"
    )

    assert _poll(enrolled, submission_id, shown) == (200, "true")


def test_poll_is_404_for_another_students_submission(
    enrolled: FlaskClient,
    valid_class_code: str,
    db: psycopg.Connection,
) -> None:
    other_id = seed_student(db, username="2024-1a-99")
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), other_id, status="queued"
    )

    assert enrolled.get(f"/results/{submission_id}/poll?shown=x").status_code == 404


def test_poll_is_404_for_an_archived_assignment(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id, status="queued")
    db.execute(
        "UPDATE assignments SET archived_at = NOW(), open = FALSE WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    assert enrolled.get(f"/results/{submission_id}/poll?shown=x").status_code == 404


def test_poll_is_404_for_an_inactive_class(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id, status="queued"
    )
    db.execute("UPDATE classes SET active = FALSE")
    db.commit()

    assert enrolled.get(f"/results/{submission_id}/poll?shown=x").status_code == 404


def test_poll_is_refused_for_a_teacher(
    anon_client: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id, status="queued"
    )

    # valid_class_code already seeded the teacher.
    post_form(anon_client, "/login", {"username": EMAIL, "password": PASSWORD})

    response = anon_client.get(f"/results/{submission_id}/poll?shown=x")

    assert response.status_code == 404


def test_poll_sends_an_anonymous_visitor_to_login(
    anon_client: FlaskClient,
) -> None:
    response = anon_client.get("/results/1/poll?shown=x")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_waiting_page_polls_and_keeps_the_meta_refresh_only_in_noscript(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id, status="queued"
    )

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert 'hx-trigger="every 1s"' in page
    assert f"/results/{submission_id}/poll?shown=queued.hint-none" in page
    assert "vendor/htmx.min.js" in page
    assert '<noscript><meta http-equiv="refresh"' in page
    assert page.count('http-equiv="refresh"') == 1


def test_pending_hint_area_polls(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _ask(db, submission_id)

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert page.count('hx-trigger="every 1s"') == 1
    assert "vendor/htmx.min.js" in page


def test_final_page_has_no_polling_and_no_htmx(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id
    )
    _seed_result(db, submission_id, "jedan broj", "passed")

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "hx-trigger" not in page
    assert "http-equiv" not in page


def test_stopped_page_keeps_the_waiting_box_but_does_not_poll(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    # Review fix: the waiting box is drawn for any unfinished status, but after
    # 2 minutes there is no poll URL. It must not poll ".../None" every 2 s.
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id, status="running"
    )
    _set_age(db, submission_id, 200)

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "Stranica se više ne osvežava sama" in page
    assert "hx-get" not in page
    assert "hx-trigger" not in page
    assert "None" not in page


def test_a_hint_stored_between_the_page_reads_is_shown_not_unavailable(
    enrolled: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ticket 185: the hint row came after the page looked for the hint and before it
    asked whether one may still arrive, so the page said "Savet nije dostupan" for a
    hint that was there (and kept saying it: nothing polls in that state)."""
    import hintrun.db_hints
    import hintrun.student_routes as routes

    submission_id = _failed_result_page(db, valid_class_code, student_id)
    _ask(db, submission_id)
    _seed_hint(db, submission_id)
    real = hintrun.db_hints.get_shown_hint
    calls: list[int] = []

    def first_read_is_early(conn: psycopg.Connection, sid: int) -> object:
        calls.append(sid)
        return None if len(calls) == 1 else real(conn, sid)

    monkeypatch.setattr(routes, "get_shown_hint", first_read_is_early)

    page = enrolled.get(f"/results/{submission_id}").data.decode()

    assert "hr-hint--shown" in page
    assert "Savet nije dostupan" not in page
