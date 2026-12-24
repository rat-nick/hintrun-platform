"""Copying an assignment (FR-38, D50): content, closed state, access, logging."""

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    TEST_FILE,
    make_admin,
    seed_assignment,
    seed_class_with_student,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, post_form
from werkzeug.test import TestResponse


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    """The logged-in teacher's id."""
    return teacher_id_of(db, EMAIL)


def copy_to(client: FlaskClient, assignment_id: int, class_id: int) -> TestResponse:
    return post_form(
        client, f"/teacher/assignment/{assignment_id}/copy", {"class_id": str(class_id)}
    )


def count_assignments(db: psycopg.Connection) -> int:
    row = db.execute("SELECT COUNT(*) FROM assignments").fetchone()
    assert row is not None
    return int(row[0])


def test_copy_has_the_same_content_is_closed_and_has_no_submissions(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    target_id, _ = seed_class_with_student(db, me, "MINE000002", "s-2")
    source_id = seed_assignment(db, class_id)
    db.execute(
        "UPDATE assignments SET reference_solution = 'print(1)', time_limit_ms = 1500 "
        "WHERE id = %s",
        (source_id,),
    )
    db.commit()
    seed_submission(db, source_id, student_id)

    response = copy_to(logged_in_teacher, source_id, target_id)

    row = db.execute(
        "SELECT id, class_id, title, description, test_file, reference_solution, "
        "time_limit_ms, memory_limit_mb, open FROM assignments WHERE id <> %s",
        (source_id,),
    ).fetchone()
    assert row is not None
    assert response.status_code == 303
    assert response.headers["Location"].endswith(
        f"/teacher/assignment/{row[0]}/edit/tekst"
    )
    assert row[1:] == (
        target_id,
        "Zbir (kopija)",
        "Saberi brojeve.",
        TEST_FILE,
        "print(1)",
        1500,
        128,
        False,
    )
    copied = db.execute(
        "SELECT COUNT(*) FROM submissions WHERE assignment_id = %s", (row[0],)
    ).fetchone()
    assert copied == (0,)


def test_copy_form_defaults_to_the_current_class_and_lists_own_classes_only(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    seed_class_with_student(db, me, "MINE000002", "s-2")
    other_class, _ = seed_class_with_student(
        db, seed_other_teacher(db), "THEIRS0001", "s-3"
    )
    source_id = seed_assignment(db, class_id)

    body = logged_in_teacher.get(f"/teacher/assignment/{source_id}/copy").data.decode()

    assert f'value="{class_id}" selected' in body
    assert body.count("<option") == 2
    assert f'value="{other_class}"' not in body


def test_admin_copy_form_lists_all_classes(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    make_admin(db, me)
    other = seed_other_teacher(db)
    class_id, _ = seed_class_with_student(db, other, "THEIRS0001", "s-1")
    seed_class_with_student(db, me, "MINE000001", "s-2")
    source_id = seed_assignment(db, class_id)

    body = logged_in_teacher.get(f"/teacher/assignment/{source_id}/copy").data.decode()

    assert body.count("<option") == 2


def test_long_title_is_cut_so_the_suffix_fits(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    source_id = seed_assignment(db, class_id)
    db.execute("UPDATE assignments SET title = %s", ("č" * 255,))
    db.commit()

    copy_to(logged_in_teacher, source_id, class_id)

    row = db.execute(
        "SELECT title FROM assignments WHERE id <> %s", (source_id,)
    ).fetchone()
    assert row is not None
    assert len(row[0]) == 255
    assert row[0].endswith("č (kopija)")


def test_copy_is_editable_while_the_source_stays_locked(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id, student_id = seed_class_with_student(db, me, "MINE000001", "s-1")
    source_id = seed_assignment(db, class_id)
    seed_submission(db, source_id, student_id)

    response = copy_to(logged_in_teacher, source_id, class_id)

    copy_page = logged_in_teacher.get(
        response.headers["Location"].replace("/edit/tekst", "/edit/resenje")
    ).data.decode()
    source_page = logged_in_teacher.get(
        f"/teacher/assignment/{source_id}/edit/resenje"
    ).data.decode()
    assert 'name="case-0-name"' in copy_page
    assert 'name="case-0-name"' not in source_page


def test_copy_is_logged_with_ids_only(
    logged_in_teacher: FlaskClient,
    me: int,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    source_id = seed_assignment(db, class_id)

    with caplog.at_level("INFO"):
        copy_to(logged_in_teacher, source_id, class_id)

    lines = [
        r.getMessage() for r in caplog.records if "assignment_copied" in r.getMessage()
    ]
    assert len(lines) == 1
    assert f"source_assignment_id={source_id}" in lines[0]
    assert f"class_id={class_id}" in lines[0]
    assert f"actor_id={me}" in lines[0]
    assert "dropped" not in lines[0]
    assert "Zbir" not in lines[0]


def test_teacher_cannot_copy_another_teachers_assignment(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    mine, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    theirs, _ = seed_class_with_student(db, seed_other_teacher(db), "THEIRS0001", "s-2")
    their_assignment = seed_assignment(db, theirs)

    form_page = logged_in_teacher.get(f"/teacher/assignment/{their_assignment}/copy")
    response = copy_to(logged_in_teacher, their_assignment, mine)

    assert form_page.status_code == 404
    assert response.status_code == 404
    assert count_assignments(db) == 1


def test_teacher_cannot_copy_into_another_teachers_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    mine, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    theirs, _ = seed_class_with_student(db, seed_other_teacher(db), "THEIRS0001", "s-2")
    my_assignment = seed_assignment(db, mine)

    response = copy_to(logged_in_teacher, my_assignment, theirs)

    assert response.status_code == 404
    assert count_assignments(db) == 1


def test_admin_can_copy_any_assignment_into_any_class(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    make_admin(db, me)
    other = seed_other_teacher(db)
    from_class, _ = seed_class_with_student(db, other, "THEIRS0001", "s-1")
    into_class, _ = seed_class_with_student(db, other, "THEIRS0002", "s-2")
    source_id = seed_assignment(db, from_class)

    response = copy_to(logged_in_teacher, source_id, into_class)

    assert response.status_code == 303
    row = db.execute(
        "SELECT class_id FROM assignments WHERE id <> %s", (source_id,)
    ).fetchone()
    assert row == (into_class,)
