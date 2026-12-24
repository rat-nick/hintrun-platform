"""The roster file held between the preview and the import (FR-112, ticket 156)."""

import logging
import threading
import uuid

import psycopg
import pytest
from flask.testing import FlaskClient
from roster_helpers import check_file, confirm, upload_file
from staff_helpers import make_admin, teacher_id_of
from web_helpers import EMAIL, csrf_token_for, seed_class, seed_teacher

from hintrun import roster
from hintrun.db_accounts import find_existing_usernames
from hintrun.passwords import verify_password
from hintrun.roster_previews import ExpiredPreviewSweeper, PreviewRow, store_preview
from hintrun.worker import start_threads, wait_until_one_dies

PASSWORD_ANA = "start-4821"
PASSWORD_MARKO = "start-1937"
TWO_STUDENTS = (
    "username,firstname,lastname,password\n"
    f"2425-3a-01,Ana,Petrovic,{PASSWORD_ANA}\n"
    f"2425-3a-02,Marko,Jovanovic,{PASSWORD_MARKO}\n"
)
ONE_GOOD_ONE_BAD = (
    "username,firstname,lastname,password\n"
    "2425-3a-01,Ana,Petrovic,start-4821\n"
    "2425-3a-02,Marko,Jovanovic,short\n"
)
CONFLICT_MESSAGE = "Neko drugi je u međuvremenu uvezao"
NOT_YOURS_MESSAGE = "Korisničko ime je zauzeto"
CLASS_GONE_MESSAGE = "više nije aktivan ili više nije vaš"


def _usernames(db: psycopg.Connection) -> list[str]:
    rows = db.execute("SELECT username FROM students ORDER BY username").fetchall()
    return [r[0] for r in rows]


def _enrollments(db: psycopg.Connection) -> list[tuple[str, int]]:
    rows = db.execute(
        "SELECT s.username, e.class_id FROM enrollments AS e "
        "JOIN students AS s ON s.id = e.student_id ORDER BY s.username, e.class_id"
    ).fetchall()
    return [(r[0], int(r[1])) for r in rows]


def _previews(db: psycopg.Connection) -> int:
    row = db.execute("SELECT count(*) FROM roster_import_previews").fetchone()
    assert row is not None
    return int(row[0])


def _my_class(db: psycopg.Connection) -> int:
    return seed_class(db, teacher_id_of(db, EMAIL), name="Moj kurs", code="MYCLASS001")


def _other_teacher(db: psycopg.Connection) -> int:
    return seed_teacher(db, email="other@example.com")


def _seed_student(db: psycopg.Connection, username: str, class_id: int) -> None:
    row = db.execute(
        "INSERT INTO students (username, name, password_hash) "
        "VALUES (%s, 'Neko Drugi', 'x') RETURNING id",
        (username,),
    ).fetchone()
    assert row is not None
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
        (row[0], class_id),
    )
    db.commit()


def _preview_url(client: FlaskClient, class_ids: list[int | str]) -> str:
    response = upload_file(client, TWO_STUDENTS, class_ids)
    assert response.status_code == 303
    return response.headers["Location"]


# --- the upload only checks ----------------------------------------------------------


def test_a_valid_file_is_stored_once_and_redirects_to_its_preview(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)

    response = upload_file(logged_in_teacher, TWO_STUDENTS, [cls])

    assert response.status_code == 303
    location = response.headers["Location"]
    assert location.startswith("/roster/import/")
    uuid.UUID(location.rsplit("/", 1)[1])
    assert _previews(db) == 1
    assert _usernames(db) == []
    stored = db.execute(
        "SELECT file_name, delimiter, class_ids FROM roster_import_previews"
    ).fetchone()
    assert stored == ("razred.csv", ",", [cls])


def test_the_preview_page_shows_the_plan_and_an_import_button(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    url = _preview_url(logged_in_teacher, [cls])

    page = logged_in_teacher.get(url).get_data(as_text=True)

    assert "Spremno, bez grešaka" in page
    assert f'action="{url}"' in page
    assert "Uvezi" in page
    assert page.count("Novi nalog") == 2
    assert "Moj kurs" in page
    assert _usernames(db) == []
    assert _enrollments(db) == []


def test_a_file_with_an_error_stores_nothing_and_shows_the_errors(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    response = upload_file(logged_in_teacher, ONE_GOOD_ONE_BAD, [_my_class(db)])

    assert response.status_code == 200
    assert "zato se još ništa ne uvozi" in response.get_data(as_text=True)
    assert _previews(db) == 0
    assert _usernames(db) == []


def test_only_rows_that_create_an_account_store_a_hash(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    _seed_student(db, "2425-3a-02", cls)

    _preview_url(logged_in_teacher, [cls])

    row = db.execute("SELECT rows FROM roster_import_previews").fetchone()
    assert row is not None
    by_name = {r["username"]: r for r in row[0]}
    assert by_name["2425-3a-01"]["action"] == "create"
    assert verify_password(by_name["2425-3a-01"]["password_hash"], PASSWORD_ANA)
    assert by_name["2425-3a-02"]["action"] == "exists"
    assert by_name["2425-3a-02"]["password_hash"] is None


# --- "Uvezi" imports from the record ---------------------------------------------------


def test_import_writes_accounts_and_enrollments_and_deletes_the_record(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    url = _preview_url(logged_in_teacher, [cls])

    response = confirm(logged_in_teacher, url)

    assert response.status_code == 200
    assert "Uvezeno:" in response.get_data(as_text=True)
    assert _usernames(db) == ["2425-3a-01", "2425-3a-02"]
    assert _enrollments(db) == [("2425-3a-01", cls), ("2425-3a-02", cls)]
    assert _previews(db) == 0
    hashed = db.execute(
        "SELECT password_hash FROM students WHERE username = '2425-3a-02'"
    ).fetchone()
    assert hashed is not None
    assert verify_password(hashed[0], PASSWORD_MARKO)


def test_a_second_click_finds_no_record(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    url = _preview_url(logged_in_teacher, [_my_class(db)])
    confirm(logged_in_teacher, url)

    # A double click or a resent POST: the import worked, so no "not found" page.
    second = confirm(logged_in_teacher, url)
    assert second.status_code == 410
    page = second.get_data(as_text=True)
    assert "Ovaj pregled je već uvezen ili je istekao" in page
    assert 'href="/roster/import"' in page
    assert logged_in_teacher.get(url).status_code == 410
    assert _usernames(db) == ["2425-3a-01", "2425-3a-02"]


def test_import_without_a_csrf_token_is_refused(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    url = _preview_url(logged_in_teacher, [])

    assert logged_in_teacher.post(url).status_code == 400
    assert _usernames(db) == []
    assert _previews(db) == 1


# --- the checks run again at import ------------------------------------------------------


def test_a_student_created_by_another_teacher_since_the_preview_is_refused(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    theirs = seed_class(db, _other_teacher(db), name="Tudji", code="OTHERCLS01")
    url = _preview_url(logged_in_teacher, [mine])
    _seed_student(db, "2425-3a-02", theirs)

    response = confirm(logged_in_teacher, url)

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert NOT_YOURS_MESSAGE in page
    assert "zato se još ništa ne uvozi" in page
    assert _usernames(db) == ["2425-3a-02"]  # only the other teacher's student
    assert _enrollments(db) == [("2425-3a-02", theirs)]


@pytest.mark.parametrize(
    "read_before_the_race",
    ["find_existing_usernames", "find_students_not_taught_by"],
)
def test_a_student_created_during_the_import_is_not_enrolled(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    read_before_the_race: str,
) -> None:
    # Another teacher's import creates and enrolls 2425-3a-02 right after one of the
    # import's two reads. Whichever read it follows, nothing of ours may be written.
    mine = _my_class(db)
    theirs = seed_class(db, _other_teacher(db), name="Tudji", code="OTHERCLS01")
    url = _preview_url(logged_in_teacher, [mine])
    real = getattr(roster, read_before_the_race)

    def read_then_race(*args: object) -> set[str]:
        found: set[str] = real(*args)
        if not _usernames(db):
            _seed_student(db, "2425-3a-02", theirs)
        return found

    monkeypatch.setattr(roster, read_before_the_race, read_then_race)

    response = confirm(logged_in_teacher, url)

    assert response.status_code == 200
    assert _usernames(db) == ["2425-3a-02"]
    assert _enrollments(db) == [("2425-3a-02", theirs)]


def test_a_username_taken_just_before_the_insert_writes_nothing(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Without classes the ownership check passes, so only the unique index catches it.
    url = _preview_url(logged_in_teacher, [])
    real = find_existing_usernames

    def read_then_race(conn: psycopg.Connection, usernames: list[str]) -> set[str]:
        found = real(conn, usernames)
        db.execute(
            "INSERT INTO students (username, name, password_hash) "
            "VALUES ('2425-3a-01', 'Neko Drugi', 'x')"
        )
        db.commit()
        return found

    monkeypatch.setattr(roster, "find_existing_usernames", read_then_race)

    response = confirm(logged_in_teacher, url)

    assert CONFLICT_MESSAGE in response.get_data(as_text=True)
    assert _usernames(db) == ["2425-3a-01"]


def test_an_admin_import_treats_a_student_created_since_as_existing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    # An admin may enroll anyone, so the new student is kept as it is (D31) and
    # enrolled; the stored hash is not used.
    make_admin(db, teacher_id_of(db, EMAIL))
    mine = _my_class(db)
    theirs = seed_class(db, _other_teacher(db), name="Tudji", code="OTHERCLS01")
    url = _preview_url(logged_in_teacher, [mine])
    _seed_student(db, "2425-3a-02", theirs)

    response = confirm(logged_in_teacher, url)

    assert "Uvezeno:" in response.get_data(as_text=True)
    assert ("2425-3a-02", mine) in _enrollments(db)
    kept = db.execute(
        "SELECT password_hash FROM students WHERE username = '2425-3a-02'"
    ).fetchone()
    assert kept == ("x",)


def test_a_class_deactivated_since_the_preview_refuses_the_import(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    url = _preview_url(logged_in_teacher, [cls])
    db.execute("UPDATE classes SET active = FALSE WHERE id = %s", (cls,))
    db.commit()

    response = confirm(logged_in_teacher, url)

    assert CLASS_GONE_MESSAGE in response.get_data(as_text=True)
    assert CLASS_GONE_MESSAGE in logged_in_teacher.get(url).get_data(as_text=True)
    assert _usernames(db) == []
    assert _enrollments(db) == []


def test_a_class_no_longer_mine_refuses_the_import(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    url = _preview_url(logged_in_teacher, [cls])
    other = _other_teacher(db)
    db.execute("UPDATE classes SET teacher_id = %s WHERE id = %s", (other, cls))
    db.commit()

    response = confirm(logged_in_teacher, url)

    assert CLASS_GONE_MESSAGE in response.get_data(as_text=True)
    assert _usernames(db) == []
    assert _enrollments(db) == []


# --- who can use a record --------------------------------------------------------------


def _foreign_record(db: psycopg.Connection) -> str:
    """A valid record of another teacher, stored directly."""
    row = PreviewRow(1, "2425-3a-09", "Ana", "Ilic", "create", "hash")
    preview_id = store_preview(
        db, _other_teacher(db), "x.csv", ",", [], [row], minutes=30
    )
    db.commit()
    return f"/roster/import/{preview_id}"


def _expired_record(client: FlaskClient, db: psycopg.Connection) -> str:
    url = _preview_url(client, [])
    db.execute("UPDATE roster_import_previews SET expires_at = now() - interval '1s'")
    db.commit()
    return url


@pytest.mark.parametrize(
    "case", ["expired", "another_teacher", "missing", "not_a_uuid"]
)
def test_a_record_that_is_not_yours_to_use_shows_the_gone_page_and_writes_nothing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, case: str
) -> None:
    if case == "expired":
        url = _expired_record(logged_in_teacher, db)
    elif case == "another_teacher":
        url = _foreign_record(db)
    elif case == "missing":
        url = f"/roster/import/{uuid.uuid4()}"
    else:
        url = "/roster/import/123"

    assert logged_in_teacher.get(url).status_code == (
        404 if case == "not_a_uuid" else 410
    )
    # A POST gets the same "already imported or expired" page for all of these, so
    # another teacher's record looks like a missing one.
    posted = confirm(logged_in_teacher, url)
    if case == "not_a_uuid":
        assert posted.status_code in (404, 405)
    else:
        assert posted.status_code == 410
        assert "već uvezen ili je istekao" in posted.get_data(as_text=True)
    assert _usernames(db) == []


def test_an_admin_cannot_use_a_teachers_record(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    make_admin(db, teacher_id_of(db, EMAIL))
    url = _foreign_record(db)

    assert logged_in_teacher.get(url).status_code == 410
    assert confirm(logged_in_teacher, url).status_code == 410
    assert _usernames(db) == []
    assert _previews(db) == 1


def test_expired_records_are_deleted_when_the_next_preview_is_stored(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    _expired_record(logged_in_teacher, db)
    _foreign_record(db)  # unexpired, someone else's: must survive

    _preview_url(logged_in_teacher, [])

    assert _previews(db) == 2
    expired = db.execute(
        "SELECT count(*) FROM roster_import_previews WHERE expires_at <= now()"
    ).fetchone()
    assert expired == (0,)


# --- privacy -------------------------------------------------------------------------


def test_no_plaintext_password_in_the_record_or_the_logs(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cls = _my_class(db)
    with caplog.at_level(logging.DEBUG):
        url = _preview_url(logged_in_teacher, [cls])
        whole_record = db.execute(
            "SELECT r::text FROM roster_import_previews AS r"
        ).fetchone()
        logged_in_teacher.get(url)
        confirm(logged_in_teacher, url)

    assert whole_record is not None
    assert "2425-3a-01" in whole_record[0]  # the query does see the row
    for password in (PASSWORD_ANA, PASSWORD_MARKO):
        assert password not in whole_record[0]
        for record in caplog.records:
            assert password not in record.getMessage()
    previewed = [r.getMessage() for r in caplog.records if "roster_previewed" in r.msg]
    assert len(previewed) == 1
    assert "students_to_create=2" in previewed[0]
    assert "2425-3a" not in previewed[0]


def test_the_preview_page_never_shows_a_password_or_hash(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    page = check_file(logged_in_teacher, TWO_STUDENTS).get_data(as_text=True)

    assert PASSWORD_ANA not in page
    assert "argon2" not in page


def test_the_preview_shows_a_student_created_since_as_existing(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    # Code review: the page and the import decide from the same current state.
    cls = _my_class(db)
    url = _preview_url(logged_in_teacher, [cls])
    _seed_student(db, "2425-3a-02", cls)

    page = logged_in_teacher.get(url).get_data(as_text=True)

    assert page.count("Novi nalog") == 1
    assert "Već je Vaš učenik" in page


def test_opening_a_preview_deletes_expired_records(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    expired = _expired_record(logged_in_teacher, db)
    fresh = _preview_url(logged_in_teacher, [])
    db.execute("UPDATE roster_import_previews SET expires_at = now() - interval '1s'")
    db.commit()

    assert logged_in_teacher.get(fresh).status_code == 410
    assert logged_in_teacher.get(expired).status_code == 410
    assert _previews(db) == 0


def test_a_preview_row_repr_shows_no_name_username_or_hash() -> None:
    row = PreviewRow(2, "2425-3a-01", "Ana", "Petrovic", "create", "argon2-hash")

    assert "2425-3a" not in repr(row)
    assert "Ana" not in repr(row)
    assert "argon2" not in repr(row)


# --- review round 2 ------------------------------------------------------------------


def test_import_redirects_to_a_result_page_that_survives_a_reload(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    url = _preview_url(logged_in_teacher, [cls])

    posted = logged_in_teacher.post(
        url, data={"csrf_token": csrf_token_for(logged_in_teacher)}
    )

    assert posted.status_code == 303
    location = posted.headers["Location"]
    assert location.startswith("/roster/import/done?")
    # Counts and class ids only, never a username or a name.
    assert "2425-3a" not in location
    assert "Ana" not in location
    for _ in range(2):  # F5 on the result page shows it again
        page = logged_in_teacher.get(location)
        assert page.status_code == 200
        text = page.get_data(as_text=True)
        assert "Uvezeno:" in text
        assert "2 nova naloga" in text
        assert "Svih 2 je sada u kursu" in text
        assert f"/teacher/class/{cls}/ucenici" in text
    assert _usernames(db) == ["2425-3a-01", "2425-3a-02"]


def test_the_result_page_names_no_class_of_another_teacher(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    theirs = seed_class(db, _other_teacher(db), name="Tudji kurs", code="OTHERCLS01")

    page = logged_in_teacher.get(f"/roster/import/done?created=1&class={theirs}")

    assert "Tudji kurs" not in page.get_data(as_text=True)


def test_a_preview_the_import_would_refuse_marks_the_row_and_hides_uvezi(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    mine = _my_class(db)
    theirs = seed_class(db, _other_teacher(db), name="Tudji", code="OTHERCLS01")
    url = _preview_url(logged_in_teacher, [mine])
    _seed_student(db, "2425-3a-02", theirs)

    page = logged_in_teacher.get(url).get_data(as_text=True)

    assert NOT_YOURS_MESSAGE in page
    assert "zato se još ništa ne uvozi" in page
    assert f'action="{url}"' not in page


def test_an_existing_student_gone_since_the_preview_refuses_as_stale(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    _seed_student(db, "2425-3a-02", cls)
    url = _preview_url(logged_in_teacher, [cls])
    db.execute("DELETE FROM enrollments")
    db.execute("DELETE FROM students WHERE username = '2425-3a-02'")
    db.commit()

    page = confirm(logged_in_teacher, url).get_data(as_text=True)

    assert "Podaci su se u međuvremenu promenili. Pošaljite fajl ponovo." in page
    assert CONFLICT_MESSAGE not in page
    assert _usernames(db) == []


# --- the worker's sweep --------------------------------------------------------------


def _expired_count(db: psycopg.Connection) -> int:
    row = db.execute(
        "SELECT count(*) FROM roster_import_previews WHERE expires_at <= now()"
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_the_sweeper_deletes_expired_records_at_most_once_per_interval(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, db_url: str
) -> None:
    now = [100.0]
    sweeper = ExpiredPreviewSweeper(60, lambda: psycopg.connect(db_url), lambda: now[0])
    _expired_record(logged_in_teacher, db)

    sweeper.tick()
    assert _previews(db) == 0

    _expired_record(logged_in_teacher, db)
    now[0] += 59
    sweeper.tick()  # too soon: nothing runs
    assert _expired_count(db) == 1
    now[0] += 1
    sweeper.tick()
    assert _expired_count(db) == 0


def test_a_failing_sweep_only_logs(caplog: pytest.LogCaptureFixture) -> None:
    def broken() -> psycopg.Connection:
        raise psycopg.OperationalError("database down")

    sweeper = ExpiredPreviewSweeper(60, broken)
    with caplog.at_level(logging.WARNING):
        sweeper.tick()  # must not raise

    assert any("roster_preview_sweep_failed" in r.getMessage() for r in caplog.records)


def test_the_worker_main_loop_runs_its_tick_while_waiting() -> None:
    ticks: list[int] = []
    done = threading.Event()

    def target() -> None:
        done.wait(timeout=5)

    threads = start_threads("job", 1, target)

    def tick() -> None:
        ticks.append(1)
        if len(ticks) == 3:
            done.set()

    wait_until_one_dies(threads, poll_interval_s=0.01, on_tick=tick)

    assert len(ticks) >= 3
