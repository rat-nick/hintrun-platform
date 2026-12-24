"""The assignment page: latest attempt in the box, the example test, file upload
(FR-31, FR-32, FR-34)."""

import io
import logging

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask.testing import FlaskClient
from staff_helpers import seed_assignment, seed_class_with_student, teacher_id_of
from web_helpers import EMAIL, post_form
from werkzeug.test import TestResponse

from hintrun.config import load_settings
from hintrun.student_routes import lines_label, max_submit_body_bytes
from hintrun.test_case_form import CaseRow, to_test_file

MAX_CHARS = load_settings(REPO_CONFIG).submissions.max_code_chars
HIDDEN_NAME = "HIDDEN_CASE_NAME"
HIDDEN_INPUT = "HIDDEN_CASE_INPUT"
HIDDEN_OUTPUT = "HIDDEN_CASE_OUTPUT"
HIDDEN_CASE = CaseRow(HIDDEN_NAME, True, HIDDEN_INPUT, HIDDEN_OUTPUT)
TYPED = "RAZMISLJAM"


def _seed(
    db: psycopg.Connection,
    cases: list[CaseRow],
    *,
    is_open: bool = True,
    description: str = "Saberi brojeve.\nDrugi red.",
) -> int:
    row = db.execute(
        """
        INSERT INTO assignments (class_id, title, description, test_file,
                                 time_limit_ms, memory_limit_mb, open, first_opened_at)
        SELECT id, 'Zbir', %s, %s, 1000, 64, %s, NOW() FROM classes
        WHERE class_code = 'JOINCODE01' RETURNING id
        """,
        (description, to_test_file(cases), is_open),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


@pytest.fixture
def student(logged_in_student: FlaskClient, valid_class_code: str) -> FlaskClient:
    post_form(logged_in_student, "/join-class", {"class_code": valid_class_code})
    return logged_in_student


def _submit(
    client: FlaskClient, assignment_id: int, data: dict[str, object]
) -> TestResponse:
    return post_form(client, f"/assignment/{assignment_id}/submit", data)


def _stored_codes(db: psycopg.Connection) -> list[str]:
    return [r[0] for r in db.execute("SELECT code FROM submissions ORDER BY id")]


def _upload(
    content: bytes, name: str = "resenje.py", typed: str = TYPED
) -> dict[str, object]:
    return {"code": typed, "file": (io.BytesIO(content), name)}


# --- FR-31: the example test ---


def test_the_first_visible_case_is_the_example_in_file_order(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    cases = [
        HIDDEN_CASE,
        CaseRow("prvi vidljivi", False, "\n123", "6"),
        CaseRow("drugi vidljivi", False, "9", "9"),
    ]
    page = student.get(f"/assignment/{_seed(db, cases)}").data.decode()

    assert "prvi vidljivi" in page
    # The Testovi tab lists every visible case, the example being the first (FR-91).
    assert page.index("prvi vidljivi") < page.index("drugi vidljivi")
    assert HIDDEN_NAME not in page
    # Input that starts with an empty line keeps it: the parser eats one newline after <pre>.
    assert '<pre class="hr-io__body">\n\n123\n</pre>' in page
    assert '<pre class="hr-io__body">\n6\n</pre>' in page


def test_hidden_cases_are_never_in_the_html(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    cases = [HIDDEN_CASE, CaseRow("vidljivi", False, "1", "1")]
    page = student.get(f"/assignment/{_seed(db, cases)}").data.decode()

    for secret in (HIDDEN_NAME, HIDDEN_INPUT, HIDDEN_OUTPUT):
        assert secret not in page


def test_an_assignment_with_only_hidden_cases_shows_no_example(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    page = student.get(f"/assignment/{_seed(db, [HIDDEN_CASE])}").data.decode()

    assert "Ovaj zadatak nema primer" in page
    assert "hr-io-pair" not in page
    for secret in (HIDDEN_NAME, HIDDEN_INPUT, HIDDEN_OUTPUT):
        assert secret not in page


def test_description_keeps_its_line_breaks(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    page = student.get(f"/assignment/{_seed(db, [HIDDEN_CASE])}").data.decode()

    assert '<div class="hr-md"><p>Saberi brojeve.<br />\nDrugi red.</p>' in page


def test_description_is_rendered_as_markdown_and_html_is_escaped(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    text = "# Naslov\n\n* a\n\n```\nx = 1\n```\n\n<script>alert(1)</script>"
    page = student.get(f"/assignment/{_seed(db, [HIDDEN_CASE], description=text)}")
    html = page.data.decode()

    assert "<h3>Naslov</h3>" in html
    assert "<pre><code>x = 1\n</code></pre>" in html
    assert "<script>alert(1)" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("", ""),
        ("a", "1 red"),
        ("a\n", "1 red"),
        ("a\nb", "2 reda"),
        ("\n".join("x" * 5), "5 redova"),
        ("\n".join("x" * 11), "11 redova"),
        ("\n".join("x" * 21), "21 red"),
    ],
)
def test_line_count_label_uses_serbian_plurals(text: str, label: str) -> None:
    assert lines_label(text) == label


# --- FR-34: the box starts with the latest submission ---


def test_first_visit_starts_with_an_empty_box(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    page = student.get(f"/assignment/{_seed(db, [HIDDEN_CASE])}").data.decode()

    assert 'autocorrect="off"' in page
    assert ">\n</textarea>" in page
    assert "poslednje rešenje" not in page


def test_box_starts_with_the_latest_submission_and_names_its_attempt(
    student: FlaskClient, db: psycopg.Connection, student_id: int
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])
    other = db.execute(
        "INSERT INTO students (username, name, password_hash) "
        "VALUES ('2024-1a-77', 'Other', 'x') RETURNING id"
    ).fetchone()
    assert other is not None
    for who, code in [
        (student_id, "OLDER"),
        (other[0], "SOMEONE_ELSE"),
        (student_id, "\n\tNEWER"),
    ]:
        db.execute(
            "INSERT INTO submissions (assignment_id, student_id, code) "
            "VALUES (%s, %s, %s)",
            (assignment_id, who, code),
        )
    db.commit()

    page = student.get(f"/assignment/{assignment_id}").data.decode()

    assert ">\n\n\tNEWER</textarea>" in page
    assert "OLDER" not in page and "SOMEONE_ELSE" not in page
    assert "pokušaj 2" in page


def test_after_a_refusal_the_box_shows_the_code_just_sent(
    student: FlaskClient, db: psycopg.Connection, student_id: int
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])
    db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code) "
        "VALUES (%s, %s, 'OLD')",
        (assignment_id, student_id),
    )
    db.commit()
    too_long = "\n\tx" + "y" * MAX_CHARS

    response = _submit(student, assignment_id, {"code": too_long})

    page = response.data.decode()
    assert response.status_code == 400
    assert f">\n{too_long}</textarea>" in page
    assert "OLD" not in page
    assert "<title>Greška: " in page


# --- pasted text is stored as sent ---


def test_pasted_code_is_stored_as_sent_apart_from_browser_line_breaks(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])
    sent = "\r\n\r\nif x:\r\n\tprint(1)  \r\n"

    response = _submit(student, assignment_id, {"code": sent})

    assert response.status_code == 303
    assert _stored_codes(db) == ["\n\nif x:\n\tprint(1)  \n"]


# --- FR-32: upload ---


def test_uploaded_file_is_stored_exactly_as_if_pasted(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])
    content = "\r\n\r\nfor i in range(3):\r\n\tprint('š')  \r\n\n".encode()

    response = _submit(student, assignment_id, _upload(content))

    assert response.status_code == 303
    # Same as the text box (FR-32): CRLF becomes LF; tabs, trailing spaces and
    # leading empty lines stay.
    assert _stored_codes(db) == ["\n\nfor i in range(3):\n\tprint('š')  \n\n"]


def test_a_utf8_bom_is_removed_from_an_upload(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])

    _submit(student, assignment_id, _upload(b"\xef\xbb\xbfprint(1)\n", "A.TXT"))

    assert _stored_codes(db) == ["print(1)\n"]


def test_a_chosen_file_wins_over_the_text_box(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])

    _submit(student, assignment_id, _upload(b"from_the_file", typed="from_the_box"))

    assert _stored_codes(db) == ["from_the_file"]


def test_the_file_name_is_not_stored_or_logged(
    student: FlaskClient, db: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])

    with caplog.at_level(logging.INFO):
        _submit(student, assignment_id, _upload(b"print(1)", "TajnoIme.py"))

    assert "TajnoIme" not in caplog.text
    row = db.execute("SELECT submissions::text FROM submissions").fetchone()
    assert row is not None and "TajnoIme" not in row[0]


def test_two_byte_characters_count_as_one_character_each(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])

    _submit(student, assignment_id, _upload(("š" * MAX_CHARS).encode()))

    assert _stored_codes(db) == ["š" * MAX_CHARS]


@pytest.mark.parametrize(
    ("content", "name", "message"),
    [
        (b"print(1)", "a.docx", "Fajl mora da bude .py ili .txt"),
        (b"print('\xff\xfe')", "a.py", "ne može da se pročita kao tekst"),
        (b"x" * (MAX_CHARS + 1), "a.py", "Fajl ima više od 20.000 znakova"),
        (("š" * (MAX_CHARS + 1)).encode(), "a.py", "Fajl ima više od 20.000 znakova"),
        (b" \r\n\t\n", "a.py", "U fajlu nema koda"),
        # UTF-16 without a BOM is valid UTF-8 with NULs, which PostgreSQL cannot store.
        ("print(1)".encode("utf-16-le"), "a.py", "ne može da se pročita kao tekst"),
    ],
)
def test_refused_files_say_why_keep_the_typed_text_and_write_nothing(
    student: FlaskClient,
    db: psycopg.Connection,
    content: bytes,
    name: str,
    message: str,
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])

    response = _submit(student, assignment_id, _upload(content, name))

    page = response.data.decode()
    assert response.status_code == 400
    assert message in page
    assert _stored_codes(db) == []
    assert "<title>Greška: " in page
    assert f">\n{TYPED}</textarea>" in page
    assert '<details class="hr-disclosure" open>' in page


def test_no_file_and_empty_text_is_refused(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])

    response = _submit(student, assignment_id, {"code": " \n"})

    assert response.status_code == 400
    assert "Kod je prazan" in response.data.decode()
    assert _stored_codes(db) == []


def test_a_refused_file_leaves_no_nul_in_the_box(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])

    response = _submit(student, assignment_id, _upload(b"x", "a.docx", "a\0b = 1"))

    assert response.status_code == 400
    assert "ab = 1" in response.data.decode()


def test_a_huge_upload_is_refused_before_it_is_read(
    student: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE])
    too_big = b"x" * (max_submit_body_bytes(MAX_CHARS) + 1)

    response = _submit(student, assignment_id, _upload(too_big))

    assert response.status_code == 413
    assert _stored_codes(db) == []


# --- closed assignment ---


def test_closed_assignment_shows_the_last_solution_without_a_form(
    student: FlaskClient, db: psycopg.Connection, student_id: int
) -> None:
    assignment_id = _seed(db, [HIDDEN_CASE], is_open=False)
    db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code) "
        "VALUES (%s, %s, 'print(42)')",
        (assignment_id, student_id),
    )
    db.commit()

    page = student.get(f"/assignment/{assignment_id}").data.decode()

    assert "<textarea" not in page and 'type="file"' not in page
    assert 'id="L-1"' in page and "42" in page  # highlighted by code_html
    assert "Zadatak je zatvoren" in page


# --- T-3: the teacher sees which case is the example ---


def test_the_editor_names_the_case_students_see_as_the_example(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = teacher_id_of(db, EMAIL)
    class_id, _ = seed_class_with_student(db, me, "MINE000001", "s-1")
    assignment_id = seed_assignment(
        db,
        class_id,
        to_test_file([HIDDEN_CASE, CaseRow("treci", False, "1", "1")]),
    )

    page = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}/edit/resenje")
    text = page.data.decode()

    assert "Primer u tekstu zadatka je <strong>test 2</strong>" in text
    assert text.count("Primer za učenike") == 1
