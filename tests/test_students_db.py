import psycopg
import psycopg.errors
import pytest
from argon2 import PasswordHasher
from db_helpers import insert_student

from hintrun.db_accounts import NewStudent, find_existing_usernames, insert_students
from hintrun.passwords import hash_password
from hintrun.roster import classify_rows, read_rows, students_to_create

HEADER = "username,firstname,lastname,password\n"


def new_student(username: str, name: str = "New Student") -> NewStudent:
    return NewStudent(username, name, hash_password("password123"))


def student_row(conn: psycopg.Connection, username: str) -> tuple[str, str] | None:
    row = conn.execute(
        "SELECT name, password_hash FROM students WHERE lower(username) = lower(%s)",
        (username,),
    ).fetchone()
    return (row[0], row[1]) if row else None


def count_students(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT count(*) FROM students").fetchone()
    assert row is not None
    return int(row[0])


# --- find_existing_usernames ---


def test_finds_nothing_for_an_empty_list(conn: psycopg.Connection) -> None:
    insert_student(conn, "2024-1a-01")

    assert find_existing_usernames(conn, []) == set()


def test_finds_a_username_that_exists(conn: psycopg.Connection) -> None:
    insert_student(conn, "2024-1a-01")

    found = find_existing_usernames(conn, ["2024-1a-01", "2024-1a-02"])

    assert found == {"2024-1a-01"}


def test_finds_a_username_with_different_letter_case_in_the_input(
    conn: psycopg.Connection,
) -> None:
    insert_student(conn, "2024-1a-01")

    assert find_existing_usernames(conn, ["2024-1A-01"]) == {"2024-1A-01"}


def test_finds_a_username_with_different_letter_case_in_the_database(
    conn: psycopg.Connection,
) -> None:
    insert_student(conn, "Student-A")

    assert find_existing_usernames(conn, ["student-a"]) == {"student-a"}


def test_returns_the_spelling_that_was_passed_in(conn: psycopg.Connection) -> None:
    # The classifier compares these strings with the file's usernames, so they must
    # come back unchanged and not as the database's spelling.
    insert_student(conn, "Student-A")

    assert find_existing_usernames(conn, ["STUDENT-A"]) == {"STUDENT-A"}


def test_does_not_match_a_username_that_only_contains_another(
    conn: psycopg.Connection,
) -> None:
    insert_student(conn, "2024-1a-01")

    assert find_existing_usernames(conn, ["2024-1a-0", "2024-1a-011"]) == set()


def test_a_wildcard_in_a_username_matches_nothing(conn: psycopg.Connection) -> None:
    insert_student(conn, "2024-1a-01")

    assert find_existing_usernames(conn, ["%", "2024-1a-0_"]) == set()


# --- insert_students ---


def test_inserts_students_with_name_and_hash(conn: psycopg.Connection) -> None:
    created = insert_students(
        conn,
        [new_student("user1", "User One"), new_student("user2", "Jan van der Berg")],
    )

    assert created == 2
    row = student_row(conn, "user2")
    assert row is not None
    name, password_hash = row
    assert name == "Jan van der Berg"
    assert PasswordHasher().verify(password_hash, "password123")


def test_inserting_no_students_changes_nothing(conn: psycopg.Connection) -> None:
    before = count_students(conn)

    assert insert_students(conn, []) == 0
    assert count_students(conn) == before


def test_a_username_that_already_exists_is_an_error(conn: psycopg.Connection) -> None:
    insert_student(conn, "user1")

    with pytest.raises(psycopg.errors.UniqueViolation):
        insert_students(conn, [new_student("USER1")])


def test_a_failure_halfway_leaves_none_of_the_students(db_url: str) -> None:
    # Autocommit, so there is no surrounding transaction to hide a partial insert:
    # the statement itself has to be all or nothing.
    students = [
        new_student("atomic1"),
        new_student("atomic2"),
        new_student("ATOMIC1"),  # the same username in another letter case
    ]
    with psycopg.connect(db_url, autocommit=True) as auto:
        try:
            with pytest.raises(psycopg.errors.UniqueViolation):
                insert_students(auto, students)

            assert student_row(auto, "atomic1") is None
            assert student_row(auto, "atomic2") is None
        finally:
            auto.execute("DELETE FROM students WHERE username ILIKE 'atomic%'")


def test_inserting_does_not_commit(db_url: str, conn: psycopg.Connection) -> None:
    # Called first on a fresh connection, it must still leave the commit to the caller.
    insert_students(conn, [new_student("uncommitted1")])

    with psycopg.connect(db_url) as other:
        assert student_row(other, "uncommitted1") is None


def test_a_failed_insert_can_be_rolled_back_and_the_connection_reused(
    conn: psycopg.Connection,
) -> None:
    with pytest.raises(psycopg.errors.UniqueViolation):
        insert_students(conn, [new_student("user1"), new_student("user1")])
    conn.rollback()

    assert insert_students(conn, [new_student("user3")]) == 1


# --- the whole import, as the route will run it ---


def run_import(conn: psycopg.Connection, csv_text: str) -> dict[int, str]:
    parsed = read_rows((HEADER + csv_text).encode(), max_rows=50)
    usernames = [row.username for row in parsed.rows_to_import()]
    existing = find_existing_usernames(conn, usernames)
    actions = classify_rows(parsed, existing)
    insert_students(conn, students_to_create(parsed, existing))
    return dict(actions)


def test_import_creates_new_students_and_leaves_existing_ones_alone(
    conn: psycopg.Connection,
) -> None:
    insert_student(conn, "2024-1a-01")  # name 'Student One', hash 'hashed_password'
    before = student_row(conn, "2024-1a-01")

    actions = run_import(
        conn,
        "2024-1A-01,Someone,Else,password123\nnew1,New,One,password456\n",
    )

    assert actions == {2: "exists", 3: "create"}
    assert student_row(conn, "2024-1a-01") == before  # name and hash untouched
    created = student_row(conn, "new1")
    assert created is not None
    assert created[0] == "New One"
    assert PasswordHasher().verify(created[1], "password456")
    assert count_students(conn) == 2


def test_importing_the_same_file_twice_creates_nothing_the_second_time(
    conn: psycopg.Connection,
) -> None:
    text = "user1,User,One,password123\nuser2,User,Two,password456\n"

    first = run_import(conn, text)
    after_first = count_students(conn)
    second = run_import(conn, text)

    assert set(first.values()) == {"create"}
    assert set(second.values()) == {"exists"}
    assert count_students(conn) == after_first


def test_a_file_with_only_existing_students_is_accepted(
    conn: psycopg.Connection,
) -> None:
    insert_student(conn, "user1")

    actions = run_import(conn, "user1,User,One,password123\n")

    assert actions == {2: "exists"}
    assert count_students(conn) == 1


def test_the_stored_hash_is_never_the_plaintext(conn: psycopg.Connection) -> None:
    run_import(conn, "user1,User,One,password123\n")

    row = student_row(conn, "user1")
    assert row is not None
    assert "password123" not in row[1]
