"""Classes allow languages, students pick one per submission (FR-52 to FR-54, ticket 030).

The repo config has one profile (Python), and then no page mentions languages. These
tests run the app with a second, made-up profile ("fakelang": the Python profile with
another label, no upload endings of its own and no highlighting), which is what the
picker needs; `languages` is parametrized back to Python only where the pilot UI must
stay as it was.
"""

import io
import logging

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask import Flask
from flask.testing import FlaskClient
from flask_apps import SHOP_TEST_FILE
from pydantic import ValidationError
from web_helpers import (
    EMAIL,
    USERNAME,
    log_in,
    post_form,
    seed_class,
    seed_student,
    seed_teacher,
)

from hintrun.app import create_app
from hintrun.code_view import code_html
from hintrun.config import Settings, load_settings
from hintrun.db_hints import solving_attempt
from hintrun.languages import (
    allowed_languages,
    configured_names,
    read_class_languages,
    starting_language,
)
from hintrun.teacher_db import copy_assignment
from hintrun.testcases import TestKind

TWO = ["python", "fakelang"]
TEST_FILE = 'cases:\n  - name: prvi\n    input: "1\\n"\n    expected_output: "1\\n"\n'


def settings_with(languages: list[str]) -> Settings:
    """The repo config with exactly these profiles, in this order."""
    settings = load_settings(REPO_CONFIG)
    python = settings.languages["python"]
    made_up = {"label": "", "upload_extensions": [], "highlight": ""}
    profiles = {
        name: settings.languages.get(name)
        or python.model_copy(update={**made_up, "label": name})
        for name in languages
    }
    return settings.model_copy(update={"languages": profiles})


@pytest.fixture
def languages() -> list[str]:
    return TWO


@pytest.fixture
def app(db_url: str, monkeypatch: pytest.MonkeyPatch, languages: list[str]) -> Flask:
    monkeypatch.setenv("DATABASE_URL", db_url)
    return create_app(settings_with(languages))


def one_value(db: psycopg.Connection, query: str, *params: object) -> object:
    row = db.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def seed_assignment(
    db: psycopg.Connection,
    class_id: int,
    *,
    reference_language: str = "python",
) -> int:
    row = db.execute(
        """
        INSERT INTO assignments (
            class_id, title, description, test_file, reference_solution,
            reference_language, time_limit_ms, memory_limit_mb, open
        )
        VALUES (%s, 'Zbir', 'Saberi.', %s, 'print(1)', %s, 1000, 64, TRUE)
        RETURNING id
        """,
        (class_id, TEST_FILE, reference_language),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def seed_submission(
    db: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    language: str,
    outcome: str | None = None,
) -> int:
    row = db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, language, status, "
        "finished_at) VALUES (%s, %s, 'print(1)', %s, 'done', NOW()) RETURNING id",
        (assignment_id, student_id, language),
    ).fetchone()
    assert row is not None
    if outcome is not None:
        db.execute(
            "INSERT INTO test_results "
            "(submission_id, test_name, outcome, output, duration_ms, hidden) "
            "VALUES (%s, 'prvi', %s, '1', 5, FALSE)",
            (row[0], outcome),
        )
    db.commit()
    return int(row[0])


def set_languages(db: psycopg.Connection, class_id: int, names: list[str]) -> None:
    db.execute("UPDATE classes SET languages = %s WHERE id = %s", (names, class_id))
    db.commit()


@pytest.fixture
def class_id(db: psycopg.Connection) -> int:
    return seed_class(db, seed_teacher(db))


@pytest.fixture
def student(db: psycopg.Connection, class_id: int) -> int:
    student_id = seed_student(db)
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
        (student_id, class_id),
    )
    db.commit()
    return student_id


@pytest.fixture
def student_client(anon_client: FlaskClient, student: int) -> FlaskClient:
    assert log_in(anon_client, USERNAME).status_code == 302
    return anon_client


@pytest.fixture
def teacher_client(anon_client: FlaskClient, class_id: int) -> FlaskClient:
    assert log_in(anon_client, EMAIL).status_code == 302
    return anon_client


def submit(
    client: FlaskClient, assignment_id: int, **fields: object
) -> tuple[int, str]:
    data = {"code": "print(1)\n", **fields}
    response = post_form(
        client,
        f"/assignment/{assignment_id}/submit",
        data,
        content_type="multipart/form-data",
    )
    return response.status_code, response.get_data(as_text=True)


# --- schema --------------------------------------------------------------------------


def test_new_rows_default_to_python_and_every_language(
    db: psycopg.Connection, class_id: int, student: int
) -> None:
    # Existing rows get the same defaults when the migration adds the columns.
    assignment_id = seed_assignment(db, class_id)
    db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code) VALUES (%s, %s, 'x')",
        (assignment_id, student),
    )
    db.execute(
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb) VALUES (%s, 't', 'd', 'f', 1, 1)",
        (class_id,),
    )
    assert one_value(db, "SELECT languages FROM classes WHERE id = %s", class_id) == []
    assert one_value(db, "SELECT language FROM submissions") == "python"
    assert (
        one_value(
            db, "SELECT reference_language FROM assignments ORDER BY id DESC LIMIT 1"
        )
        == "python"
    )


@pytest.mark.parametrize(
    ("table", "column"),
    [("submissions", "language"), ("assignments", "reference_language")],
)
def test_the_schema_refuses_a_malformed_language_name(
    db: psycopg.Connection, class_id: int, student: int, table: str, column: str
) -> None:
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student, "python")
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        db.execute(
            psycopg.sql.SQL("UPDATE {} SET {} = 'Python; DROP'").format(
                psycopg.sql.Identifier(table), psycopg.sql.Identifier(column)
            )
        )
    assert exc.value.diag.constraint_name is not None
    assert exc.value.diag.constraint_name.endswith("language_format")


@pytest.mark.parametrize(
    "names", [["Python"], ["a,b"], ["python", None], [""], ["x" * 33]]
)
def test_the_schema_refuses_malformed_class_languages(
    db: psycopg.Connection, class_id: int, names: list[str | None]
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation) as exc:
        db.execute("UPDATE classes SET languages = %s WHERE id = %s", (names, class_id))
    assert exc.value.diag.constraint_name == "classes_languages_format"


def test_the_schema_takes_well_formed_class_languages(
    db: psycopg.Connection, class_id: int
) -> None:
    for names in [[], ["python"], ["python", "nasm", "c-99", "x" * 32]]:
        set_languages(db, class_id, names)
        assert (
            one_value(db, "SELECT languages FROM classes WHERE id = %s", class_id)
            == names
        )


# --- configuration and the helper -----------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"label": ""},
        {"upload_extensions": ["py"]},
        {"upload_extensions": [".PY"]},
        {"upload_extensions": [".py", ".py"]},
        {"upload_extensions": [".txt"]},
        {"highlight": "cobol"},
    ],
)
def test_the_config_refuses_a_bad_profile_display(change: dict[str, object]) -> None:
    python = load_settings(REPO_CONFIG).languages["python"]
    with pytest.raises(ValidationError):
        type(python).model_validate({**python.model_dump(), **change})


def test_the_committed_python_profile_says_how_pages_show_it() -> None:
    python = load_settings(REPO_CONFIG).languages["python"]
    assert python.label == "Python"
    assert python.upload_extensions == [".py"]
    assert python.highlight == "python"


def test_a_profile_needs_a_label() -> None:
    python = load_settings(REPO_CONFIG).languages["python"]
    data = python.model_dump()
    del data["label"]
    with pytest.raises(ValidationError, match="label"):
        type(python).model_validate(data)


def test_an_empty_class_list_allows_every_configured_language() -> None:
    settings = settings_with(TWO)
    assert [lang.name for lang in allowed_languages(settings, [])] == TWO
    # In configured order, whatever the stored order.
    both = allowed_languages(settings, ["fakelang", "python"])
    assert [lang.name for lang in both] == TWO
    assert [lang.name for lang in allowed_languages(settings, ["fakelang"])] == [
        "fakelang"
    ]


def test_a_class_left_without_a_configured_language_allows_all() -> None:
    settings = settings_with(["python"])
    assert [lang.name for lang in allowed_languages(settings, ["gone"])] == ["python"]


def test_the_class_form_accepts_only_configured_names() -> None:
    settings = settings_with(TWO)
    assert read_class_languages(settings, ["fakelang", "python"]) == TWO
    assert read_class_languages(settings, []) == []
    assert read_class_languages(settings, ["python", "cobol"]) is None


def test_the_picker_starts_at_the_latest_language_if_still_allowed() -> None:
    allowed = allowed_languages(settings_with(TWO), [])
    assert starting_language(allowed, "fakelang").name == "fakelang"
    assert starting_language(allowed, None).name == "python"
    assert starting_language(allowed, "gone").name == "python"


def test_read_only_code_is_plain_text_in_a_language_without_highlighting() -> None:
    assert 'class="nb"' in str(code_html("print(1)\n", "python"))
    assert "<span class=" not in str(code_html("print(1)\n", "")).replace(
        '<span id="L-1">', ""
    )


# --- FR-52: the class page --------------------------------------------------------------


@pytest.mark.parametrize("languages", [["python"]])
def test_with_one_language_the_class_page_says_nothing_about_languages(
    teacher_client: FlaskClient, class_id: int
) -> None:
    page = teacher_client.get(f"/teacher/class/{class_id}").get_data(as_text=True)
    assert "Jezici" not in page
    assert 'name="language"' not in page


def test_the_class_page_offers_every_configured_language(
    teacher_client: FlaskClient, class_id: int
) -> None:
    page = teacher_client.get(f"/teacher/class/{class_id}/podesavanja").get_data(
        as_text=True
    )
    assert 'type="checkbox" name="language" value="python"' in page
    assert 'type="checkbox" name="language" value="fakelang"' in page
    # Nothing stored: no box checked, and the page says every language is allowed.
    assert "checked" not in page.split('id="jezici-h"')[1].split("</form>")[0]
    assert "Sada: Python, fakelang." in page


def test_the_teacher_saves_the_class_languages(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/languages",
        {"language": ["fakelang"]},
    )

    assert response.status_code == 303
    stored = one_value(db, "SELECT languages FROM classes WHERE id = %s", class_id)
    assert stored == ["fakelang"]
    page = teacher_client.get(response.headers["Location"]).get_data(as_text=True)
    assert "Jezici su sačuvani" in page
    assert 'value="fakelang" checked' in page


def test_no_box_checked_stores_the_empty_list_that_allows_all(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    set_languages(db, class_id, ["fakelang"])

    post_form(teacher_client, f"/teacher/class/{class_id}/languages", {})

    assert one_value(db, "SELECT languages FROM classes WHERE id = %s", class_id) == []


def test_an_unknown_language_is_refused_and_nothing_changes(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/languages",
        {"language": ["python", "cobol"]},
    )

    assert response.status_code == 400
    assert one_value(db, "SELECT languages FROM classes WHERE id = %s", class_id) == []


def test_another_teacher_cannot_set_the_languages(
    anon_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    seed_teacher(db, email="drugi@example.com")
    log_in(anon_client, "drugi@example.com")

    response = post_form(
        anon_client, f"/teacher/class/{class_id}/languages", {"language": ["python"]}
    )

    assert response.status_code == 404
    assert one_value(db, "SELECT languages FROM classes WHERE id = %s", class_id) == []


def test_an_admin_sets_the_languages_of_any_class(
    anon_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    seed_teacher(db, email="admin@example.com")
    db.execute("UPDATE teachers SET is_admin = TRUE WHERE email = 'admin@example.com'")
    db.commit()
    log_in(anon_client, "admin@example.com")

    response = post_form(
        anon_client, f"/teacher/class/{class_id}/languages", {"language": ["python"]}
    )

    assert response.status_code == 303
    stored = one_value(db, "SELECT languages FROM classes WHERE id = %s", class_id)
    assert stored == ["python"]


# --- FR-53: the student's picker ---------------------------------------------------------


@pytest.mark.parametrize("languages", [["python"]])
def test_with_one_language_the_assignment_page_has_no_picker(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    page = student_client.get(f"/assignment/{assignment_id}").get_data(as_text=True)
    assert 'name="language"' not in page
    assert "Jezik" not in page
    # The pilot wording stays.
    assert 'accept=".py,.txt"' in page
    assert "Imaš fajl iz IDLE-a?" in page


def test_a_class_allowing_one_of_two_languages_shows_no_picker(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    set_languages(db, class_id, ["fakelang"])
    assignment_id = seed_assignment(db, class_id)

    page = student_client.get(f"/assignment/{assignment_id}").get_data(as_text=True)

    assert 'name="language"' not in page
    assert 'data-lang=""' in page  # the editor highlights nothing
    assert 'accept=".txt"' in page


def test_the_picker_starts_at_the_first_allowed_language(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)

    page = student_client.get(f"/assignment/{assignment_id}").get_data(as_text=True)

    assert '<select class="hr-select" id="language" name="language"' in page
    assert (
        'value="python" data-highlight="python" data-accept=".py,.txt" data-accept-text=".py ili .txt" selected'
        in (page)
    )
    assert (
        'value="fakelang" data-highlight="" data-accept=".txt" data-accept-text=".txt">'
        in page
    )


def test_the_picker_starts_at_the_latest_submission_language(
    student_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student, "fakelang")

    page = student_client.get(f"/assignment/{assignment_id}").get_data(as_text=True)

    assert 'data-accept=".txt" data-accept-text=".txt" selected' in page
    assert "data-student-editor" in page
    assert ' data-lang="" data-exit-text=' in page


def test_a_submission_stores_the_chosen_language(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)

    status, _ = submit(student_client, assignment_id, language="fakelang")

    assert status == 303
    assert one_value(db, "SELECT language FROM submissions") == "fakelang"


def test_a_form_without_a_language_uses_where_the_picker_would_start(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    set_languages(db, class_id, ["fakelang"])
    assignment_id = seed_assignment(db, class_id)

    status, _ = submit(student_client, assignment_id)

    assert status == 303
    assert one_value(db, "SELECT language FROM submissions") == "fakelang"


@pytest.mark.parametrize("posted", ["python", "cobol"])
def test_a_language_the_class_does_not_allow_is_refused(
    student_client: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    posted: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A page from before the teacher narrowed the class to fakelang. The page that
    # comes back has no picker, so it says what happened instead of "pick another".
    set_languages(db, class_id, ["fakelang"])
    assignment_id = seed_assignment(db, class_id)

    with caplog.at_level(logging.INFO):
        status, page = submit(student_client, assignment_id, language=posted)

    assert status == 400
    assert "Nastavnik je u međuvremenu promenio jezike ovog kursa" in page
    assert "Rešenje se sada predaje kao fakelang." in page
    assert 'name="language"' not in page
    assert "print(1)" in page  # the code is kept
    assert one_value(db, "SELECT COUNT(*) FROM submissions") == 0
    assert "submission_refused" in caplog.text
    assert "reason=language" in caplog.text or '"reason": "language"' in caplog.text


def test_with_a_picker_the_refusal_asks_for_another_language(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)

    status, page = submit(student_client, assignment_id, language="cobol")

    assert status == 400
    assert "Ovaj jezik nije dozvoljen u ovom kursu. Izaberi jezik sa spiska" in page
    assert 'href="#language"' in page


# --- FR-32 with languages: the upload's file endings -----------------------------------


def upload(
    client: FlaskClient, assignment_id: int, name: str, language: str
) -> tuple[int, str]:
    return submit(
        client,
        assignment_id,
        language=language,
        file=(io.BytesIO(b"print(2)\n"), name),
    )


@pytest.mark.parametrize(
    ("language", "name", "accepted"),
    [
        ("python", "resenje.py", True),
        ("python", "resenje.txt", True),
        ("fakelang", "resenje.txt", True),
        ("fakelang", "resenje.py", False),
    ],
)
def test_an_upload_must_have_an_ending_of_the_chosen_language(
    student_client: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    language: str,
    name: str,
    accepted: bool,
) -> None:
    assignment_id = seed_assignment(db, class_id)

    status, page = upload(student_client, assignment_id, name, language)

    if accepted:
        assert status == 303
        assert one_value(db, "SELECT language FROM submissions") == language
    else:
        assert status == 400
        assert "Fajl mora da bude .txt." in page
        # The refused page keeps the chosen language.
        assert 'data-accept=".txt" data-accept-text=".txt" selected' in page


def test_the_upload_help_names_the_chosen_language_endings(
    student_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    url = f"/assignment/{assignment_id}"
    first = student_client.get(url).get_data(as_text=True)
    seed_submission(db, assignment_id, student, "fakelang")
    later = student_client.get(url).get_data(as_text=True)

    assert '<span id="file-endings">.py ili .txt</span>' in first
    assert 'accept=".py,.txt"' in first
    assert '<span id="file-endings">.txt</span>' in later
    assert 'id="file" name="file" accept=".txt"' in later
    # The picker carries each language's wording for the editor script.
    assert 'data-accept-text=".py ili .txt"' in later


# --- FR-37: a solve in any language ---------------------------------------------------


def test_a_solve_in_another_language_counts_as_solved(
    class_id: int, student: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    solved = seed_submission(db, assignment_id, student, "fakelang", "passed")
    failing = seed_submission(db, assignment_id, student, "python", "failed")

    assert solving_attempt(db, student, failing) == 1
    assert solved != failing


def test_the_hint_button_is_gone_after_a_solve_in_another_language(
    student_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student, "fakelang", "passed")
    failing = seed_submission(db, assignment_id, student, "python", "failed")

    response = post_form(student_client, f"/results/{failing}/hint")
    page = student_client.get(f"/results/{failing}").get_data(as_text=True)

    assert response.status_code in (302, 303, 409)
    assert (
        one_value(
            db, "SELECT hint_requested_at FROM submissions WHERE id = %s", failing
        )
        is None
    )
    assert "rešen" in page


# --- FR-54: the reference solution's language ------------------------------------------


def assignment_form(**overrides: object) -> dict[str, object]:
    form: dict[str, object] = {
        "title": "Zbir",
        "description": "Saberi.",
        "reference_solution": "print(1)",
        "time_limit_ms": "1000",
        "memory_limit_mb": "64",
        "case_count": "1",
        "case-0-name": "prvi",
        "case-0-input": "1",
        "case-0-expected": "1",
        "action": "save",
    }
    form.update(overrides)
    return form


def test_the_assignment_form_stores_the_reference_language(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(reference_language="fakelang"),
    )

    assert response.status_code == 303
    assert one_value(db, "SELECT reference_language FROM assignments") == "fakelang"
    assignment_id = one_value(db, "SELECT id FROM assignments")
    step_two = teacher_client.get(f"/teacher/assignment/{assignment_id}/edit/resenje")
    assert 'name="reference_language"' in step_two.get_data(as_text=True)


def test_an_edit_changes_the_reference_language(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    form_page = teacher_client.get(f"/teacher/assignment/{assignment_id}/edit/resenje")
    assert 'value="python" data-highlight="python" selected' in form_page.get_data(
        as_text=True
    )

    response = post_form(
        teacher_client,
        f"/teacher/assignment/{assignment_id}/edit",
        assignment_form(reference_language="fakelang"),
    )

    assert response.status_code == 303
    assert one_value(db, "SELECT reference_language FROM assignments") == "fakelang"


def test_an_unconfigured_reference_language_is_refused(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(reference_language="cobol"),
    )

    assert response.status_code == 400
    assert "Izaberite jezik rešenja sa spiska." in response.get_data(as_text=True)
    assert one_value(db, "SELECT COUNT(*) FROM assignments") == 0


@pytest.mark.parametrize("languages", [TWO, ["python"]])
def test_an_edit_keeps_a_stored_reference_language_that_is_not_posted(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id, reference_language="gone")

    response = post_form(
        teacher_client, f"/teacher/assignment/{assignment_id}/edit", assignment_form()
    )

    assert response.status_code == 303
    assert one_value(db, "SELECT reference_language FROM assignments") == "gone"


def test_an_edit_offers_and_keeps_a_stored_language_no_longer_configured(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id, reference_language="gone")
    url = f"/teacher/assignment/{assignment_id}/edit"

    page = teacher_client.get(url + "/resenje").get_data(as_text=True)
    kept = post_form(teacher_client, url, assignment_form(reference_language="gone"))
    refused = post_form(
        teacher_client, url, assignment_form(reference_language="cobol")
    )

    assert '<option value="gone" data-highlight="" selected>gone</option>' in page
    assert kept.status_code == 303
    assert refused.status_code == 400
    assert one_value(db, "SELECT reference_language FROM assignments") == "gone"


def test_a_new_assignment_cannot_take_an_unconfigured_language(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    seed_assignment(db, class_id, reference_language="gone")

    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(reference_language="gone"),
    )

    assert response.status_code == 400


@pytest.mark.parametrize("languages", [["python"]])
def test_with_one_language_the_form_has_no_choice_and_stores_python(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    page = teacher_client.get(f"/teacher/class/{class_id}/assignments/new")
    assert "reference_language" not in page.get_data(as_text=True)

    response = post_form(
        teacher_client, f"/teacher/class/{class_id}/assignments/new", assignment_form()
    )

    assert response.status_code == 303
    assert one_value(db, "SELECT reference_language FROM assignments") == "python"


def test_a_copy_keeps_the_reference_language(
    class_id: int, db: psycopg.Connection
) -> None:
    source = seed_assignment(db, class_id, reference_language="fakelang")

    copy_id = copy_assignment(db, source, class_id)

    assert (
        one_value(
            db, "SELECT reference_language FROM assignments WHERE id = %s", copy_id
        )
        == "fakelang"
    )


# --- FR-53: pages name each submission's language --------------------------------------


def test_teacher_pages_name_each_submission_language(
    teacher_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(db, assignment_id, student, "fakelang", "failed")
    db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "leak_check_passed, attempts) "
        "VALUES (%s, 'Savet.', 'prvi', 'v4', 'fake', TRUE, 1)",
        (submission_id,),
    )
    db.commit()

    for url in [
        f"/teacher/assignment/{assignment_id}/submissions",
        f"/teacher/assignment/{assignment_id}/hints",
    ]:
        page = teacher_client.get(url).get_data(as_text=True)
        assert ">Jezik</th>" in page, url
        assert '<td data-label="Jezik">fakelang</td>' in page, url
    # T-5b names it in the line under the title, and in the attempts table.
    seed_submission(db, assignment_id, student, "python", "failed")
    response = teacher_client.get(f"/teacher/submission/{submission_id}")
    text = response.get_data(as_text=True)
    assert "pokušaj 1 od 2 · fakelang ·" in text
    assert '<td data-label="Jezik">Python</td>' in text


@pytest.mark.parametrize("languages", [["python"]])
def test_with_one_language_teacher_pages_have_no_language_column(
    teacher_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(db, assignment_id, student, "python", "failed")

    for url in [
        f"/teacher/assignment/{assignment_id}/submissions",
        f"/teacher/submission/{submission_id}",
    ]:
        page = teacher_client.get(url).get_data(as_text=True)
        assert ">Jezik</th>" not in page, url
        assert "Python" not in page, url


@pytest.mark.parametrize("languages", [["python"]])
def test_teacher_pages_name_languages_when_the_submissions_differ(
    teacher_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    # A language since removed from the configuration still shows up in old rows.
    assignment_id = seed_assignment(db, class_id)
    old = seed_submission(db, assignment_id, student, "gone", "failed")
    seed_submission(db, assignment_id, student, "python", "failed")
    db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "leak_check_passed, attempts) "
        "VALUES (%s, 'Savet.', 'prvi', 'v4', 'fake', TRUE, 1)",
        (old,),
    )
    db.commit()

    submissions = teacher_client.get(f"/teacher/assignment/{assignment_id}/submissions")
    one = teacher_client.get(f"/teacher/submission/{old}").get_data(as_text=True)
    hints = teacher_client.get(f"/teacher/assignment/{assignment_id}/hints")

    assert '<td data-label="Jezik">gone</td>' in submissions.get_data(as_text=True)
    assert "pokušaj 1 od 2 · gone ·" in one
    # The hint list shows one hint, so one language: no column.
    assert ">Jezik</th>" not in hints.get_data(as_text=True)


def test_the_attempt_history_names_each_language(
    student_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student, "fakelang", "failed")

    page = student_client.get(f"/assignment/{assignment_id}/attempts").get_data(
        as_text=True
    )
    assert ">Jezik</th>" in page
    assert '<td data-label="Jezik">fakelang</td>' in page


@pytest.mark.parametrize("languages", [["python"]])
def test_with_one_language_the_attempt_history_has_no_language(
    student_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    seed_submission(db, assignment_id, student, "python", "failed")

    page = student_client.get(f"/assignment/{assignment_id}/attempts")

    assert ">Jezik</th>" not in page.get_data(as_text=True)


def test_read_only_nasm_code_gets_its_own_token_classes() -> None:
    # FR-55: NASM colours (prefix asm-) never change Python's; line ids stay L-n.
    html = str(code_html("CMAIN:\n    mov eax, 5 ; five\n", "nasm"))

    assert '<span id="L-2">' in html
    assert '<span class="asm-nl">CMAIN:</span>' in html
    assert '<span class="asm-nf">mov</span>' in html
    assert '<span class="asm-nb">eax</span>' in html
    assert '<span class="asm-mi">5</span>' in html
    assert '<span class="asm-c1">; five</span>' in html


def test_read_only_c_and_cpp_code_get_the_c_token_classes() -> None:
    # Ticket 069: one token set (prefix c-) for both; line ids stay L-n.
    src = "#include <stdio.h>\nint main() { return 0; } // end\n"
    html = str(code_html(src, "c"))

    assert '<span id="L-2">' in html
    assert '<span class="c-cp">#include</span>' in html
    assert '<span class="c-cpf">&lt;stdio.h&gt;</span>' in html
    assert '<span class="c-kt">int</span>' in html
    assert '<span class="c-mi">0</span>' in html
    assert '<span class="c-c1">// end</span>' in html
    cpp = str(code_html("class A {};\nauto x = 1;\n", "cpp"))
    assert '<span class="c-k">class</span>' in cpp
    assert '<span class="c-k">auto</span>' in cpp


@pytest.mark.parametrize("languages", [["python", "nasm"]])
def test_the_teacher_sees_when_a_limit_is_below_the_languages_minimum(
    teacher_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    # D49, ticket 031: NASM readings cannot judge a 10 MB limit; Python's can.
    assignment_id = seed_assignment(db, class_id)
    nasm = seed_submission(db, assignment_id, student, "nasm", "passed")
    python = seed_submission(db, assignment_id, student, "python", "passed")
    db.execute("UPDATE submissions SET time_limit_ms = 1000, memory_limit_mb = 10")
    db.commit()

    nasm_page = teacher_client.get(f"/teacher/submission/{nasm}").get_data(as_text=True)
    python_page = teacher_client.get(f"/teacher/submission/{python}").get_data(
        as_text=True
    )

    assert "ispod 16 MB ne može tačno da se izmeri za NASM" in nasm_page
    assert "data-memory-imprecise" not in python_page


def test_a_class_with_two_languages_gets_the_picker_at_the_attempts_language(
    student_client: FlaskClient,
    class_id: int,
    student: int,
    db: psycopg.Connection,
) -> None:
    set_languages(db, class_id, TWO)
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(db, assignment_id, student, "fakelang", "failed")

    page = student_client.get(f"/results/{submission_id}").get_data(as_text=True)

    assert 'name="language"' in page
    assert 'value="fakelang" data-highlight' in page
    assert 'value="fakelang" data-highlight=' in page
    assert "selected>fakelang" in page


# --- FR-75 (ticket 059): a web assignment offers web profiles, a stdin one stdin ones --

COMMITTED = ["python", "nasm", "c", "cpp", "flask"]


def seed_web_assignment(db: psycopg.Connection, class_id: int) -> int:
    assignment_id = seed_assignment(db, class_id, reference_language="flask")
    db.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s",
        (SHOP_TEST_FILE, assignment_id),
    )
    db.commit()
    return assignment_id


def test_languages_are_offered_by_the_kind_of_the_assignment() -> None:
    settings = load_settings(REPO_CONFIG)

    def names(class_languages: list[str], kind: TestKind) -> list[str]:
        return [
            lang.name for lang in allowed_languages(settings, class_languages, kind)
        ]

    assert list(settings.languages) == COMMITTED
    assert configured_names(settings) == COMMITTED
    assert names([], "stdin") == ["python", "nasm", "c", "cpp"]
    assert names([], "http") == ["flask"]
    # The class's choice applies within the kind...
    assert names(["nasm", "flask"], "stdin") == ["nasm"]
    assert names(["nasm", "flask"], "http") == ["flask"]
    # ...and when none of its languages fits the kind, every one of the kind is offered.
    assert names(["flask"], "stdin") == ["python", "nasm", "c", "cpp"]
    assert names(["python"], "http") == ["flask"]
    assert read_class_languages(settings, ["flask"]) == ["flask"]


@pytest.mark.parametrize("languages", [COMMITTED])
def test_the_class_page_lists_flask(teacher_client: FlaskClient, class_id: int) -> None:
    page = teacher_client.get(f"/teacher/class/{class_id}/podesavanja").get_data(
        as_text=True
    )

    assert 'name="language" value="flask"' in page


@pytest.mark.parametrize("languages", [COMMITTED])
def test_a_class_can_allow_flask(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/languages",
        {"language": ["flask"]},
    )

    assert response.status_code == 303
    assert one_value(db, "SELECT languages FROM classes") == ["flask"]


@pytest.mark.parametrize("languages", [COMMITTED])
def test_a_stdin_assignment_refuses_a_flask_submission(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_assignment(db, class_id)
    page = student_client.get(f"/assignment/{assignment_id}").get_data(as_text=True)

    status, _ = submit(student_client, assignment_id, language="flask")

    assert 'value="nasm"' in page
    assert 'value="flask"' not in page
    assert status == 400
    assert one_value(db, "SELECT COUNT(*) FROM submissions") == 0


@pytest.mark.parametrize("languages", [COMMITTED])
def test_a_web_assignment_offers_flask_only_and_refuses_the_other_kind(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_web_assignment(db, class_id)
    page = student_client.get(f"/assignment/{assignment_id}").get_data(as_text=True)

    refused = [
        submit(student_client, assignment_id, language=name)[0]
        for name in ("python", "nasm")
    ]
    status, _ = submit(student_client, assignment_id, language="flask")

    assert 'value="python"' not in page
    assert 'value="nasm"' not in page
    assert refused == [400, 400]
    assert status == 303
    assert one_value(db, "SELECT language FROM submissions") == "flask"


@pytest.mark.parametrize("languages", [COMMITTED])
def test_a_web_assignment_without_a_posted_language_is_a_flask_submission(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    set_languages(db, class_id, ["python"])  # none of the class's languages fits
    assignment_id = seed_web_assignment(db, class_id)

    status, _ = submit(student_client, assignment_id)

    assert status == 303
    assert one_value(db, "SELECT language FROM submissions") == "flask"


@pytest.mark.parametrize("languages", [COMMITTED])
def test_flask_is_not_a_reference_language_of_a_stdin_assignment(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/assignments/new",
        assignment_form(reference_language="flask"),
    )

    assert response.status_code == 400
    assert one_value(db, "SELECT COUNT(*) FROM assignments") == 0


@pytest.mark.parametrize("languages", [["python"]])
def test_a_web_assignment_without_a_web_profile_opens_with_submitting_disabled(
    student_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_web_assignment(db, class_id)

    page = student_client.get(f"/assignment/{assignment_id}")
    status, refused = submit(student_client, assignment_id)

    assert page.status_code == 200
    text = page.get_data(as_text=True)
    assert "Predaja trenutno nije moguća" in text
    assert 'name="code"' not in text
    assert status == 400
    assert "nije podešen nijedan jezik" in refused
    assert one_value(db, "SELECT COUNT(*) FROM submissions") == 0


@pytest.mark.parametrize("languages", [["python"]])
def test_a_result_page_of_such_an_assignment_opens_without_an_editor(
    student_client: FlaskClient, class_id: int, student: int, db: psycopg.Connection
) -> None:
    assignment_id = seed_web_assignment(db, class_id)
    submission_id = seed_submission(db, assignment_id, student, "flask", "failed")

    page = student_client.get(f"/results/{submission_id}")

    assert page.status_code == 200
    assert 'name="code"' not in page.get_data(as_text=True)
