"""FR-110 (ticket 147): the code a student types is saved on the server as their draft
for that assignment, and S-5 and S-6 open with it when it is newer than the latest
submission. Only the student's own draft, only while the assignment takes submissions."""

import datetime
import logging
import re
import threading

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask import Flask
from flask.testing import FlaskClient
from fresh_db import DOWN_MARKER, MIGRATIONS_DIR, read_up_sql
from test_student_pages import (
    _seed_assignment,
    _seed_result,
    _seed_submission,
    enrolled,  # noqa: F401  (fixture)
)
from web_helpers import log_in, post_form, seed_student
from werkzeug.test import TestResponse

from hintrun.config import load_settings
from hintrun.db_submissions import (
    CodeDraft,
    DraftSave,
    LatestSubmission,
    delete_code_draft,
    save_code_draft,
)
from hintrun.student_routes import draft_to_show

MIGRATION = MIGRATIONS_DIR / "20261221120000_add_code_drafts.sql"
MAX_CHARS = load_settings(REPO_CONFIG).submissions.max_code_chars
DRAFT = "x = 'NACRT_U_TOKU'\n"
DRAFT_HELP = "Ovde je tvoj nacrt (sačuvan"
SUBMITTED = "print(1)\n"  # test_student_pages.CODE, the seeded submissions' code
OTHER_USERNAME = "2024-1a-02"


AFTER = re.compile(r'data-draft-after="(\d+)"')


def _known_latest(client: FlaskClient, assignment_id: int) -> str:
    """The newest submission S-5 knows, as draft.js sends it ("0" without an editor)."""
    page = client.get(f"/assignment/{assignment_id}").get_data(as_text=True)
    found = AFTER.search(page)
    return found.group(1) if found else "0"


def _save(
    client: FlaskClient, assignment_id: int, code: str = DRAFT, **fields: object
) -> TestResponse:
    data: dict[str, object] = {"code": code, **fields}
    if "after" not in data:
        data["after"] = _known_latest(client, assignment_id)
    return post_form(client, f"/assignment/{assignment_id}/draft", data)


def _stored(db: psycopg.Connection, student_id: int, assignment_id: int) -> str | None:
    db.rollback()  # a fresh snapshot: the route committed on its own connection
    row = db.execute(
        "SELECT code FROM code_drafts WHERE student_id = %s AND assignment_id = %s",
        (student_id, assignment_id),
    ).fetchone()
    return None if row is None else str(row[0])


def _age_submissions(db: psycopg.Connection) -> None:
    """An hour back: past the submit cooldown, and older than a draft saved now."""
    db.execute("UPDATE submissions SET created_at = created_at - interval '1 hour'")
    db.commit()


def _age_drafts(db: psycopg.Connection, hours: int) -> None:
    db.execute(
        "UPDATE code_drafts SET updated_at = updated_at - make_interval(hours => %s)",
        (hours,),
    )
    db.commit()


@pytest.fixture
def me(enrolled: FlaskClient) -> FlaskClient:  # noqa: F811
    """The logged-in student, enrolled in the class."""
    return enrolled


@pytest.fixture
def assignment_id(
    me: FlaskClient,
    valid_class_code: str,
    db: psycopg.Connection,
) -> int:
    return _seed_assignment(db, valid_class_code)


@pytest.fixture
def failed_attempt(assignment_id: int, student_id: int, db: psycopg.Connection) -> int:
    """A checked attempt with a failing test: S-6 shows the editor (FR-72)."""
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "prvi", "failed")
    _age_submissions(db)
    return submission_id


# --- the migration ---


def _table_keys(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute(
        """
        SELECT con.contype::text || ':' || pg_get_constraintdef(con.oid)
        FROM pg_constraint AS con
        JOIN pg_class AS rel ON rel.oid = con.conrelid
        WHERE rel.relname = 'code_drafts'
        """
    ).fetchall()
    return {str(row[0]) for row in rows}


def test_the_table_has_its_keys_and_rolls_back(conn: psycopg.Connection) -> None:
    keys = _table_keys(conn)
    assert "p:PRIMARY KEY (student_id, assignment_id)" in keys
    assert (
        "f:FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE" in keys
    )
    assert (
        "f:FOREIGN KEY (assignment_id) REFERENCES assignments(id) ON DELETE CASCADE"
        in keys
    )
    assert f"c:CHECK ((length(code) <= {MAX_CHARS}))" in keys

    # Inside the test's transaction, which is rolled back: DDL is transactional.
    conn.execute(MIGRATION.read_text().split(DOWN_MARKER, 1)[1])
    assert _table_keys(conn) == set()
    conn.execute(read_up_sql(MIGRATION))
    assert _table_keys(conn) == keys


# --- the save route ---


def test_a_save_stores_the_draft_and_answers_204(
    assignment_id: int, me: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    response = _save(me, assignment_id)

    assert response.status_code == 204
    assert _stored(db, student_id, assignment_id) == DRAFT


def test_a_second_save_replaces_the_first(
    assignment_id: int, me: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    _save(me, assignment_id, "prvi\r\n")
    _save(me, assignment_id, "drugi\r\n")

    assert _stored(db, student_id, assignment_id) == "drugi\n"
    assert db.execute("SELECT count(*) FROM code_drafts").fetchone() == (1,)


def test_the_save_needs_the_csrf_token(
    assignment_id: int, me: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    response = me.post(f"/assignment/{assignment_id}/draft", data={"code": DRAFT})

    assert response.status_code == 400
    assert _stored(db, student_id, assignment_id) is None


def test_an_assignment_of_another_class_is_404(
    anon_client: FlaskClient,
    assignment_id: int,
    db: psycopg.Connection,
) -> None:
    outsider = seed_student(db, OTHER_USERNAME)
    log_in(anon_client, OTHER_USERNAME)

    assert _save(anon_client, assignment_id).status_code == 404
    assert _stored(db, outsider, assignment_id) is None


def test_an_archived_assignment_is_404_as_on_s5(
    assignment_id: int, me: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    db.execute(
        "UPDATE assignments SET open = false, archived_at = now() WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    assert _save(me, assignment_id).status_code == 404
    assert _stored(db, student_id, assignment_id) is None


def test_a_closed_assignment_is_409_and_nothing_is_saved(
    assignment_id: int, me: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    db.execute(
        "UPDATE assignments SET open = false, first_opened_at = now() WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    response = _save(me, assignment_id)

    assert response.status_code == 409
    assert response.get_data() == b""  # not the "submitted since" kind: no retry
    assert _stored(db, student_id, assignment_id) is None
    # The same refusal when it closes between the route's read and the insert.
    result = save_code_draft(db, student_id, assignment_id, "python", DRAFT, 0)
    assert result == DraftSave(saved=False, newer_submission_id=None)
    db.rollback()


def test_code_over_the_limit_is_413(
    assignment_id: int, me: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    assert _save(me, assignment_id, "x" * MAX_CHARS).status_code == 204
    assert _save(me, assignment_id, "y" * (MAX_CHARS + 1)).status_code == 413
    assert _stored(db, student_id, assignment_id) == "x" * MAX_CHARS


def test_a_body_over_the_byte_limit_is_413_unread(
    assignment_id: int, me: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    huge = "é" * (MAX_CHARS * 3)  # 2 bytes each: past code limit times 4 plus slack
    assert _save(me, assignment_id, huge).status_code == 413
    assert _stored(db, student_id, assignment_id) is None


def test_a_language_the_class_does_not_allow_is_refused(
    assignment_id: int, me: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    response = _save(me, assignment_id, language="cobol")

    assert response.status_code == 400
    assert _stored(db, student_id, assignment_id) is None


@pytest.mark.parametrize("after", [None, "", "x", "-1", str(2**40)])
def test_a_save_must_name_the_newest_submission_it_knew(
    assignment_id: int,
    me: FlaskClient,
    student_id: int,
    db: psycopg.Connection,
    after: str | None,
) -> None:
    fields = {} if after is None else {"after": after}
    response = post_form(
        me, f"/assignment/{assignment_id}/draft", {"code": DRAFT, **fields}
    )

    assert response.status_code == 400
    assert _stored(db, student_id, assignment_id) is None


def test_a_save_older_than_the_latest_submission_is_409(
    assignment_id: int, me: FlaskClient, student_id: int, db: psycopg.Connection
) -> None:
    """A slow save that lands after the submit which deleted the draft."""
    known = _known_latest(me, assignment_id)  # the page was drawn before the submit
    assert (
        post_form(
            me, f"/assignment/{assignment_id}/submit", {"code": "print(2)\n"}
        ).status_code
        == 303
    )

    newest = _known_latest(me, assignment_id)

    stale = _save(me, assignment_id, after=known)
    assert stale.status_code == 409
    # Names the newest submission, so draft.js can save once more naming it.
    assert stale.get_json() == {"newer_submission": int(newest)}
    assert _stored(db, student_id, assignment_id) is None
    assert _save(me, assignment_id, after=newest).status_code == 204


def test_a_save_waits_for_a_submit_in_progress_and_then_is_refused(
    assignment_id: int, student_id: int, db: psycopg.Connection, db_url: str
) -> None:
    """A save arriving while a submit's transaction is open (submission inserted,
    draft deleted, not committed) must not survive it: the student's row lock makes
    it wait, and then it sees the submission."""
    saved: list[DraftSave] = []
    with psycopg.connect(db_url) as submitting, psycopg.connect(db_url) as saving:
        submitting.execute(
            "INSERT INTO submissions (assignment_id, student_id, code) "
            "VALUES (%s, %s, 'print(2)')",
            (assignment_id, student_id),
        )
        delete_code_draft(submitting, student_id, assignment_id)

        def save_now() -> None:
            saved.append(
                save_code_draft(saving, student_id, assignment_id, "python", DRAFT, 0)
            )
            saving.commit()

        thread = threading.Thread(target=save_now)
        thread.start()
        thread.join(timeout=1)
        assert thread.is_alive(), "the save did not wait for the submit's lock"
        submitting.commit()
        thread.join(timeout=10)

    assert len(saved) == 1
    assert saved[0].saved is False
    assert saved[0].newer_submission_id is not None
    assert _stored(db, student_id, assignment_id) is None


# --- "Popravi ovo rešenje" and a newer draft ---


def test_fixing_an_attempt_names_a_newer_draft_and_keeps_it(
    failed_attempt: int,
    assignment_id: int,
    me: FlaskClient,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    _save(me, assignment_id)

    page = me.get(f"/assignment/{assignment_id}?from={failed_attempt}").get_data(
        as_text=True
    )

    assert "Ovde je kod iz pokušaja 1" in page  # the attempt is in the editor
    assert "NACRT_U_TOKU" not in page
    assert "Imaš noviji nacrt, sačuvan danas u" in page
    assert f'href="/assignment/{assignment_id}#predaja">Otvori nacrt</a>' in page
    assert _stored(db, student_id, assignment_id) == DRAFT
    # The link opens the draft.
    assert "NACRT_U_TOKU" in me.get(f"/assignment/{assignment_id}").get_data(
        as_text=True
    )


def test_fixing_an_attempt_without_a_newer_draft_says_nothing(
    failed_attempt: int, assignment_id: int, me: FlaskClient
) -> None:
    page = me.get(f"/assignment/{assignment_id}?from={failed_attempt}").get_data(
        as_text=True
    )

    assert "data-newer-draft" not in page


def test_the_code_never_reaches_the_log(
    assignment_id: int,
    me: FlaskClient,
    student_id: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        assert _save(me, assignment_id).status_code == 204

    assert "NACRT_U_TOKU" not in caplog.text
    assert "2024-1a" not in caplog.text
    assert any(r.getMessage().startswith("draft_saved") for r in caplog.records), (
        caplog.text
    )
    assert f"student_id={student_id}" in caplog.text


# --- which code the pages open with ---


def test_s5_opens_with_a_draft_newer_than_the_latest_submission(
    failed_attempt: int, assignment_id: int, me: FlaskClient
) -> None:
    _save(me, assignment_id)

    page = me.get(f"/assignment/{assignment_id}").get_data(as_text=True)

    assert "NACRT_U_TOKU" in page
    assert DRAFT_HELP in page
    assert "Ovde je tvoje poslednje rešenje" not in page
    assert "data-draft-age=" in page


def test_s5_opens_with_the_submission_when_the_draft_is_older(
    failed_attempt: int,
    assignment_id: int,
    me: FlaskClient,
    db: psycopg.Connection,
) -> None:
    _save(me, assignment_id)
    _age_drafts(db, 2)

    page = me.get(f"/assignment/{assignment_id}").get_data(as_text=True)

    assert "NACRT_U_TOKU" not in page
    assert "Ovde je tvoje poslednje rešenje" in page
    assert "data-draft-age=" not in page


def test_s5_without_any_submission_opens_with_the_draft_and_its_language(
    assignment_id: int, me: FlaskClient, db: psycopg.Connection
) -> None:
    db.execute(
        "UPDATE classes SET languages = ARRAY['python', 'nasm']::text[] "
        "WHERE id = (SELECT class_id FROM assignments WHERE id = %s)",
        (assignment_id,),
    )
    db.commit()
    assert _save(me, assignment_id, "mov eax, 1\n", language="nasm").status_code == 204

    page = me.get(f"/assignment/{assignment_id}").get_data(as_text=True)

    assert "mov eax, 1" in page
    assert 'data-lang="nasm"' in page  # the editor and the picker start at nasm


def test_another_students_draft_never_appears(
    failed_attempt: int,
    assignment_id: int,
    app: Flask,
    valid_class_code: str,
    db: psycopg.Connection,
) -> None:
    other = app.test_client()
    seed_student(db, OTHER_USERNAME)
    log_in(other, OTHER_USERNAME)
    assert (
        post_form(other, "/join-class", {"class_code": valid_class_code}).status_code
        == 302
    )
    assert _save(other, assignment_id, "x = 'TUDJI_NACRT'\n").status_code == 204

    mine = app.test_client()
    log_in(mine, "2024-1a-01")
    for url in (f"/assignment/{assignment_id}", f"/results/{failed_attempt}"):
        assert "TUDJI_NACRT" not in mine.get(url).get_data(as_text=True)


def test_s6_editor_opens_with_the_newer_draft(
    failed_attempt: int, assignment_id: int, me: FlaskClient
) -> None:
    _save(me, assignment_id, "a = 1\nb = 'NACRT_U_TOKU'\nc = 3\n")

    page = me.get(f"/results/{failed_attempt}").get_data(as_text=True)

    assert "NACRT_U_TOKU" in page
    assert DRAFT_HELP in page
    assert "Ovde je kod iz pokušaja 1" not in page
    # The head line describes attempt 1 (one line), not the draft (three).
    assert "3 reda" not in page


def test_a_closed_assignment_shows_the_submitted_code_not_the_draft(
    failed_attempt: int,
    assignment_id: int,
    me: FlaskClient,
    db: psycopg.Connection,
) -> None:
    _save(me, assignment_id)
    db.execute(
        "UPDATE assignments SET open = false, first_opened_at = now() WHERE id = %s",
        (assignment_id,),
    )
    db.commit()

    page = me.get(f"/assignment/{assignment_id}").get_data(as_text=True)

    assert "NACRT_U_TOKU" not in page
    assert "print" in page and "pokušaj 1" in page


def test_s6_editor_shows_the_attempt_when_the_draft_is_older(
    failed_attempt: int,
    assignment_id: int,
    me: FlaskClient,
    db: psycopg.Connection,
) -> None:
    _save(me, assignment_id)
    _age_drafts(db, 2)

    page = me.get(f"/results/{failed_attempt}").get_data(as_text=True)

    assert "NACRT_U_TOKU" not in page
    assert "Ovde je kod iz pokušaja 1" in page


def test_a_passed_attempts_read_only_code_is_its_own(
    assignment_id: int,
    me: FlaskClient,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "prvi", "passed")
    _age_submissions(db)
    _save(me, assignment_id)

    page = me.get(f"/results/{submission_id}").get_data(as_text=True)

    assert "NACRT_U_TOKU" not in page
    assert "data-draft-note" not in page


def test_the_note_and_the_save_address_are_on_the_editor_pages(
    failed_attempt: int, assignment_id: int, me: FlaskClient
) -> None:
    for url in (f"/assignment/{assignment_id}", f"/results/{failed_attempt}"):
        page = me.get(url).get_data(as_text=True)
        assert f'data-draft-url="/assignment/{assignment_id}/draft"' in page
        assert 'data-draft-every="10000"' in page
        # Hidden until draft.js has something to say: absent without JavaScript.
        assert "data-draft-note hidden" in page
        assert "draft.js" in page
        assert "sessionStorage" not in page


# --- submitting ---


def test_a_successful_submit_removes_the_draft(
    failed_attempt: int,
    assignment_id: int,
    me: FlaskClient,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    _save(me, assignment_id)

    response = post_form(
        me, f"/assignment/{assignment_id}/submit", {"code": "print(2)\n"}
    )

    assert response.status_code == 303
    assert _stored(db, student_id, assignment_id) is None
    page = me.get(f"/assignment/{assignment_id}").get_data(as_text=True)
    assert "print(2)" in page
    assert DRAFT_HELP not in page


@pytest.mark.parametrize(
    ("code", "status"), [("   \n", 400), ("x" * (MAX_CHARS + 1), 400)]
)
def test_a_refused_submit_keeps_the_draft(
    failed_attempt: int,
    assignment_id: int,
    me: FlaskClient,
    student_id: int,
    db: psycopg.Connection,
    code: str,
    status: int,
) -> None:
    _save(me, assignment_id)

    response = post_form(me, f"/assignment/{assignment_id}/submit", {"code": code})

    assert response.status_code == status
    assert _stored(db, student_id, assignment_id) == DRAFT
    # The page shows what was just sent, and saves it without waiting for a change.
    assert "data-draft-unsaved" in response.get_data(as_text=True)


def test_a_submit_refused_as_too_soon_keeps_the_draft(
    assignment_id: int,
    me: FlaskClient,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    _seed_submission(db, assignment_id, student_id)  # just now: inside the cooldown
    _save(me, assignment_id)

    response = post_form(
        me, f"/assignment/{assignment_id}/submit", {"code": "print(3)\n"}
    )

    assert response.status_code == 429
    assert _stored(db, student_id, assignment_id) == DRAFT


# --- draft_to_show ---

T0 = datetime.datetime(2026, 12, 21, 10, 0, tzinfo=datetime.UTC)


def _latest(code: str = SUBMITTED, language: str = "python") -> LatestSubmission:
    return LatestSubmission(code=code, created_at=T0, attempt=1, language=language)


def _draft(code: str, minutes: int, language: str = "python") -> CodeDraft:
    return CodeDraft(
        code=code,
        language=language,
        updated_at=T0 + datetime.timedelta(minutes=minutes),
    )


def test_draft_to_show() -> None:
    assert draft_to_show(None, _latest()) is None
    assert draft_to_show(_draft("a", -1), None) == _draft("a", -1)
    assert draft_to_show(_draft("a", 1), _latest()) == _draft("a", 1)
    assert draft_to_show(_draft("a", -1), _latest()) is None
    assert draft_to_show(_draft("a", 0), _latest()) is None
    # A save that landed just after the submit is that submission again.
    assert draft_to_show(_draft(SUBMITTED, 1), _latest()) is None
    assert draft_to_show(_draft(SUBMITTED, 1, "nasm"), _latest()) is not None
