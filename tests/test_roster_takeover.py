"""Repro: a teacher takes over another teacher's student through the roster import.

The import enrolls any existing username in the importing teacher's class (FR-29, D31
leaves the account as it is), and the password reset (FR-2c) only checks that the
student is enrolled in one of the teacher's classes. Together: teacher B lists teacher
A's student in a CSV, ticks their own class, then sets that student's password.
Ticket 096 closed it: the import refuses a student the teacher does not teach.
"""

import psycopg
from flask.testing import FlaskClient
from roster_helpers import import_file
from staff_helpers import teacher_id_of
from web_helpers import (
    EMAIL,
    post_form,
    seed_class,
    seed_student,
    seed_teacher,
)

from hintrun.passwords import verify_password

VICTIM = "2425-3b-07"
VICTIM_PASSWORD = "original-4821"
CHOSEN = "takeover-9310"


def _stored_hash(db: psycopg.Connection, student_id: int) -> str:
    row = db.execute(
        "SELECT password_hash FROM students WHERE id = %s", (student_id,)
    ).fetchone()
    assert row is not None
    return str(row[0])


def test_a_teacher_cannot_take_over_another_teachers_student(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    other = seed_teacher(db, email="other@example.com")
    their_class = seed_class(db, other, name="Tudji kurs", code="OTHERCLS01")
    victim = seed_student(db, username=VICTIM, password=VICTIM_PASSWORD)
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
        (victim, their_class),
    )
    db.commit()
    my_class = seed_class(db, teacher_id_of(db, EMAIL), name="Moj kurs")

    csv_text = f"username,firstname,lastname,password\n{VICTIM},X,Y,anything-123\n"
    import_file(logged_in_teacher, csv_text, [my_class])
    post_form(
        logged_in_teacher,
        f"/teacher/class/{my_class}/student/{victim}/password",
        {"password": CHOSEN, "confirmation": CHOSEN, "confirm": "1"},
    )

    stored = _stored_hash(db, victim)
    assert verify_password(stored, VICTIM_PASSWORD)
    assert not verify_password(stored, CHOSEN)
