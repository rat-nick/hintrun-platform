"""The student class page: who may see which class."""

import psycopg
from flask.testing import FlaskClient
from web_helpers import post_form

SECRET_TITLE = "Secret assignment title"


def _seed_assignment(db: psycopg.Connection, class_id: int, title: str) -> None:
    db.execute(
        """
        INSERT INTO assignments (
            class_id, title, description, test_file, time_limit_ms, memory_limit_mb,
            first_opened_at
        )
        VALUES (%s, %s, 'Opis.', E'cases:\\n- name: a\\n  expected_output: x\\n', 1000, 64,
                NOW())
        """,
        (class_id, title),
    )
    db.commit()


def _seed_class_id(db: psycopg.Connection, code: str) -> int:
    row = db.execute("SELECT id FROM classes WHERE class_code = %s", (code,)).fetchone()
    assert row is not None
    return int(row[0])


def test_student_who_did_not_join_the_class_gets_404(
    logged_in_student: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    # 404, not 403: a 403 would confirm to the student that this class id exists.
    class_id = _seed_class_id(db, valid_class_code)
    _seed_assignment(db, class_id, SECRET_TITLE)

    response = logged_in_student.get(f"/class/{class_id}")

    assert response.status_code == 404
    assert SECRET_TITLE.encode() not in response.data


def test_joining_another_class_does_not_open_this_one(
    logged_in_student: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    # Enrollment is per class: being enrolled somewhere must not unlock every class.
    class_id = _seed_class_id(db, valid_class_code)
    _seed_assignment(db, class_id, SECRET_TITLE)
    other_class = db.execute(
        "INSERT INTO classes (teacher_id, name, class_code) "
        "SELECT teacher_id, 'Other', 'OTHERCODE1' FROM classes WHERE id = %s "
        "RETURNING id",
        (class_id,),
    ).fetchone()
    assert other_class is not None
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) SELECT id, %s FROM students",
        (other_class[0],),
    )
    db.commit()

    response = logged_in_student.get(f"/class/{class_id}")

    assert response.status_code == 404
    assert SECRET_TITLE.encode() not in response.data


def _join(client: FlaskClient, code: str) -> None:
    response = post_form(client, "/join-class", {"class_code": code})
    assert response.status_code == 302


def test_enrolled_student_sees_the_assignments_of_the_class(
    logged_in_student: FlaskClient, valid_class_code: str, db: psycopg.Connection
) -> None:
    class_id = _seed_class_id(db, valid_class_code)
    _seed_assignment(db, class_id, "Zbir dva broja")
    _join(logged_in_student, valid_class_code)

    response = logged_in_student.get(f"/class/{class_id}")

    assert response.status_code == 200
    assert b"Zbir dva broja" in response.data
    assert b"Nije predato" in response.data


def test_class_page_shows_the_latest_status_not_an_older_one(
    logged_in_student: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    class_id = _seed_class_id(db, valid_class_code)
    _seed_assignment(db, class_id, "Zbir dva broja")
    _join(logged_in_student, valid_class_code)
    assignment_id = db.execute("SELECT id FROM assignments").fetchone()
    assert assignment_id is not None
    db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status, created_at) "
        "VALUES (%s, %s, '', 'failed', NOW() - INTERVAL '1 hour'), "
        "       (%s, %s, '', 'done', NOW())",
        (assignment_id[0], student_id, assignment_id[0], student_id),
    )
    db.commit()

    response = logged_in_student.get(f"/class/{class_id}")

    assert b"Provereno" in response.data
    assert "Greška pri proveri".encode() not in response.data


def test_class_page_does_not_leak_error_reason(
    logged_in_student: FlaskClient,
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    class_id = _seed_class_id(db, valid_class_code)
    _seed_assignment(db, class_id, "Zbir dva broja")
    _join(logged_in_student, valid_class_code)
    assignment_id = db.execute("SELECT id FROM assignments").fetchone()
    assert assignment_id is not None
    db.execute(
        "INSERT INTO submissions "
        "(assignment_id, student_id, code, status, error_reason) "
        "VALUES (%s, %s, '', 'failed', 'docker: internal-detail-xyz')",
        (assignment_id[0], student_id),
    )
    db.commit()

    response = logged_in_student.get(f"/class/{class_id}")

    assert b"internal-detail-xyz" not in response.data
