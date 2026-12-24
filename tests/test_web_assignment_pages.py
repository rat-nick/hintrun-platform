"""Web assignments on the teacher form and the student page (FR-74, FR-76, ticket 059).

The tests of the SQL check itself are 058's (test_testcases.py); here the form's use of
it: what a teacher sees, and that nothing is stored when it refuses.
"""

import html
import io
import re

import psycopg
import pytest
import yaml
from conftest import REPO_CONFIG
from flask.testing import FlaskClient
from flask_apps import SHOP_EXAMPLE, SHOP_TEST_FILE
from staff_helpers import (
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from step_helpers import start_assignment, step_url
from web_helpers import EMAIL, USERNAME, log_in, post_form, seed_student, seed_teacher

from hintrun.config import load_settings
from hintrun.teacher_db import copy_assignment
from hintrun.testcases import (
    DATABASE_MAX_LENGTH,
    EMPTY_WEB_FILE,
    HttpTestFile,
    SqlCheckUnconfirmedError,
    check_database_sql,
    parse_test_file,
)
from hintrun.web_test_form import EXAMPLE_CASES, fields_from_test_file

SHOP = fields_from_test_file(SHOP_TEST_FILE)
STDIN_TEST_FILE = (
    'cases:\n  - name: prvi\n    input: "1\\n"\n    expected_output: "1\\n"\n'
)


def web_form(**overrides: object) -> dict[str, object]:
    form: dict[str, object] = {
        "kind": "http",
        "title": "Prodavnica",
        "description": "Napiši aplikaciju.",
        "reference_solution": "",
        "time_limit_ms": "2000",
        "memory_limit_mb": "64",
        "database_sql": SHOP.database,
        "cases_yaml": SHOP.cases,
        "action": "save",
    }
    form.update(overrides)
    return form


def count(db: psycopg.Connection, table: str = "assignments") -> int:
    row = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()  # noqa: S608
    assert row is not None
    return int(row[0])


def stored_test_file(db: psycopg.Connection) -> str:
    row = db.execute("SELECT test_file FROM assignments").fetchone()
    assert row is not None
    return str(row[0])


@pytest.fixture
def class_id(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    class_id, _ = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "WEBCLASS01", "s-1"
    )
    return class_id


def new_url(class_id: int) -> str:
    return f"/teacher/class/{class_id}/assignments/new"


def save(client: FlaskClient, class_id: int, **overrides: object) -> tuple[int, str]:
    response = post_form(
        client,
        new_url(class_id),
        web_form(**overrides),
        content_type="multipart/form-data",
    )
    return response.status_code, response.get_data(as_text=True)


# --- the form: kinds --------------------------------------------------------------------


def test_a_new_assignment_chooses_its_kind_on_step_one(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    page = logged_in_teacher.get(new_url(class_id)).get_data(as_text=True)
    assert 'name="kind" value="stdin" checked' in page
    assert 'name="kind" value="http"' in page and "Veb aplikacija (Flask)" in page
    assert 'name="case-0-name"' not in page and 'id="sql"' not in page

    web_id = start_assignment(logged_in_teacher, class_id, kind="http")

    two = logged_in_teacher.get(step_url(web_id, "resenje")).get_data(as_text=True)
    assert 'name="database_sql"' in two and 'name="cases_yaml"' in two
    assert 'name="case-0-name"' not in two
    # A web assignment starts at the web profile's limits (config.toml), not stdin's.
    three = logged_in_teacher.get(step_url(web_id, "podesavanja")).get_data(
        as_text=True
    )
    assert 'name="time_limit_ms" value="2000"' in three
    assert 'name="memory_limit_mb" value="64"' in three
    assert "64 MB" in three


def test_pasted_sql_and_yaml_are_stored_as_one_checked_test_file(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    status, _ = save(logged_in_teacher, class_id)

    assert status == 303
    parsed = parse_test_file(stored_test_file(db))
    assert isinstance(parsed, HttpTestFile)
    assert parsed.database == SHOP.database
    assert len(parsed.cases) == 6
    row = db.execute(
        "SELECT reference_language, time_limit_ms, memory_limit_mb FROM assignments"
    ).fetchone()
    assert row == ("flask", 2000, 64)


def test_an_uploaded_sql_file_replaces_the_typed_sql(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    uploaded = (
        "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password TEXT);\n"
    )
    uploaded += "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT, price REAL);\n"
    status, _ = save(
        logged_in_teacher,
        class_id,
        database_sql="nonsense that would not run",
        database_file=(io.BytesIO(uploaded.encode()), "baza.sql"),
    )

    assert status == 303
    parsed = parse_test_file(stored_test_file(db))
    assert isinstance(parsed, HttpTestFile)
    assert parsed.database == uploaded


# --- the form: refusals, nothing stored -------------------------------------------------


def test_a_yaml_with_a_database_is_refused_with_a_pointer_to_the_sql_field(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    whole = yaml.safe_load(SHOP_TEST_FILE)
    status, page = save(logged_in_teacher, class_id, cases_yaml=yaml.safe_dump(whole))

    assert status == 400
    assert "ključ „database”" in page
    assert "SQL baze" in page
    assert count(db) == 0


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("CREATE TABL users (id INTEGER);", "syntax error"),
        ("ATTACH DATABASE '/tmp/x.db' AS other;", "ATTACH"),
    ],
    ids=["syntax error", "attach"],
)
def test_a_sql_that_does_not_pass_the_check_is_shown_and_nothing_is_stored(
    logged_in_teacher: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    sql: str,
    message: str,
) -> None:
    status, page = save(logged_in_teacher, class_id, database_sql=sql)

    assert status == 400
    assert "SQL baze nije prošao proveru" in page
    assert message in page
    assert 'href="#sql"' in page
    assert count(db) == 0


def test_a_sql_that_never_ends_is_stopped_and_not_stored(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    forever = (
        "CREATE TABLE users (id INTEGER, username TEXT, password TEXT);"
        "CREATE TABLE items (n INTEGER);"
        "CREATE TABLE big AS WITH RECURSIVE c(x) AS "
        "(SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c;"
    )

    status, page = save(logged_in_teacher, class_id, database_sql=forever)

    assert status == 400
    assert "Pokušajte ponovo" in page or "nije prošao proveru" in page
    assert count(db) == 0


def test_a_db_check_query_that_does_not_fit_the_sql_is_refused(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    status, page = save(
        logged_in_teacher,
        class_id,
        database_sql="CREATE TABLE other (id INTEGER);",
    )

    assert status == 400
    # The query is in the cases: its message is at the cases field, not the SQL's.
    assert "Upit u „db_check” ne radi" in page
    assert 'href="#testovi-yaml"' in page
    assert 'href="#sql"' not in page
    assert "no such table" in page
    assert count(db) == 0


def test_cases_that_do_not_pass_parse_test_file_show_its_message(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    status, page = save(
        logged_in_teacher, class_id, cases_yaml="cases:\n  - name: bez koraka\n"
    )

    assert status == 400
    assert "Testovi nisu ispravni" in page
    assert "steps" in page
    assert 'href="#testovi-yaml"' in page
    assert count(db) == 0


def test_a_yaml_that_is_not_yaml_is_refused(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    status, page = save(logged_in_teacher, class_id, cases_yaml="cases: [unclosed")

    assert status == 400
    assert "nisu ispravan YAML" in page
    assert count(db) == 0


def test_half_empty_fields_are_refused_and_untouched_ones_mean_no_tests_yet(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    status, page = save(logged_in_teacher, class_id, database_sql="")
    assert status == 400
    assert "Unesite SQL baze" in page
    status, page = save(logged_in_teacher, class_id, cases_yaml="")
    assert status == 400
    assert "Unesite testove u YAML-u" in page
    assert count(db) == 0

    status, _ = save(logged_in_teacher, class_id, database_sql="", cases_yaml="")

    assert status == 303
    assert stored_test_file(db) == EMPTY_WEB_FILE


def test_an_upload_that_is_not_utf8_is_refused(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    status, page = save(
        logged_in_teacher,
        class_id,
        database_file=(io.BytesIO("šema".encode("utf-16")), "baza.sql"),
    )

    assert status == 400
    assert "UTF-8" in page
    assert count(db) == 0


def test_an_upload_over_the_character_limit_is_refused_like_a_typed_one(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    too_long = "-- " + "x" * DATABASE_MAX_LENGTH + "\nCREATE TABLE users (id INTEGER);"
    status, page = save(
        logged_in_teacher,
        class_id,
        database_file=(io.BytesIO(too_long.encode()), "baza.sql"),
    )
    typed_status, typed_page = save(logged_in_teacher, class_id, database_sql=too_long)

    assert status == typed_status == 400
    assert 'href="#sql-fajl"' in page  # an upload's own code, on the file input
    assert 'href="#sql"' in typed_page
    assert "Fajl je predugačak" in page
    assert "predugačak" in page
    assert "predugačak" in typed_page
    assert count(db) == 0


def test_an_upload_that_is_not_a_sql_file_is_refused(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    status, page = save(
        logged_in_teacher,
        class_id,
        database_file=(io.BytesIO(b"CREATE TABLE a (b);"), "baza.exe"),
    )

    assert status == 400
    assert "nastavak .sql" in page
    assert count(db) == 0


def test_a_stdin_posted_to_a_form_without_a_web_profile_is_not_a_web_file(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    # A hand-made kind is stdin: the row editor's rules apply.
    response = post_form(
        logged_in_teacher,
        new_url(class_id),
        {
            "kind": "nonsense",
            "title": "T",
            "description": "D",
            "time_limit_ms": "1000",
            "memory_limit_mb": "64",
            "case_count": "1",
            "case-0-name": "a",
            "case-0-input": "1",
            "case-0-expected": "1",
            "action": "save",
        },
    )

    assert response.status_code == 303
    assert "kind" not in yaml.safe_load(stored_test_file(db))


# --- editing and locking ----------------------------------------------------------------


def make_web_assignment(db: psycopg.Connection, class_id: int) -> int:
    return seed_assignment(db, class_id, SHOP_TEST_FILE)


def test_editing_a_web_assignment_opens_both_fields_filled_in(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = make_web_assignment(db, class_id)

    page = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}/edit/resenje")
    text = page.get_data(as_text=True)

    assert page.status_code == 200
    assert "CREATE TABLE users" in text
    assert "kljuc i limit" in text
    assert 'name="cases_yaml"' in text
    assert "database:" not in text.split('name="cases_yaml"')[1].split("</textarea>")[0]


def test_saving_changed_sql_updates_the_test_file(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = make_web_assignment(db, class_id)
    extra_row = "INSERT INTO items (name, price) VALUES ('torba', 9);\n"
    changed = f"{SHOP.database}{extra_row}"

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit",
        web_form(database_sql=changed),
        content_type="multipart/form-data",
    )

    assert response.status_code == 303
    parsed = parse_test_file(stored_test_file(db))
    assert isinstance(parsed, HttpTestFile)
    assert parsed.database == changed


def test_an_edit_with_a_broken_sql_stores_nothing(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = make_web_assignment(db, class_id)
    before = stored_test_file(db)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit",
        web_form(database_sql="CREATE TABL x;", title="Novi naslov"),
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert stored_test_file(db) == before
    row = db.execute("SELECT title FROM assignments").fetchone()
    assert row == ("Zbir",)


def test_both_fields_are_locked_once_there_are_submissions(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = make_web_assignment(db, class_id)
    student = seed_student(db, username="s-2")
    seed_submission(db, assignment_id, student)
    before = stored_test_file(db)

    page = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}/edit/resenje")
    text = page.get_data(as_text=True)
    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{assignment_id}/edit",
        web_form(database_sql="CREATE TABLE x (id INTEGER);", cases_yaml="nonsense"),
        content_type="multipart/form-data",
    )

    assert "Testovi su zaključani" in text
    assert "CREATE TABLE users" in text
    assert 'name="database_sql"' not in text
    assert 'name="cases_yaml"' not in text
    assert response.status_code == 303  # the title and limits can still change
    assert stored_test_file(db) == before


# --- copying ----------------------------------------------------------------------------


def test_a_copy_of_a_web_assignment_has_its_test_file_and_opens_on_the_form(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    source = make_web_assignment(db, class_id)

    response = post_form(
        logged_in_teacher,
        f"/teacher/assignment/{source}/copy",
        {"class_id": str(class_id)},
    )

    assert response.status_code == 303
    rows = db.execute("SELECT id, test_file FROM assignments ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0][1] == rows[1][1]
    assert response.headers["Location"].endswith(f"/assignment/{rows[1][0]}/edit/tekst")
    page = logged_in_teacher.get(
        response.headers["Location"].replace("/edit/tekst", "/edit/resenje")
    )
    assert page.status_code == 200
    assert "CREATE TABLE users" in page.get_data(as_text=True)


def test_copy_assignment_copies_the_web_file(
    class_id: int, db: psycopg.Connection
) -> None:
    source = make_web_assignment(db, class_id)

    copy_id = copy_assignment(db, source, class_id)

    row = db.execute(
        "SELECT test_file FROM assignments WHERE id = %s", (copy_id,)
    ).fetchone()
    assert row == (SHOP_TEST_FILE,)


# --- the student's page (FR-76) ---------------------------------------------------------


@pytest.fixture
def student_page_client(
    anon_client: FlaskClient, db: psycopg.Connection
) -> FlaskClient:
    class_id = seed_class_with_student(db, seed_teacher(db), "WEBCLASS02", USERNAME)[0]
    db.execute("UPDATE classes SET languages = '{}' WHERE id = %s", (class_id,))
    db.commit()
    assert log_in(anon_client, USERNAME).status_code == 302
    return anon_client


def class_of(db: psycopg.Connection) -> int:
    row = db.execute("SELECT id FROM classes").fetchone()
    assert row is not None
    return int(row[0])


def test_a_web_assignment_page_shows_the_database_and_a_download(
    student_page_client: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_of(db), SHOP_TEST_FILE)

    page = student_page_client.get(f"/assignment/{assignment_id}").get_data(
        as_text=True
    )

    # The SQL is highlighted, so its words sit in spans: look at the text.
    assert "CREATE TABLE items" in re.sub(r"<[^>]+>", "", page)
    assert f"/assignment/{assignment_id}/schema.sql" in page
    # A command that works in PowerShell too: no `<` redirection, Python not sqlite3.
    assert "sqlite3.connect('app.db').executescript(" in page
    assert "app.db &lt; schema.sql" not in page
    # The first visible case is the example (FR-31); the Testovi tab lists every
    # visible case (FR-91). A hidden case never reaches the student.
    assert "prijava pa profil" in page
    assert "kljuc i limit" in page
    assert "bez kljuca" not in page
    assert "Ovaj zadatak nema primer" not in page


def test_a_stdin_assignment_page_shows_neither(
    student_page_client: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_of(db), STDIN_TEST_FILE)

    page = student_page_client.get(f"/assignment/{assignment_id}").get_data(
        as_text=True
    )
    download = student_page_client.get(f"/assignment/{assignment_id}/schema.sql")

    assert "schema.sql" not in page
    assert "Baza podataka" not in page
    assert download.status_code == 404


def test_the_schema_download_is_the_database_sql_as_a_file(
    student_page_client: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_of(db), SHOP_TEST_FILE)

    download = student_page_client.get(f"/assignment/{assignment_id}/schema.sql")

    assert download.status_code == 200
    assert download.get_data(as_text=True) == SHOP.database
    assert 'filename="schema.sql"' in download.headers["Content-Disposition"]
    assert download.mimetype == "text/plain"


def test_the_schema_download_is_only_for_students_who_can_see_the_assignment(
    student_page_client: FlaskClient, db: psycopg.Connection
) -> None:
    mine = class_of(db)
    other_class = db.execute(
        "INSERT INTO classes (teacher_id, name, class_code) "
        "SELECT teacher_id, 'Drugi', 'WEBCLASS03' FROM classes RETURNING id"
    ).fetchone()
    assert other_class is not None
    foreign = seed_assignment(db, int(other_class[0]), SHOP_TEST_FILE)
    archived = seed_assignment(db, mine, SHOP_TEST_FILE)
    db.execute(
        "UPDATE assignments SET archived_at = NOW(), open = FALSE WHERE id = %s",
        (archived,),
    )
    db.commit()

    statuses = [
        student_page_client.get(f"/assignment/{foreign}/schema.sql").status_code,
        student_page_client.get(f"/assignment/{archived}/schema.sql").status_code,
        student_page_client.get("/assignment/99999/schema.sql").status_code,
    ]

    assert statuses == [404, 404, 404]


def test_an_anonymous_visitor_cannot_download_the_schema(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    class_id, _ = seed_class_with_student(db, seed_teacher(db), "WEBCLASS04", USERNAME)
    assignment_id = seed_assignment(db, class_id, SHOP_TEST_FILE)

    response = anon_client.get(f"/assignment/{assignment_id}/schema.sql")

    assert response.status_code == 302
    assert "CREATE TABLE" not in response.get_data(as_text=True)


# --- the seeded example -----------------------------------------------------------------


def test_the_seeded_example_passes_the_form_and_the_sql_check(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    parsed = parse_test_file((SHOP_EXAMPLE / "tests.yaml").read_text())
    assert isinstance(parsed, HttpTestFile)
    check_database_sql(parsed, timeout_s=1.0)

    status, _ = save(logged_in_teacher, class_id)

    assert status == 303
    assert parse_test_file(stored_test_file(db)) == parsed
    assert (SHOP_EXAMPLE / "description.md").read_text().strip() != ""


def test_a_check_that_could_not_finish_does_not_blame_the_sql(
    logged_in_teacher: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def out_of_time(*args: object, **kwargs: object) -> None:
        raise SqlCheckUnconfirmedError("timed out")

    monkeypatch.setattr("hintrun.web_test_form.check_database_sql", out_of_time)

    status, page = save(logged_in_teacher, class_id)

    assert status == 400
    assert "Pokušajte ponovo" in page
    assert "nije prošao proveru" not in page
    assert count(db) == 0


def test_an_upload_of_far_too_many_bytes_is_refused_on_the_file_input(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    huge = b"-" * (DATABASE_MAX_LENGTH * 4 + 10)
    status, page = save(
        logged_in_teacher, class_id, database_file=(io.BytesIO(huge), "baza.sql")
    )

    assert status == 400
    assert 'href="#sql-fajl"' in page
    assert count(db) == 0


# --- the profile's numbers and label come from config ------------------------------------


def test_the_form_takes_label_memory_and_file_limit_from_the_code(
    logged_in_teacher: FlaskClient,
    class_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = load_settings(REPO_CONFIG)
    flask = settings.languages["flask"].model_copy(
        update={
            "label": "Pekara",
            "default_memory_limit_mb": 96,
            "default_time_limit_ms": 99_999_999,
        }
    )
    changed = settings.model_copy(
        update={"languages": {**settings.languages, "flask": flask}}
    )
    monkeypatch.setattr("hintrun.teacher_routes.get_settings", lambda: changed)

    first = logged_in_teacher.get(new_url(class_id)).get_data(as_text=True)
    web_id = start_assignment(logged_in_teacher, class_id, kind="http")
    page = logged_in_teacher.get(step_url(web_id, "podesavanja")).get_data(as_text=True)

    assert "Veb aplikacija (Pekara)" in first
    assert "Veb aplikacija (Flask)" not in first
    assert "ispod 96 MB" in page
    assert 'name="memory_limit_mb" value="96"' in page
    # A default above the sandbox's maximum is cut to it.
    assert f'name="time_limit_ms" value="{changed.sandbox.timeout_s * 1000}"' in page


# --- ticket 062: the example, the SQL editor, the copy button ---------------------------


def box(page: str, name: str) -> str:
    """The text inside the textarea called `name`, as the browser would show it."""
    inner = page.split(f'name="{name}"')[1].split("</textarea>")[0]
    return html.unescape(inner.split(">", 1)[1]).lstrip("\n")


def test_a_switched_form_starts_from_the_example_and_the_sql_is_an_editor(
    logged_in_teacher: FlaskClient, class_id: int
) -> None:
    web_id = start_assignment(logged_in_teacher, class_id, kind="http")
    page = logged_in_teacher.get(step_url(web_id, "resenje")).get_data(as_text=True)

    assert box(page, "cases_yaml") == EXAMPLE_CASES
    assert box(page, "database_sql") == ""
    assert "data-teacher-editor" in page and 'data-lang="sql"' in page
    assert f'data-max="{DATABASE_MAX_LENGTH}"' in page


def test_the_example_is_real_yaml_that_passes_with_a_fitting_schema(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    schema = (
        "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL);\n"
        "INSERT INTO users (username) VALUES ('ana');\n"
    )
    status, _ = save(
        logged_in_teacher, class_id, database_sql=schema, cases_yaml=EXAMPLE_CASES
    )

    assert status == 303
    assert count(db) == 1


def test_the_example_never_replaces_what_the_teacher_has(
    logged_in_teacher: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    # An emptied field stays empty after an error redraw.
    status, page = save(logged_in_teacher, class_id, cases_yaml="")
    assert status == 400
    assert box(page, "cases_yaml") == ""

    # A stored assignment shows its own cases.
    save(logged_in_teacher, class_id)
    row = db.execute("SELECT id FROM assignments").fetchone()
    assert row is not None
    edit = logged_in_teacher.get(step_url(int(row[0]), "resenje"))
    assert box(edit.get_data(as_text=True), "cases_yaml") == SHOP.cases


def test_the_schema_block_has_a_copy_button_and_a_stdin_page_has_no_block(
    student_page_client: FlaskClient, db: psycopg.Connection
) -> None:
    web_id = seed_assignment(db, class_of(db), SHOP_TEST_FILE)
    stdin_id = seed_assignment(db, class_of(db), STDIN_TEST_FILE)

    web_page = student_page_client.get(f"/assignment/{web_id}").get_data(as_text=True)
    stdin_page = student_page_client.get(f"/assignment/{stdin_id}").get_data(
        as_text=True
    )

    schema_block = web_page.split("schema.sql</span>")[1].split("</pre>")[0]
    assert "data-copy" in schema_block
    assert "schema.sql" not in stdin_page


def test_the_students_schema_block_is_highlighted_and_its_text_is_the_stored_sql(
    student_page_client: FlaskClient, db: psycopg.Connection
) -> None:
    web_id = seed_assignment(db, class_of(db), SHOP_TEST_FILE)

    page = student_page_client.get(f"/assignment/{web_id}").get_data(as_text=True)

    pre = page.split("schema.sql</span>")[1].split("</pre>")[0]
    pre = pre[pre.index('<pre class="hr-io__body">') :]
    assert '<span class="sql-k">CREATE</span>' in pre
    assert 'class="sql-s1"' in pre  # 'ana'
    assert 'id="L-' not in pre  # no ids that could repeat the code view's
    text = html.unescape(re.sub(r"<[^>]+>", "", pre.split(">", 1)[1]))
    assert text == SHOP.database
    # The copy button's text: the block's text content (copy.js).
    assert "sql-k" in page and "CREATE TABLE items" in text
