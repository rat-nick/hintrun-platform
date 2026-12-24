from flask.testing import FlaskClient
from psycopg import Connection
from web_helpers import post_form


def _class_id(db: Connection) -> int:
    row = db.execute("SELECT id FROM classes").fetchone()
    assert row is not None
    return int(row[0])


def test_valid_code_creates_one_enrollment_and_redirects(
    logged_in_student: FlaskClient,
    student_id: int,
    valid_class_code: str,
    db: Connection,
) -> None:
    response = post_form(
        logged_in_student,
        "/join-class",
        {"class_code": valid_class_code},
    )
    assert response.status_code == 302  # Redirect
    # FR-27: straight to the class's assignment list, not back to the class list
    assert response.headers["Location"] == f"/class/{_class_id(db)}?upisan=1"
    # Check that one enrollment was created for the student

    count = db.execute(
        "SELECT COUNT(*) FROM enrollments WHERE student_id = %s", (student_id,)
    ).fetchone()

    assert count is not None
    assert count[0] == 1


def _enrollment_count(db: Connection) -> int:
    row = db.execute("SELECT COUNT(*) FROM enrollments").fetchone()
    assert row is not None
    return int(row[0])


def test_lowercase_code_with_spaces_joins(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    response = post_form(
        logged_in_student,
        "/join-class",
        {"class_code": f"  {valid_class_code.lower()} "},
    )

    assert response.status_code == 302
    assert _enrollment_count(db) == 1


def test_unknown_code_gives_400_and_no_enrollment(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    response = post_form(logged_in_student, "/join-class", {"class_code": "NOSUCHCODE"})

    assert response.status_code == 400
    assert (
        b"Nema aktivnog predmeta sa tim kodom. Proveri da li si prepisao svih 10 znakova"
        in response.data
    )
    assert _enrollment_count(db) == 0


def test_whitespace_only_code_asks_for_a_code_not_says_invalid(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    response = post_form(logged_in_student, "/join-class", {"class_code": "   "})

    assert response.status_code == 400
    assert "Upiši kod predmeta".encode() in response.data
    assert _enrollment_count(db) == 0


def test_joining_twice_keeps_one_enrollment(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    post_form(logged_in_student, "/join-class", {"class_code": valid_class_code})
    post_form(logged_in_student, "/join-class", {"class_code": valid_class_code})

    assert _enrollment_count(db) == 1


def test_with_one_predmet_the_dashboard_goes_straight_to_it(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    post_form(logged_in_student, "/join-class", {"class_code": valid_class_code})

    response = logged_in_student.get("/dashboard")

    assert response.status_code == 302
    assert response.headers["Location"] == f"/class/{_class_id(db)}"
    # Joining stays reachable: the predmet page carries the join form.
    page = logged_in_student.get(f"/class/{_class_id(db)}").data.decode()
    assert "Upiši se u novi predmet" in page
    assert 'name="class_code"' in page


def test_code_of_a_class_already_joined_redirects_to_it_without_an_error(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    post_form(logged_in_student, "/join-class", {"class_code": valid_class_code})

    response = post_form(
        logged_in_student, "/join-class", {"class_code": valid_class_code}
    )

    assert response.status_code == 302
    assert response.headers["Location"] == f"/class/{_class_id(db)}?upisan=1"


def test_wrong_code_stays_on_the_class_list_and_keeps_the_typed_code(
    logged_in_student: FlaskClient, valid_class_code: str
) -> None:
    response = post_form(logged_in_student, "/join-class", {"class_code": "NOSUCHCODE"})

    body = response.data.decode()
    assert response.status_code == 400
    assert "Greška: Moji predmeti" in body  # title prefix for a refused form
    # FR-108: the code stays in the field so one wrong character can be fixed.
    assert 'value="NOSUCHCODE"' in body.split('name="class_code"')[1].split(">")[0]


def test_code_of_an_inactive_class_is_refused(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    db.execute("UPDATE classes SET active = FALSE")
    db.commit()

    response = post_form(
        logged_in_student, "/join-class", {"class_code": valid_class_code}
    )

    assert response.status_code == 400
    assert _enrollment_count(db) == 0


def test_class_list_shows_name_teacher_and_code_of_each_class_sorted_by_name(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    teacher = db.execute("SELECT id FROM teachers").fetchone()
    assert teacher is not None
    db.execute(
        "INSERT INTO classes (teacher_id, name, class_code) "
        "VALUES (%s, 'Aaa Prvi', 'ABCDE12345')",
        (teacher[0],),
    )
    db.commit()
    post_form(logged_in_student, "/join-class", {"class_code": valid_class_code})
    post_form(logged_in_student, "/join-class", {"class_code": "ABCDE12345"})

    body = logged_in_student.get("/dashboard").data.decode()

    assert body.index("Aaa Prvi") < body.index("Test Class")
    assert "Teacher One" in body
    assert "<span>JOINC</span><span>ODE01</span>" in body
    assert "<span>ABCDE</span><span>12345</span>" in body
    # The classes come before the join form.
    assert body.index("Test Class") < body.index('name="class_code"')


def test_inactive_class_is_not_on_the_class_list_and_its_page_is_404(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    post_form(logged_in_student, "/join-class", {"class_code": valid_class_code})
    class_id = _class_id(db)
    db.execute("UPDATE classes SET active = FALSE")
    db.commit()

    assert b"Test Class" not in logged_in_student.get("/dashboard").data
    assert logged_in_student.get(f"/class/{class_id}").status_code == 404


def test_student_with_no_classes_is_told_to_enter_a_code(
    logged_in_student: FlaskClient,
) -> None:
    body = logged_in_student.get("/dashboard").data.decode()

    assert "Još nemaš nijedan predmet" in body
    assert "Ovde će biti tvoji predmeti" in body


def test_the_class_page_confirms_the_join(
    logged_in_student: FlaskClient, valid_class_code: str
) -> None:
    response = post_form(
        logged_in_student,
        "/join-class",
        {"class_code": valid_class_code},
        follow_redirects=True,
    )

    assert "Sada si na predmetu" in response.data.decode()


def test_the_class_page_without_the_flag_shows_no_confirmation(
    logged_in_student: FlaskClient, valid_class_code: str, db: Connection
) -> None:
    post_form(logged_in_student, "/join-class", {"class_code": valid_class_code})

    page = logged_in_student.get(f"/class/{_class_id(db)}").data.decode()

    assert "Sada si na predmetu" not in page
