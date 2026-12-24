"""Roster import with class enrollment (FR-29): what is written, who may enroll where."""

import psycopg
import psycopg.errors
import pytest
from flask.testing import FlaskClient
from roster_helpers import check_file, import_file
from staff_helpers import make_admin, teacher_id_of
from web_helpers import EMAIL, seed_class, seed_teacher
from werkzeug.test import TestResponse

from hintrun import roster

TWO_STUDENTS = (
    "username,firstname,lastname,password\n"
    "2425-3a-01,Ana,Petrovic,start-4821\n"
    "2425-3a-02,Marko,Jovanovic,start-1937\n"
)
ONE_GOOD_ONE_BAD = (
    "username,firstname,lastname,password\n"
    "2425-3a-01,Ana,Petrovic,start-4821\n"
    "2425-3a-02,Marko,Jovanovic,short\n"
)
ANA_ONLY = "username,firstname,lastname,password\n2425-3a-01,Ana,Petrovic,start-4821\n"
CONFLICT_MESSAGE = "Neko drugi je u međuvremenu uvezao"
NOT_YOURS_MESSAGE = "Korisničko ime je zauzeto"
NOT_YOURS_MESSAGE_EN = "This username is taken"


def _upload(
    client: FlaskClient, csv_text: str, mode: str, class_ids: list[int | str]
) -> TestResponse:
    """Mode "check": upload and land on the preview; "import": also click "Uvezi"."""
    if mode == "import":
        return import_file(client, csv_text, class_ids)
    return check_file(client, csv_text, class_ids)


def _usernames(db: psycopg.Connection) -> list[str]:
    rows = db.execute("SELECT username FROM students ORDER BY username").fetchall()
    return [r[0] for r in rows]


def _enrollments(db: psycopg.Connection) -> list[tuple[str, int]]:
    rows = db.execute(
        "SELECT s.username, e.class_id FROM enrollments AS e "
        "JOIN students AS s ON s.id = e.student_id ORDER BY s.username, e.class_id"
    ).fetchall()
    return [(r[0], int(r[1])) for r in rows]


def _my_class(db: psycopg.Connection, code: str = "MYCLASS001") -> int:
    return seed_class(db, teacher_id_of(db, EMAIL), name="Moj kurs", code=code)


def _other_teachers_class(db: psycopg.Connection) -> int:
    other = seed_teacher(db, email="other@example.com")
    db.execute(
        "UPDATE teachers SET name = %s WHERE id = %s", ("Druga Nastavnica", other)
    )
    db.commit()
    return seed_class(db, other, name="Tudji kurs", code="OTHERCLS01")


def test_import_enrolls_new_students_in_every_selected_class(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    first = _my_class(db)
    second = _my_class(db, code="MYCLASS002")

    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [first, second])

    assert response.status_code == 200
    assert _enrollments(db) == [
        ("2425-3a-01", first),
        ("2425-3a-01", second),
        ("2425-3a-02", first),
        ("2425-3a-02", second),
    ]
    assert "Uvezeno:" in response.get_data(as_text=True)


def test_existing_students_are_enrolled_and_an_existing_enrollment_is_no_error(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    # Only Ana exists before; a student in none of my classes could not be enrolled.
    _upload(logged_in_teacher, ANA_ONLY, "import", [])
    row = db.execute("SELECT id FROM students WHERE username = '2425-3a-01'").fetchone()
    assert row is not None
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
        (row[0], cls),
    )
    db.commit()

    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [cls])

    assert response.status_code == 200
    assert _enrollments(db) == [("2425-3a-01", cls), ("2425-3a-02", cls)]
    page = response.get_data(as_text=True)
    # Ana was enrolled before; Marko was not. The result page has counts only.
    assert "1 nov nalog, 1 postojeći učenik upisan" in page


def test_no_class_selected_keeps_todays_behavior(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    _my_class(db)

    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [])

    assert response.status_code == 200
    assert _usernames(db) == ["2425-3a-01", "2425-3a-02"]
    assert _enrollments(db) == []
    assert "niko nije upisan u kurs" in response.get_data(as_text=True)


def test_check_only_enrolls_no_one_and_says_so(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)

    response = _upload(logged_in_teacher, TWO_STUDENTS, "check", [cls])

    assert response.status_code == 200
    assert _usernames(db) == []
    assert _enrollments(db) == []
    page = response.get_data(as_text=True)
    assert "Spremno, bez grešaka" in page
    assert "Moj kurs" in page  # the plan is shown, but nothing is written


def test_a_rejected_file_enrolls_no_one(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)

    response = _upload(logged_in_teacher, ONE_GOOD_ONE_BAD, "import", [cls])

    assert response.status_code == 200
    assert "zato se još ništa ne uvozi" in response.get_data(as_text=True)
    assert _usernames(db) == []
    assert _enrollments(db) == []


def test_a_failure_after_the_accounts_were_inserted_rolls_back_the_enrollments_too(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cls = _my_class(db)

    def fail(conn: psycopg.Connection, usernames: list[str], ids: list[int]) -> int:
        # Runs after the accounts were inserted and before the commit.
        raise psycopg.errors.UniqueViolation("simulated")

    monkeypatch.setattr("hintrun.roster.enroll_students_by_username", fail)

    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [cls])

    assert response.status_code == 200
    assert CONFLICT_MESSAGE in response.get_data(as_text=True)
    assert _usernames(db) == []
    assert _enrollments(db) == []


def test_another_teachers_class_refuses_the_whole_request(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    theirs = _other_teachers_class(db)

    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [mine, theirs])

    assert response.status_code == 404
    assert _usernames(db) == []
    assert _enrollments(db) == []


def test_a_class_id_that_does_not_exist_is_refused_like_a_foreign_one(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [999999])

    assert response.status_code == 404
    assert _usernames(db) == []


def test_a_class_id_that_is_not_a_number_is_a_bad_request(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", ["abc"])

    assert response.status_code == 400
    assert _usernames(db) == []


def test_an_inactive_class_is_hidden_from_the_form_and_refused_when_posted(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    db.execute("UPDATE classes SET active = FALSE WHERE id = %s", (cls,))
    db.commit()

    form = logged_in_teacher.get("/roster/import").get_data(as_text=True)
    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [cls])

    assert "Moj kurs" not in form
    assert response.status_code == 200
    assert "više nije aktivan" in response.get_data(as_text=True)
    assert _usernames(db) == []
    assert _enrollments(db) == []


def test_form_lists_only_my_classes_without_a_teacher_name(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    _my_class(db)
    _other_teachers_class(db)

    page = logged_in_teacher.get("/roster/import").get_data(as_text=True)

    assert "Moj kurs" in page
    assert "Tudji kurs" not in page
    assert "Druga Nastavnica" not in page


def test_admin_sees_every_class_with_the_teacher_and_can_enroll_in_any(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    make_admin(db, teacher_id_of(db, EMAIL))
    theirs = _other_teachers_class(db)

    page = logged_in_teacher.get("/roster/import").get_data(as_text=True)
    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [theirs])

    assert "Tudji kurs" in page
    assert "Druga Nastavnica" in page  # the other teacher is named in the meta line
    assert response.status_code == 200
    assert _enrollments(db) == [("2425-3a-01", theirs), ("2425-3a-02", theirs)]


def test_class_query_parameter_preselects_a_selectable_class_only(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    theirs = _other_teachers_class(db)

    page = logged_in_teacher.get(f"/roster/import?class={mine}").get_data(as_text=True)
    foreign = logged_in_teacher.get(f"/roster/import?class={theirs}")

    assert f'value="{mine}" checked' in page
    assert foreign.status_code == 200
    assert " checked" not in foreign.get_data(as_text=True)


def test_class_page_links_to_the_import_with_that_class(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)

    page = logged_in_teacher.get(f"/teacher/class/{cls}").get_data(as_text=True)

    assert f"/roster/import?class={cls}" in page


def test_enrolling_result_never_shows_a_password(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)

    page = _upload(logged_in_teacher, TWO_STUDENTS, "import", [cls]).get_data(
        as_text=True
    )

    assert "start-4821" not in page
    assert "start-1937" not in page


def test_import_log_line_has_counts_and_no_names(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cls = _my_class(db)

    with caplog.at_level("INFO"):
        _upload(logged_in_teacher, TWO_STUDENTS, "import", [cls])

    lines = [
        r.getMessage() for r in caplog.records if "roster_imported" in r.getMessage()
    ]
    assert len(lines) == 1
    assert "students_created=2" in lines[0]
    assert "enrollments_added=2" in lines[0]
    assert "dropped=" not in lines[0]
    assert "2425-3a" not in lines[0]
    assert "Ana" not in lines[0]


# --- another teacher's student (ticket 096) ------------------------------------------


def _seed_existing_student(
    db: psycopg.Connection, username: str, class_id: int | None
) -> int:
    row = db.execute(
        "INSERT INTO students (username, name, password_hash) "
        "VALUES (%s, 'Postojeci Ucenik', 'not-a-real-hash') RETURNING id",
        (username,),
    ).fetchone()
    assert row is not None
    if class_id is not None:
        db.execute(
            "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
            (row[0], class_id),
        )
    db.commit()
    return int(row[0])


def test_another_teachers_student_refuses_the_whole_file(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    theirs = _other_teachers_class(db)
    _seed_existing_student(db, "2425-3a-02", theirs)

    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [mine])

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert NOT_YOURS_MESSAGE in page
    assert '<td data-label="Red" class="hr-num">3</td>' in page  # Marko's line
    assert "zato se još ništa ne uvozi" in page
    # Ana is new and valid, but the file is all or nothing (D31).
    assert _usernames(db) == ["2425-3a-02"]
    assert _enrollments(db) == [("2425-3a-02", theirs)]
    # D40: neither the other teacher nor their class is named.
    assert "Tudji kurs" not in page
    assert "Druga Nastavnica" not in page


def test_check_only_shows_the_same_problem_for_another_teachers_student(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    _seed_existing_student(db, "2425-3a-02", _other_teachers_class(db))

    page = _upload(logged_in_teacher, TWO_STUDENTS, "check", [mine]).get_data(
        as_text=True
    )

    assert NOT_YOURS_MESSAGE in page
    assert '<td data-label="Red" class="hr-num">3</td>' in page
    assert "Tudji kurs" not in page
    assert "Druga Nastavnica" not in page


def test_the_problem_is_in_english_too_and_names_no_one(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    _seed_existing_student(db, "2425-3a-02", _other_teachers_class(db))
    logged_in_teacher.set_cookie("lang", "en")

    page = _upload(logged_in_teacher, TWO_STUDENTS, "import", [mine]).get_data(
        as_text=True
    )

    assert NOT_YOURS_MESSAGE_EN in page
    assert NOT_YOURS_MESSAGE not in page
    assert "Tudji kurs" not in page
    assert "Druga Nastavnica" not in page
    assert _enrollments(db) == [("2425-3a-02", _class_id(db, "OTHERCLS01"))]


def test_a_student_in_no_class_cannot_be_enrolled_by_a_teacher(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    _seed_existing_student(db, "2425-3a-02", None)

    page = _upload(logged_in_teacher, TWO_STUDENTS, "import", [mine]).get_data(
        as_text=True
    )

    assert NOT_YOURS_MESSAGE in page
    assert _usernames(db) == ["2425-3a-02"]
    assert _enrollments(db) == []


def test_a_row_with_another_problem_also_shows_that_the_student_is_not_yours(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    # D31: the teacher fixes the whole file in one round.
    mine = _my_class(db)
    _seed_existing_student(db, "2425-3a-02", _other_teachers_class(db))

    page = _upload(logged_in_teacher, ONE_GOOD_ONE_BAD, "check", [mine]).get_data(
        as_text=True
    )

    assert NOT_YOURS_MESSAGE in page
    assert "Lozinka mora imati bar 8 znakova." in page


def test_my_student_from_another_class_of_mine_can_be_enrolled(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    first = _my_class(db)
    second = _my_class(db, code="MYCLASS002")
    _seed_existing_student(db, "2425-3a-02", first)

    response = _upload(logged_in_teacher, TWO_STUDENTS, "import", [second])

    assert NOT_YOURS_MESSAGE not in response.get_data(as_text=True)
    assert _enrollments(db) == [
        ("2425-3a-01", second),
        ("2425-3a-02", first),
        ("2425-3a-02", second),
    ]


def test_my_student_from_my_inactive_class_can_be_enrolled(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    old = _my_class(db)
    new = _my_class(db, code="MYCLASS002")
    _seed_existing_student(db, "2425-3a-02", old)
    db.execute("UPDATE classes SET active = FALSE WHERE id = %s", (old,))
    db.commit()

    _upload(logged_in_teacher, TWO_STUDENTS, "import", [new])

    assert ("2425-3a-02", new) in _enrollments(db)


def test_without_a_class_another_teachers_student_is_reported_as_existing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    _my_class(db)
    theirs = _other_teachers_class(db)
    _seed_existing_student(db, "2425-3a-02", theirs)

    page = _upload(logged_in_teacher, TWO_STUDENTS, "import", []).get_data(as_text=True)

    assert NOT_YOURS_MESSAGE not in page
    assert "1 postojeći učenik" in page
    assert _usernames(db) == ["2425-3a-01", "2425-3a-02"]
    assert _enrollments(db) == [("2425-3a-02", theirs)]


def test_admin_can_enroll_another_teachers_student_in_any_class(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = teacher_id_of(db, EMAIL)
    make_admin(db, me)
    mine = _my_class(db)
    theirs = _other_teachers_class(db)
    _seed_existing_student(db, "2425-3a-02", theirs)
    _seed_existing_student(db, "2425-3a-03", None)
    csv_text = TWO_STUDENTS + "2425-3a-03,Iva,Ilic,start-5555\n"

    response = _upload(logged_in_teacher, csv_text, "import", [mine])

    assert NOT_YOURS_MESSAGE not in response.get_data(as_text=True)
    assert ("2425-3a-02", mine) in _enrollments(db)
    assert ("2425-3a-03", mine) in _enrollments(db)


def _class_id(db: psycopg.Connection, code: str) -> int:
    row = db.execute("SELECT id FROM classes WHERE class_code = %s", (code,)).fetchone()
    assert row is not None
    return int(row[0])


def test_another_teachers_student_is_refused_whatever_the_letter_case_or_spaces(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    theirs = _other_teachers_class(db)
    _seed_existing_student(db, "2425-3a-02", theirs)
    csv_text = "username,firstname,lastname,password\n 2425-3A-02 ,M,J,start-1937\n"

    page = _upload(logged_in_teacher, csv_text, "import", [mine]).get_data(as_text=True)

    assert NOT_YOURS_MESSAGE in page
    assert _enrollments(db) == [("2425-3a-02", theirs)]


def test_students_imported_without_a_class_cannot_be_enrolled_by_reimporting(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    # A known cost of the safe default (ticket 096): nothing records who created an
    # account, so a student in no class is nobody's. They join with the class code.
    mine = _my_class(db)
    _upload(logged_in_teacher, TWO_STUDENTS, "import", [])

    page = _upload(logged_in_teacher, TWO_STUDENTS, "import", [mine]).get_data(
        as_text=True
    )

    assert page.count(NOT_YOURS_MESSAGE) == 2
    assert _enrollments(db) == []


def test_a_username_cell_with_a_nul_byte_is_reported_not_a_server_error(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    csv_text = "username,firstname,lastname,password\nab\x00" + "c" * 40 + ",A,B,x\n"

    response = _upload(logged_in_teacher, csv_text, "check", [mine])

    assert response.status_code == 200
    assert "Korisničko ime je duže od 30 znakova." in response.get_data(as_text=True)


@pytest.mark.parametrize(
    "read_before_the_race",
    ["find_existing_usernames", "find_students_not_taught_by"],
)
def test_a_student_created_by_someone_else_during_the_import_is_not_enrolled(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    read_before_the_race: str,
) -> None:
    # Another teacher's import creates and enrolls 2425-3a-02 right after one of our
    # two reads. Whichever read it follows, the student must not end up in my class.
    mine = _my_class(db)
    theirs = _other_teachers_class(db)
    real = getattr(roster, read_before_the_race)

    def read_then_race(*args: object) -> set[str]:
        found: set[str] = real(*args)
        if not _usernames(db):
            _seed_existing_student(db, "2425-3a-02", theirs)
        return found

    monkeypatch.setattr(roster, read_before_the_race, read_then_race)

    _upload(logged_in_teacher, TWO_STUDENTS, "import", [mine])

    assert ("2425-3a-02", mine) not in _enrollments(db)
