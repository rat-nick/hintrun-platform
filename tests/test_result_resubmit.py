"""FR-72: the result page of an attempt that did not pass is an editor that submits a
new attempt; a refused submit comes back to that page with the reason and the code."""

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask.testing import FlaskClient
from test_student_pages import (
    _ask,
    _failed_result_page,
    _seed_assignment,
    _seed_result,
    _seed_submission,
    _submission_count,
    enrolled,  # noqa: F401  (fixture)
)
from web_helpers import post_form, seed_student
from werkzeug.test import TestResponse

from hintrun.config import load_settings

MAX_CHARS = load_settings(REPO_CONFIG).submissions.max_code_chars
EDITOR = 'name="code"'
HELP = "Ovde je kod iz pokušaja 1. Popravi ga i predaj ponovo."
BUTTON = "Predaj ponovo"
TYPED = "RAZMISLJAM_NA_S6"


def _age_submissions(db: psycopg.Connection) -> None:
    """Past the submit cooldown (FR-12): NOW() is frozen in a test transaction."""
    db.execute("UPDATE submissions SET created_at = created_at - interval '1 hour'")
    db.commit()


def _assignment_of(db: psycopg.Connection, submission_id: int) -> int:
    row = db.execute(
        "SELECT assignment_id FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def _page(client: FlaskClient, submission_id: int) -> str:
    return client.get(f"/results/{submission_id}").get_data(as_text=True)


def _resubmit(
    client: FlaskClient, assignment_id: int, from_result: int | str, **fields: object
) -> TestResponse:
    data = {"code": TYPED, "from_result": str(from_result), **fields}
    return post_form(client, f"/assignment/{assignment_id}/submit", data)


@pytest.fixture
def failed_attempt(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> tuple[int, int]:
    """(assignment id, id of a checked attempt with a failing test)."""
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "prvi", "failed")
    _age_submissions(db)
    return assignment_id, submission_id


# --- when the code is an editor ---


def test_a_done_attempt_with_a_failing_test_is_an_editor(
    enrolled: FlaskClient,  # noqa: F811
    failed_attempt: tuple[int, int],
) -> None:
    assignment_id, submission_id = failed_attempt

    page = _page(enrolled, submission_id)

    assert EDITOR in page
    assert HELP in page
    assert BUTTON in page
    assert f'name="from_result" value="{submission_id}"' in page
    assert f'action="/assignment/{assignment_id}/submit#predaja"' in page
    assert "print(1)" in page.split("<textarea")[1]
    # The picker starts at the attempt's language (the test config has two); no file
    # field on S-6.
    assert 'name="language"' in page
    assert 'data-accept-text=".py ili .txt" selected>' in page
    assert 'type="file"' not in page
    # "Popravi ovo rešenje" moves to the editor on the same page.
    assert 'href="#code" data-focus-editor' in page


def test_a_failed_check_is_an_editor(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id, "failed")

    page = _page(enrolled, submission_id)

    assert EDITOR in page and HELP in page and BUTTON in page
    assert 'href="#code" data-focus-editor' in page


@pytest.mark.parametrize("status", ["queued", "running"])
def test_a_check_that_is_still_waiting_keeps_the_code_read_only(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    status: str,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id, status)

    page = _page(enrolled, submission_id)

    assert EDITOR not in page and BUTTON not in page
    assert 'class="hr-code"' in page


def test_a_solved_attempt_keeps_the_code_read_only_with_the_editor_link(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "prvi", "passed")

    page = _page(enrolled, submission_id)

    assert EDITOR not in page and BUTTON not in page
    assert 'class="hr-code"' in page
    assert f"/assignment/{assignment_id}?from={submission_id}" in page
    assert "Otvori kod u editoru" in page


def test_a_closed_assignment_keeps_the_code_read_only(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code, is_open=False)
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "prvi", "failed")

    page = _page(enrolled, submission_id)

    assert EDITOR not in page and BUTTON not in page
    assert 'class="hr-code"' in page
    assert "data-focus-editor" not in page


# --- a refused submit comes back to the result page ---


def _refused_page(
    client: FlaskClient,
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
    status: int,
    **fields: object,
) -> str:
    assignment_id, submission_id = failed_attempt
    before = _submission_count(db)

    response = _resubmit(client, assignment_id, submission_id, **fields)

    assert response.status_code == status
    assert _submission_count(db) == before
    page = response.get_data(as_text=True)
    # The same attempt's result page, not S-5.
    assert "Rezultat · pokušaj 1" in page and "Pokušaj 1" in page
    assert "Rešenje nije predato" in page
    return page


def test_an_empty_code_is_refused_on_the_result_page(
    enrolled: FlaskClient,  # noqa: F811
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
) -> None:
    page = _refused_page(enrolled, db, failed_attempt, 400, code="  \n")

    assert "Kod je prazan." in page
    assert EDITOR in page


def test_a_too_long_code_is_refused_with_the_code_kept(
    enrolled: FlaskClient,  # noqa: F811
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
) -> None:
    code = "x" * (MAX_CHARS + 1)
    page = _refused_page(enrolled, db, failed_attempt, 400, code=code)

    assert "može najviše" in page
    assert code in page


def test_a_nul_is_refused_and_removed_from_the_kept_code(
    enrolled: FlaskClient,  # noqa: F811
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
) -> None:
    page = _refused_page(enrolled, db, failed_attempt, 400, code=f"a{TYPED}\0")

    assert "nevidljiv znak" in page
    assert f"a{TYPED}" in page and "\0" not in page


def test_a_too_soon_submit_is_refused_and_names_this_pages_button(
    enrolled: FlaskClient,  # noqa: F811
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
) -> None:
    # A submission that is not old: the cooldown (FR-12) runs.
    db.execute("UPDATE submissions SET created_at = NOW()")
    db.commit()

    page = _refused_page(enrolled, db, failed_attempt, 429)

    assert "Predaješ prebrzo" in page
    assert "klikni „Predaj ponovo”" in page
    assert TYPED in page


def test_a_language_the_class_does_not_allow_is_refused(
    enrolled: FlaskClient,  # noqa: F811
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
) -> None:
    page = _refused_page(enrolled, db, failed_attempt, 400, language="cobol")

    assert "Ovaj jezik nije dozvoljen" in page
    assert TYPED in page


def test_a_submit_to_a_closed_assignment_shows_the_code_read_only(
    enrolled: FlaskClient,  # noqa: F811
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
) -> None:
    assignment_id, _ = failed_attempt
    db.execute(
        "UPDATE assignments SET open = FALSE, first_opened_at = NOW() WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    page = _refused_page(enrolled, db, failed_attempt, 409)

    assert "Nastavnik je u međuvremenu zatvorio zadatak" in page
    assert "Kod koji nije predat" in page
    assert TYPED in page
    assert EDITOR not in page and BUTTON not in page.replace("klikni", "")


def test_a_refused_page_does_not_reload_itself(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    """A reload would send the POST again, so a pending hint does not poll then."""
    submission_id = _failed_result_page(db, valid_class_code, student_id)
    assignment_id = _assignment_of(db, submission_id)
    _ask(db, submission_id)

    normal = _page(enrolled, submission_id)
    refused = _resubmit(enrolled, assignment_id, submission_id, code="").get_data(
        as_text=True
    )

    assert 'hx-trigger="every 1s"' in normal
    assert 'hx-trigger="every 1s"' not in refused


# --- the field is checked on the server ---


def test_a_new_attempt_is_created_and_its_result_page_opens(
    enrolled: FlaskClient,  # noqa: F811
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
) -> None:
    assignment_id, submission_id = failed_attempt

    response = _resubmit(enrolled, assignment_id, submission_id)

    assert response.status_code == 303
    new_id = int(response.headers["Location"].rsplit("/", 1)[1])
    assert new_id != submission_id
    row = db.execute("SELECT code FROM submissions WHERE id = %s", (new_id,)).fetchone()
    assert row == (TYPED,)


@pytest.mark.parametrize("kind", ["other_student", "other_assignment", "junk", "huge"])
def test_from_result_must_be_the_students_own_submission_of_this_assignment(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
    kind: str,
) -> None:
    assignment_id, _ = failed_attempt
    other_student = seed_student(db, username="2024-1a-98")
    other_assignment = _seed_assignment(db, valid_class_code)
    if kind == "other_student":
        source: int | str = _seed_submission(db, assignment_id, other_student)
    elif kind == "other_assignment":
        source = _seed_submission(db, other_assignment, student_id)
    else:
        source = "abc" if kind == "junk" else "9" * 30

    response = _resubmit(enrolled, assignment_id, source, code="")

    # As from S-5: the assignment page, never the other result page.
    page = response.get_data(as_text=True)
    assert response.status_code == 400
    assert "Rezultat · pokušaj" not in page
    assert "Kod je prazan." in page


def test_any_refusal_after_the_assignment_closed_says_closed_and_keeps_the_code(
    enrolled: FlaskClient,  # noqa: F811
    db: psycopg.Connection,
    failed_attempt: tuple[int, int],
) -> None:
    assignment_id, _ = failed_attempt
    db.execute(
        "UPDATE assignments SET open = FALSE, first_opened_at = NOW() WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    page = _refused_page(enrolled, db, failed_attempt, 400, code="  ")

    assert "Nastavnik je u međuvremenu zatvorio zadatak" in page
    assert "Kod je prazan" not in page
    assert "Kod koji nije predat" in page
