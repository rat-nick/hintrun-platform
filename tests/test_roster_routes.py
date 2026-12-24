"""The roster routes: what is written to the database, and what the page shows."""

import io

import psycopg
import pytest
from flask.testing import FlaskClient
from roster_helpers import check_file, confirm, import_file, upload_file
from web_helpers import USERNAME, csrf_token_for
from werkzeug.test import TestResponse

from hintrun.db_accounts import find_existing_usernames

TWO_STUDENTS = (
    "username,firstname,lastname,password\n"
    "2425-3a-01,Ana,Petrovic,start-4821\n"
    "2425-3a-02,Marko,Jovanovic,start-1937\n"
)
# The second row has a password that is too short, so the whole file is rejected.
ONE_GOOD_ONE_BAD = (
    "username,firstname,lastname,password\n"
    "2425-3a-01,Ana,Petrovic,start-4821\n"
    "2425-3a-02,Marko,Jovanovic,short\n"
)
CONFLICT_MESSAGE = "Neko drugi je u međuvremenu uvezao"


def _upload(client: FlaskClient, csv_text: str, mode: str) -> TestResponse:
    """Mode "check": upload and land on the preview; "import": also click "Uvezi"."""
    if mode == "import":
        return import_file(client, csv_text)
    return check_file(client, csv_text)


def _usernames(db: psycopg.Connection) -> list[str]:
    rows = db.execute("SELECT username FROM students ORDER BY username").fetchall()
    return [r[0] for r in rows]


def test_get_shows_the_upload_form(logged_in_teacher: FlaskClient) -> None:
    response = logged_in_teacher.get("/roster/import")

    assert response.status_code == 200
    assert 'name="roster"' in response.get_data(as_text=True)


def test_import_without_a_csrf_token_is_refused_and_writes_nothing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    # D32: a forged cross-site POST must not create accounts.
    response = upload_file(logged_in_teacher, TWO_STUDENTS, with_token=False)

    assert response.status_code == 400
    assert _usernames(db) == []


def test_check_mode_writes_nothing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    response = _upload(logged_in_teacher, TWO_STUDENTS, mode="check")

    assert response.status_code == 200
    assert _usernames(db) == []


def test_check_mode_shows_who_already_exists(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    _upload(logged_in_teacher, TWO_STUDENTS, mode="import")

    response = _upload(logged_in_teacher, TWO_STUDENTS, mode="check")

    # Both rows exist now, so the page must not announce new accounts.
    page = response.get_data(as_text=True)
    assert "Već je Vaš učenik" in page
    assert "Novi nalog" not in page


def test_import_mode_persists_the_students(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    response = _upload(logged_in_teacher, TWO_STUDENTS, mode="import")

    assert response.status_code == 200
    # `db` is another connection, so this sees only what the route committed.
    assert _usernames(db) == ["2425-3a-01", "2425-3a-02"]


def test_rejected_file_writes_nothing_even_in_import_mode(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    response = _upload(logged_in_teacher, ONE_GOOD_ONE_BAD, mode="import")

    assert response.status_code == 200
    assert _usernames(db) == []


def test_a_nul_byte_in_a_username_is_a_line_problem_not_a_500(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    csv_text = "username,firstname,lastname,password\nab\x00c,Ana,Ilic,start-4821\n"

    response = _upload(logged_in_teacher, csv_text, mode="import")

    assert response.status_code == 200
    assert "nevidljiv znak" in response.data.decode()
    assert _usernames(db) == []


def test_the_upload_alone_writes_no_student_even_with_the_old_import_mode(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    # Before ticket 156 mode=import wrote at once; now only "Uvezi" on the preview does.
    response = logged_in_teacher.post(
        "/roster/import",
        data={
            "roster": (io.BytesIO(TWO_STUDENTS.encode()), "roster.csv"),
            "mode": "import",
            "csrf_token": csrf_token_for(logged_in_teacher),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 303
    assert _usernames(db) == []


@pytest.mark.parametrize("mode", ["check", "import"])
def test_response_never_contains_a_password(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, mode: str
) -> None:
    response = _upload(logged_in_teacher, TWO_STUDENTS, mode=mode)

    page = response.get_data(as_text=True)
    assert "start-4821" not in page
    assert "start-1937" not in page
    assert "argon2" not in page  # nor a stored hash


def test_a_username_taken_during_the_import_writes_nothing_and_says_so(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_find_existing = find_existing_usernames

    def find_then_lose_the_race(
        conn: psycopg.Connection, usernames: list[str]
    ) -> set[str]:
        existing = real_find_existing(conn, usernames)
        # Between the lookup and the insert another import creates the first student.
        with psycopg.connect(db_url) as other:
            other.execute(
                "INSERT INTO students (username, name, password_hash) "
                "VALUES ('2425-3a-01', 'Ana Petrovic', 'x')"
            )
        return existing

    preview_url = upload_file(logged_in_teacher, TWO_STUDENTS).headers["Location"]
    monkeypatch.setattr(
        "hintrun.roster.find_existing_usernames", find_then_lose_the_race
    )

    response = confirm(logged_in_teacher, preview_url)

    assert response.status_code == 200
    assert CONFLICT_MESSAGE in response.get_data(as_text=True)
    # Only the racing import's student exists; our second row was not written.
    assert _usernames(db) == ["2425-3a-01"]


def test_anonymous_user_with_a_valid_token_cannot_import_and_gets_redirected(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    response = upload_file(anon_client, TWO_STUDENTS)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")
    assert _usernames(db) == []


def test_logged_in_student_cannot_import_and_gets_404(
    logged_in_student: FlaskClient, db: psycopg.Connection
) -> None:
    response = _upload(logged_in_student, TWO_STUDENTS, mode="import")

    assert response.status_code == 404
    assert (
        _usernames(db) == [USERNAME]
    )  # The logged_in_student fixture seeded one student; the import must add nobody else.


def test_anonymous_user_cannot_get_the_upload_form(anon_client: FlaskClient) -> None:
    response = anon_client.get("/roster/import")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")


def test_logged_in_student_cannot_get_the_upload_form(
    logged_in_student: FlaskClient,
) -> None:

    response = logged_in_student.get("/roster/import")

    assert response.status_code == 404
