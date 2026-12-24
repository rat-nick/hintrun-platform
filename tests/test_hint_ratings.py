"""Students rate the hint on their own submission once, thumbs up or down (FR-23)."""

import logging

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import enroll, seed_assignment, seed_submission
from web_helpers import (
    EMAIL,
    PASSWORD,
    USERNAME,
    log_in,
    post_form,
    seed_class,
    seed_student,
    seed_teacher,
)

from hintrun.db_hints import insert_hint_rating

HINT_TEXT = "Proveri šta radi petlja kad je broj negativan."


def seed_hint(
    db: psycopg.Connection,
    submission_id: int,
    *,
    shown: bool = True,
    error_reason: str | None = None,
) -> int:
    has_content = error_reason is None
    row = db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "leak_check_passed, leak_check_reason, error_reason, attempts) "
        "VALUES (%s, %s, %s, 'v2', 'm', %s, %s, %s, 1) RETURNING id",
        (
            submission_id,
            HINT_TEXT if has_content else None,
            "visible one" if has_content else None,
            shown and has_content,
            None if shown or not has_content else "code_block",
            error_reason,
        ),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


@pytest.fixture
def submission_id(db: psycopg.Connection, student_id: int) -> int:
    """A checked submission of the logged-in student, with a failing visible case."""
    teacher_id = seed_teacher(db)
    class_id = seed_class(db, teacher_id=teacher_id)
    enroll(db, student_id, class_id)
    assignment_id = seed_assignment(db, class_id)
    return seed_submission(db, assignment_id, student_id, {"visible one": "failed"})


def ratings(db: psycopg.Connection) -> list[tuple[int, str]]:
    rows = db.execute(
        "SELECT student_id, rating FROM hint_ratings ORDER BY id"
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def rate(client: FlaskClient, submission_id: int, rating: str) -> int:
    response = post_form(client, f"/results/{submission_id}/rating", {"rating": rating})
    return response.status_code


# --- the results page ---


def test_shown_hint_offers_both_buttons(
    logged_in_student: FlaskClient, submission_id: int, db: psycopg.Connection
) -> None:
    seed_hint(db, submission_id)

    body = logged_in_student.get(f"/results/{submission_id}").data.decode()

    assert "Da li ti je savet pomogao?" in body
    assert 'value="helpful"' in body
    assert 'value="not_helpful"' in body


@pytest.mark.parametrize("rating", ["helpful", "not_helpful"])
def test_rating_is_stored_and_the_page_thanks_instead_of_asking(
    logged_in_student: FlaskClient,
    submission_id: int,
    student_id: int,
    db: psycopg.Connection,
    rating: str,
) -> None:
    seed_hint(db, submission_id)

    response = post_form(
        logged_in_student, f"/results/{submission_id}/rating", {"rating": rating}
    )
    page = logged_in_student.get(f"/results/{submission_id}").data.decode()

    assert response.status_code == 303
    assert response.headers["Location"].endswith(f"/results/{submission_id}")
    assert ratings(db) == [(student_id, rating)]
    assert "Tvoja ocena" in page
    assert 'value="helpful"' not in page


def test_an_htmx_rating_answers_with_the_rating_box_alone(
    logged_in_student: FlaskClient,
    submission_id: int,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    """Ticket 121: no redirect, no page; the box the student sees afterwards."""
    seed_hint(db, submission_id)

    response = post_form(
        logged_in_student,
        f"/results/{submission_id}/rating",
        {"rating": "not_helpful"},
        headers={"HX-Request": "true"},
    )
    body = response.data.decode()

    assert response.status_code == 200
    assert 'id="hint-rate"' in body
    assert "Tvoja ocena: nije pomogao" in body
    assert "<html" not in body
    assert ratings(db) == [(student_id, "not_helpful")]


def test_the_rating_form_works_with_and_without_javascript(
    logged_in_student: FlaskClient, submission_id: int, db: psycopg.Connection
) -> None:
    """The form keeps its action (no JavaScript: post and redirect) and carries the
    htmx attributes; the hint lands in a live region that is outside what is swapped."""
    seed_hint(db, submission_id)

    body = logged_in_student.get(f"/results/{submission_id}").data.decode()

    assert f'action="/results/{submission_id}/rating"' in body
    assert f'hx-post="/results/{submission_id}/rating"' in body
    assert "vendor/htmx.min.js" in body
    assert 'id="hint-area" class="hr-region" aria-live="polite"' in body


def test_second_rating_does_not_replace_the_first(
    logged_in_student: FlaskClient,
    submission_id: int,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    seed_hint(db, submission_id)

    first = rate(logged_in_student, submission_id, "helpful")
    second = rate(logged_in_student, submission_id, "not_helpful")

    assert (first, second) == (303, 303)
    assert ratings(db) == [(student_id, "helpful")]


@pytest.mark.parametrize("rating", ["", "great", "HELPFUL", "1"])
def test_unknown_rating_value_is_refused(
    logged_in_student: FlaskClient,
    submission_id: int,
    db: psycopg.Connection,
    rating: str,
) -> None:
    seed_hint(db, submission_id)
    assert rate(logged_in_student, submission_id, rating) == 400
    assert ratings(db) == []


@pytest.mark.parametrize("hint", ["rejected", "failed", "none"])
def test_a_hint_the_student_never_saw_cannot_be_rated(
    logged_in_student: FlaskClient,
    submission_id: int,
    db: psycopg.Connection,
    hint: str,
) -> None:
    # Rejected (FR-22), failed, or no hint at all: rating it would also reveal that a
    # rejected hint exists.
    if hint == "rejected":
        seed_hint(db, submission_id, shown=False)
    elif hint == "failed":
        seed_hint(db, submission_id, error_reason="timeout")

    page = logged_in_student.get(f"/results/{submission_id}").data.decode()

    assert rate(logged_in_student, submission_id, "helpful") == 404
    assert ratings(db) == []
    assert "Da li ti je savet pomogao?" not in page


def test_another_students_hint_cannot_be_rated(
    anon_client: FlaskClient, submission_id: int, db: psycopg.Connection
) -> None:
    seed_hint(db, submission_id)
    seed_student(db, username="2024-1a-02")
    log_in(anon_client, "2024-1a-02")

    assert rate(anon_client, submission_id, "helpful") == 404
    assert ratings(db) == []


def test_rating_without_a_csrf_token_is_refused(
    logged_in_student: FlaskClient, submission_id: int, db: psycopg.Connection
) -> None:
    seed_hint(db, submission_id)
    response = logged_in_student.post(
        f"/results/{submission_id}/rating", data={"rating": "helpful"}
    )
    assert response.status_code == 400
    assert ratings(db) == []


def test_teacher_cannot_rate(
    anon_client: FlaskClient, submission_id: int, db: psycopg.Connection
) -> None:
    seed_hint(db, submission_id)
    log_in(anon_client, EMAIL)
    assert rate(anon_client, submission_id, "helpful") == 404
    assert ratings(db) == []


def test_the_rating_is_logged_with_ids_only(
    logged_in_student: FlaskClient,
    submission_id: int,
    student_id: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    seed_hint(db, submission_id)

    with caplog.at_level(logging.INFO):
        rate(logged_in_student, submission_id, "not_helpful")

    assert f"submission_id={submission_id} student_id={student_id}" in caplog.text
    assert "rating=not_helpful" in caplog.text
    assert USERNAME not in caplog.text


# --- the database rule itself ---


def test_insert_refuses_another_students_submission(
    db: psycopg.Connection, submission_id: int
) -> None:
    seed_hint(db, submission_id)
    other = seed_student(db, username="2024-1a-02")

    assert insert_hint_rating(db, submission_id, other, "helpful") is None
    db.rollback()
    assert ratings(db) == []


def test_insert_refuses_an_unknown_rating(
    db: psycopg.Connection, submission_id: int, student_id: int
) -> None:
    seed_hint(db, submission_id)
    with pytest.raises(ValueError, match="rating"):
        insert_hint_rating(db, submission_id, student_id, "meh")


# --- teachers see it ---


def test_teacher_sees_the_students_rating(
    anon_client: FlaskClient,
    submission_id: int,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    seed_hint(db, submission_id)
    assert insert_hint_rating(db, submission_id, student_id, "helpful") is not None
    db.commit()
    log_in(anon_client, EMAIL)

    body = anon_client.get(f"/teacher/submission/{submission_id}").data.decode()

    assert "Ocena: Pomogao je" in body


def test_student_events_log_ids_only_and_nothing_is_dropped(
    logged_in_student: FlaskClient,
    submission_id: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The student-side events of D42: submitting and rating. Nothing the student typed
    # or is called may reach the log, and no field may be refused by the allowlist.
    row = db.execute(
        "SELECT assignment_id FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row is not None
    seed_hint(db, submission_id)
    # The seeded submission is "just now"; age it so FR-12 does not refuse the next one.
    db.execute("UPDATE submissions SET created_at = created_at - interval '1 hour'")
    db.commit()

    with caplog.at_level(logging.INFO):
        post_form(
            logged_in_student,
            f"/assignment/{row[0]}/submit",
            {"code": "print('SECRET_STUDENT_CODE')"},
        )
        rate(logged_in_student, submission_id, "helpful")

    events = [r for r in caplog.records if hasattr(r, "event")]
    assert [r.event for r in events] == ["submission_queued", "hint_rated"]
    assert not [r for r in events if r.dropped]  # type: ignore[attr-defined]
    for secret in ("SECRET_STUDENT_CODE", USERNAME, "Student One", PASSWORD):
        assert secret not in caplog.text, secret
