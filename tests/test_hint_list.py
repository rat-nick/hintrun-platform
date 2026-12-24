"""The teacher's list of the hints of one assignment (FR-47)."""

import re

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    add_hint,
    make_admin,
    rate,
    seed_assignment,
    seed_class_with_student,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL

from hintrun.list_params import read_list_params
from hintrun.teacher_db import HINT_LIST_SPEC, list_hints

PASSED = {"visible one": "passed", "SECRET_HIDDEN_CASE": "failed"}
MAX_PER_PAGE = 50


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


@pytest.fixture
def setup(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> tuple[int, int, int]:
    """(class_id, assignment_id, student_id)."""
    class_id, student = seed_class_with_student(db, me, "MINE000001", "alma-01")
    return class_id, seed_assignment(db, class_id), student


def hint_url(assignment_id: int, query: str = "") -> str:
    return f"/teacher/assignment/{assignment_id}/hints{query}"


def submissions_in(body: str) -> list[int]:
    table = body[body.index("<tbody>") :] if "<tbody>" in body else ""
    return [int(i) for i in re.findall(r"/teacher/submission/(\d+)", table)]


def ids(client: FlaskClient, assignment_id: int, query: str = "") -> list[int]:
    response = client.get(hint_url(assignment_id, query))
    assert response.status_code == 200
    return submissions_in(response.data.decode())


def seed_three(
    db: psycopg.Connection, assignment_id: int, student: int
) -> dict[str, int]:
    """One shown (rated up), one rejected (rated down), one failed (unrated), in that
    time order. Returns submission ids by state."""
    out: dict[str, int] = {}
    for day, state in enumerate(["shown", "rejected", "failed"], start=1):
        sid = seed_submission(db, assignment_id, student, PASSED)
        db.execute(
            "UPDATE submissions SET created_at = %s::timestamptz WHERE id = %s",
            (f"2026-11-0{day} 10:00+01", sid),
        )
        hint_id = add_hint(db, sid, state)
        db.execute(
            "UPDATE hints SET created_at = %s::timestamptz WHERE id = %s",
            (f"2026-11-0{day} 10:01+01", hint_id),
        )
        if state == "shown":
            rate(db, hint_id, student, "helpful")
        if state == "rejected":
            rate(db, hint_id, student, "not_helpful")
        out[state] = sid
    db.commit()
    return out


def test_newest_first_with_student_attempt_and_links(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    sub = seed_three(db, assignment_id, student)

    body = logged_in_teacher.get(hint_url(assignment_id)).data.decode()

    assert submissions_in(body) == [sub["failed"], sub["rejected"], sub["shown"]]
    assert "alma-01" in body and "Student One" in body
    assert re.search(r'data-label="Pokušaj" class="hr-num">3<', body)
    assert "Pomogao je" in body and "Nije pomogao" in body


def test_rejected_hint_shows_rule_text_and_is_marked_not_shown(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    sid = seed_submission(db, assignment_id, student, PASSED)
    add_hint(db, sid, "rejected", text="REJECTED_TEXT")

    body = logged_in_teacher.get(hint_url(assignment_id)).data.decode()

    assert "Odbijen" in body
    assert "Pravilo: blok koda" in body
    assert "Nije prikazan učeniku" in body
    assert "REJECTED_TEXT" in body


def test_failed_hint_shows_its_reason_not_a_text(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    add_hint(db, seed_submission(db, assignment_id, student, PASSED), "failed")

    body = logged_in_teacher.get(hint_url(assignment_id)).data.decode()

    assert "Razlog: isteklo vreme" in body
    assert "Nije prikazan učeniku" in body


def test_hidden_target_test_shows_its_real_name_and_is_marked(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    add_hint(
        db,
        seed_submission(db, assignment_id, student, PASSED),
        "shown",
        target="SECRET_HIDDEN_CASE",
    )

    body = logged_in_teacher.get(hint_url(assignment_id)).data.decode()

    assert "SECRET_HIDDEN_CASE" in body
    assert "Skriven" in body


def test_filter_by_state(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    sub = seed_three(db, assignment_id, student)

    assert ids(logged_in_teacher, assignment_id, "?state=shown") == [sub["shown"]]
    assert ids(logged_in_teacher, assignment_id, "?state=rejected") == [sub["rejected"]]
    assert ids(logged_in_teacher, assignment_id, "?state=failed") == [sub["failed"]]


def test_filter_by_rating(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    sub = seed_three(db, assignment_id, student)

    assert ids(logged_in_teacher, assignment_id, "?rating=up") == [sub["shown"]]
    assert ids(logged_in_teacher, assignment_id, "?rating=down") == [sub["rejected"]]
    assert ids(logged_in_teacher, assignment_id, "?rating=none") == [sub["failed"]]
    assert ids(logged_in_teacher, assignment_id, "?rating=up&state=failed") == []


def test_malformed_filters_and_sort_are_ignored(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    seed_three(db, assignment_id, student)

    got = ids(
        logged_in_teacher,
        assignment_id,
        "?state=x'%3B--&rating=zzz&sort=1;DROP TABLE hints&dir=sideways",
    )

    assert len(got) == 3


def test_requested_hint_without_a_row_is_not_listed(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    sid = seed_submission(db, assignment_id, student, PASSED)
    db.execute(
        "UPDATE submissions SET finished_at = NOW(), hint_requested_at = NOW() "
        "WHERE id = %s",
        (sid,),
    )
    db.commit()

    assert ids(logged_in_teacher, assignment_id) == []


def test_empty_states(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    assert (
        "Još nema saveta"
        in logged_in_teacher.get(hint_url(assignment_id)).data.decode()
    )
    add_hint(db, seed_submission(db, assignment_id, student, PASSED), "shown")
    body = logged_in_teacher.get(hint_url(assignment_id, "?state=failed")).data.decode()
    assert "Nijedan savet ne odgovara filterima" in body


def test_fifty_per_page_paging_links_keep_filters_and_page_past_end(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    for _ in range(MAX_PER_PAGE + 5):
        add_hint(db, seed_submission(db, assignment_id, student, PASSED), "shown")

    page1 = ids(logged_in_teacher, assignment_id, "?state=shown")
    page2 = ids(logged_in_teacher, assignment_id, "?state=shown&page=2")
    body = logged_in_teacher.get(hint_url(assignment_id, "?state=shown")).data.decode()
    past = logged_in_teacher.get(
        hint_url(assignment_id, "?state=shown&page=9")
    ).data.decode()

    assert len(page1) == MAX_PER_PAGE and len(page2) == 5
    assert not set(page1) & set(page2)
    assert 'rel="next" href="' in body and "state=shown" in body
    assert "Strana 2 od 2" in past


def test_assignment_page_links_to_the_list_and_there_is_no_export(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    add_hint(db, seed_submission(db, assignment_id, student, PASSED), "shown")

    assignment_page = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}"
    ).data.decode()
    body = logged_in_teacher.get(hint_url(assignment_id)).data.decode().lower()

    assert hint_url(assignment_id) in assignment_page
    # Look for an export link, not the letters: the page's random CSRF token can
    # contain "csv" (it did once, failing make check).
    assert "format=csv" not in body and " download" not in body and "izvoz" not in body
    assert (
        logged_in_teacher.get(hint_url(assignment_id, "?format=csv")).status_code == 200
    )
    assert (
        "text/csv"
        not in logged_in_teacher.get(
            hint_url(assignment_id, "?format=csv")
        ).content_type
    )


def test_other_teachers_assignment_is_404_but_admin_may_open_it(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    other = seed_other_teacher(db)
    other_class, other_student = seed_class_with_student(
        db, other, "OTHER00001", "bora-01"
    )
    assignment_id = seed_assignment(db, other_class)
    add_hint(db, seed_submission(db, assignment_id, other_student, PASSED), "shown")

    assert logged_in_teacher.get(hint_url(assignment_id)).status_code == 404

    make_admin(db, me)
    assert logged_in_teacher.get(hint_url(assignment_id)).status_code == 200


def test_missing_assignment_is_404(logged_in_teacher: FlaskClient) -> None:
    assert logged_in_teacher.get(hint_url(999999)).status_code == 404


def test_anonymous_is_sent_to_login(anon_client: FlaskClient) -> None:
    assert anon_client.get(hint_url(1)).status_code == 302


def test_student_gets_404(logged_in_student: FlaskClient) -> None:
    assert logged_in_student.get(hint_url(1)).status_code == 404


def test_the_query_applies_the_access_rule_itself(
    db: psycopg.Connection, setup: tuple[int, int, int]
) -> None:
    _, assignment_id, student = setup
    add_hint(db, seed_submission(db, assignment_id, student, PASSED), "shown")
    stranger = seed_other_teacher(db)
    params = read_list_params(HINT_LIST_SPEC, {})
    owner = teacher_id_of(db, EMAIL)

    def listed(teacher_id: int, is_admin: bool) -> int:
        return len(list_hints(db, assignment_id, params, teacher_id, is_admin).rows)

    assert listed(owner, False) == 1
    assert listed(stranger, False) == 0
    assert listed(stranger, True) == 1
