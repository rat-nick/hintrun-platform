import argparse
import getpass
import re
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from flask_apps import NOTES_EXAMPLE
from web_helpers import (
    CLASS_CODE,
    EMAIL,
    PASSWORD,
    USERNAME,
    seed_class,
    seed_student,
    seed_teacher,
)

from hintrun.auth import AuthenticatedUser, authenticate
from hintrun.cli import (
    ALPHABET,
    MAX_ASSIGNMENT_TITLE_LENGTH,
    MAX_CLASS_NAME_LENGTH,
    create_assignment,
    create_class,
    create_teacher,
    main,
    reset_student_password,
    reset_teacher_password,
    run_create_assignment,
    run_create_class,
    run_create_teacher,
    run_reset_student_password,
    run_set_assignment_open,
    run_set_teacher_password,
)
from hintrun.config import load_settings
from hintrun.testcases import MAX_TEST_FILE_BYTES

NEW_PASSWORD = "brand new pass"


@pytest.fixture
def fresh(db_url: str) -> Iterator[psycopg.Connection]:
    """A second connection, so a test sees only what was really committed."""
    connection = psycopg.connect(db_url)
    try:
        yield connection
    finally:
        connection.close()


def stored_hash(conn: psycopg.Connection, teacher_id: int) -> str:
    row = conn.execute(
        "SELECT password_hash FROM teachers WHERE id = %s", (teacher_id,)
    ).fetchone()
    assert row is not None
    return str(row[0])


# --- reset_teacher_password: the work function ---


def test_reset_replaces_the_password(
    db: psycopg.Connection, fresh: psycopg.Connection
) -> None:
    teacher_id = seed_teacher(db)

    assert reset_teacher_password(db, EMAIL, NEW_PASSWORD) is True
    db.commit()

    assert authenticate(fresh, EMAIL, NEW_PASSWORD) == AuthenticatedUser(
        id=teacher_id, role="teacher"
    )
    assert authenticate(fresh, EMAIL, PASSWORD) is None


def test_reset_finds_the_teacher_regardless_of_email_case(
    db: psycopg.Connection,
) -> None:
    seed_teacher(db)

    assert reset_teacher_password(db, EMAIL.upper(), NEW_PASSWORD) is True


def test_reset_for_an_unknown_email_returns_false_and_changes_nothing(
    db: psycopg.Connection,
) -> None:
    teacher_id = seed_teacher(db)
    before = stored_hash(db, teacher_id)

    assert reset_teacher_password(db, "nobody@example.com", NEW_PASSWORD) is False

    assert stored_hash(db, teacher_id) == before


def test_reset_changes_only_the_named_teacher(db: psycopg.Connection) -> None:
    target = seed_teacher(db, email="a@example.com")
    other = seed_teacher(db, email="b@example.com")
    other_before = stored_hash(db, other)

    reset_teacher_password(db, "a@example.com", NEW_PASSWORD)

    assert stored_hash(db, other) == other_before
    assert stored_hash(db, target) != other_before


@pytest.mark.parametrize(
    "bad_password", ["short", "a" * 129, " " * 10, "has,comma1", "šifra-šifra"]
)
def test_reset_rejects_a_password_that_breaks_the_policy(
    db: psycopg.Connection, bad_password: str
) -> None:
    teacher_id = seed_teacher(db)
    before = stored_hash(db, teacher_id)

    with pytest.raises(ValueError):
        reset_teacher_password(db, EMAIL, bad_password)

    assert stored_hash(db, teacher_id) == before


def test_reset_error_message_does_not_contain_the_password(
    db: psycopg.Connection,
) -> None:
    seed_teacher(db)

    with pytest.raises(ValueError) as error:
        reset_teacher_password(db, EMAIL, "secret,x")

    assert "secret" not in str(error.value)


def test_reset_stores_a_hash_not_the_password(db: psycopg.Connection) -> None:
    teacher_id = seed_teacher(db)

    reset_teacher_password(db, EMAIL, NEW_PASSWORD)

    stored = stored_hash(db, teacher_id)
    assert stored.startswith("$argon2")
    assert NEW_PASSWORD not in stored


# --- run_set_teacher_password: the terminal side ---
#
# These call the CLI function itself, because the commit lives there. A reset that
# prints "updated" but rolls back would pass every test above.


@pytest.fixture
def cli_env(
    db_url: str, monkeypatch: pytest.MonkeyPatch, db: psycopg.Connection
) -> None:
    # connect() reads DATABASE_URL, which in a real run points at the dev database.
    monkeypatch.setenv("DATABASE_URL", db_url)


def type_passwords(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    replies = iter(answers)
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(replies))


def test_cli_commits_the_new_password(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    teacher_id = seed_teacher(db)
    type_passwords(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

    run_set_teacher_password(argparse.Namespace(email=EMAIL))

    assert authenticate(fresh, EMAIL, NEW_PASSWORD) == AuthenticatedUser(
        id=teacher_id, role="teacher"
    )
    output = capsys.readouterr()
    assert "updated" in output.out
    assert NEW_PASSWORD not in output.out + output.err


@pytest.mark.parametrize(
    ("email", "first", "second"),
    [
        (EMAIL, NEW_PASSWORD, "something else1"),  # the two entries differ
        (EMAIL, "short", "short"),  # breaks the policy
        ("nobody@example.com", NEW_PASSWORD, NEW_PASSWORD),  # unknown teacher
    ],
)
def test_cli_failure_exits_1_and_changes_nothing(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    email: str,
    first: str,
    second: str,
) -> None:
    teacher_id = seed_teacher(db)
    before = stored_hash(fresh, teacher_id)
    type_passwords(monkeypatch, first, second)

    with pytest.raises(SystemExit) as exit_info:
        run_set_teacher_password(argparse.Namespace(email=email))

    assert exit_info.value.code == 1
    assert stored_hash(fresh, teacher_id) == before
    output = capsys.readouterr()
    assert output.out == ""  # errors go to stderr
    assert "Nothing was changed" in output.err
    assert first not in output.err


# --- create_teacher: the work function ---


def teacher_count(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT count(*) FROM teachers").fetchone()
    assert row is not None
    return int(row[0])


def test_create_adds_a_teacher_who_can_log_in(
    db: psycopg.Connection, fresh: psycopg.Connection
) -> None:
    assert create_teacher(db, EMAIL, "Ana Teacher", PASSWORD) is True
    db.commit()

    user = authenticate(fresh, EMAIL, PASSWORD)
    assert user is not None
    assert user.role == "teacher"


def test_create_makes_an_ordinary_teacher_with_a_hashed_password(
    db: psycopg.Connection,
) -> None:
    create_teacher(db, EMAIL, "Ana Teacher", PASSWORD)

    row = db.execute("SELECT is_admin, password_hash FROM teachers").fetchone()
    assert row is not None
    assert row[0] is False
    assert str(row[1]).startswith("$argon2")
    assert PASSWORD not in str(row[1])


def test_create_strips_email_and_name_so_the_teacher_can_log_in(
    db: psycopg.Connection,
) -> None:
    create_teacher(db, f"  {EMAIL} ", "  Ana Teacher ", PASSWORD)

    assert authenticate(db, EMAIL, PASSWORD) is not None
    row = db.execute("SELECT name FROM teachers").fetchone()
    assert row == ("Ana Teacher",)


@pytest.mark.parametrize("second_email", [EMAIL, EMAIL.upper()])
def test_create_with_a_taken_email_returns_false_and_changes_nothing(
    db: psycopg.Connection, second_email: str
) -> None:
    teacher_id = seed_teacher(db)
    before = stored_hash(db, teacher_id)

    assert create_teacher(db, second_email, "Other", NEW_PASSWORD) is False

    assert teacher_count(db) == 1
    assert stored_hash(db, teacher_id) == before


@pytest.mark.parametrize(
    "bad_password", ["short", "a" * 129, " " * 10, "has,comma1", "šifra-šifra"]
)
def test_create_rejects_a_password_that_breaks_the_policy(
    db: psycopg.Connection, bad_password: str
) -> None:
    with pytest.raises(ValueError):
        create_teacher(db, EMAIL, "Ana Teacher", bad_password)

    assert teacher_count(db) == 0


@pytest.mark.parametrize(("email", "name"), [("", "Ana"), ("  ", "Ana"), (EMAIL, " ")])
def test_create_rejects_a_blank_email_or_name(
    db: psycopg.Connection, email: str, name: str
) -> None:
    with pytest.raises(ValueError):
        create_teacher(db, email, name, PASSWORD)

    assert teacher_count(db) == 0


def test_create_error_message_does_not_contain_the_password(
    db: psycopg.Connection,
) -> None:
    with pytest.raises(ValueError) as error:
        create_teacher(db, EMAIL, "Ana Teacher", "secret,x")

    assert "secret" not in str(error.value)


# --- run_create_teacher: the terminal side ---


def test_cli_create_commits_the_teacher(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    type_passwords(monkeypatch, PASSWORD, PASSWORD)

    run_create_teacher(argparse.Namespace(email=EMAIL, name="Ana Teacher"))

    assert authenticate(fresh, EMAIL, PASSWORD) is not None
    output = capsys.readouterr()
    assert "created" in output.out
    assert PASSWORD not in output.out + output.err


@pytest.mark.parametrize(
    ("email", "name", "first", "second"),
    [
        (EMAIL, "Ana", PASSWORD, "something else1"),  # the two entries differ
        (EMAIL, "Ana", "short", "short"),  # breaks the policy
        (EMAIL, " ", PASSWORD, PASSWORD),  # blank name
    ],
)
def test_cli_create_failure_exits_1_and_creates_nothing(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    email: str,
    name: str,
    first: str,
    second: str,
) -> None:
    type_passwords(monkeypatch, first, second)

    with pytest.raises(SystemExit) as exit_info:
        run_create_teacher(argparse.Namespace(email=email, name=name))

    assert exit_info.value.code == 1
    assert teacher_count(fresh) == 0
    output = capsys.readouterr()
    assert output.out == ""  # errors go to stderr
    assert "Nothing was created" in output.err
    assert first not in output.err


def test_cli_create_with_a_taken_email_exits_1(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_teacher(db)
    type_passwords(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

    with pytest.raises(SystemExit) as exit_info:
        run_create_teacher(argparse.Namespace(email=EMAIL.upper(), name="Other"))

    assert exit_info.value.code == 1
    assert teacher_count(fresh) == 1
    assert "already exists" in capsys.readouterr().err


# --- create_class: the work function ---


def class_rows(conn: psycopg.Connection) -> list[tuple[str, str, int]]:
    rows = conn.execute(
        "SELECT name, class_code, teacher_id FROM classes ORDER BY id"
    ).fetchall()
    return [(str(name), str(code), int(teacher_id)) for name, code, teacher_id in rows]


def test_create_class_stores_it_for_the_teacher(db: psycopg.Connection) -> None:
    teacher_id = seed_teacher(db)

    new_class = create_class(db, EMAIL, "Math 101")

    assert new_class.name == "Math 101"
    assert new_class.teacher_id == teacher_id
    assert new_class.active is True
    assert class_rows(db) == [("Math 101", new_class.class_code, teacher_id)]


def test_create_class_code_fits_the_schema(
    db: psycopg.Connection,
) -> None:
    seed_teacher(db)

    code = create_class(db, EMAIL, "Math 101").class_code

    # Same pattern as the CHECK on classes.class_code; the insert would also fail
    # on a mismatch, but this names the contract.
    assert re.fullmatch(r"[A-Z0-9]{10}", code)
    assert set(code) <= set(ALPHABET)


def test_class_code_alphabet_has_no_look_alikes() -> None:
    # Checked on the alphabet, not on a random code: a single code would only catch
    # a bad character some of the time.
    assert not set(ALPHABET) & set("IO01")
    assert len(set(ALPHABET)) == len(ALPHABET)


def test_create_class_for_an_unknown_teacher_raises_and_writes_nothing(
    db: psycopg.Connection,
) -> None:
    seed_teacher(db)

    with pytest.raises(ValueError, match="No teacher has that email"):
        create_class(db, "nobody@example.com", "Math 101")

    assert class_rows(db) == []


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_create_class_with_a_blank_name_raises_and_writes_nothing(
    db: psycopg.Connection, name: str
) -> None:
    seed_teacher(db)

    with pytest.raises(ValueError, match="cannot be empty"):
        create_class(db, EMAIL, name)

    assert class_rows(db) == []


def test_create_class_accepts_the_longest_name_and_rejects_one_more(
    db: psycopg.Connection,
) -> None:
    seed_teacher(db)

    create_class(db, EMAIL, "a" * MAX_CLASS_NAME_LENGTH)
    with pytest.raises(ValueError, match="cannot exceed"):
        create_class(db, EMAIL, "a" * (MAX_CLASS_NAME_LENGTH + 1))

    assert len(class_rows(db)) == 1


def test_create_class_strips_the_name_before_checking_and_storing(
    db: psycopg.Connection,
) -> None:
    seed_teacher(db)
    padded_longest = "  " + "a" * MAX_CLASS_NAME_LENGTH + "  "

    create_class(db, EMAIL, "  10B  ")
    create_class(db, EMAIL, padded_longest)

    names = [name for name, _, _ in class_rows(db)]
    assert names == ["10B", "a" * MAX_CLASS_NAME_LENGTH]


def test_create_class_finds_the_teacher_regardless_of_email_case(
    db: psycopg.Connection,
) -> None:
    seed_teacher(db)

    create_class(db, EMAIL.upper(), "Math 101")

    assert len(class_rows(db)) == 1


def test_create_class_gives_each_class_its_own_code_and_teacher(
    db: psycopg.Connection,
) -> None:
    first_id = seed_teacher(db, email="a@example.com")
    second_id = seed_teacher(db, email="b@example.com")

    create_class(db, "a@example.com", "Math 101")
    create_class(db, "a@example.com", "Math 101")  # same name is allowed
    create_class(db, "b@example.com", "Physics")

    rows = class_rows(db)
    assert [teacher_id for _, _, teacher_id in rows] == [first_id, first_id, second_id]
    assert len({code for _, code, _ in rows}) == 3


# --- run_create_class: the command ---


def test_cli_create_class_commits_and_prints_the_code(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    teacher_id = seed_teacher(db)

    run_create_class(argparse.Namespace(teacher_email=EMAIL, class_name="Math 101"))

    # `fresh` is a second connection, so this only sees committed rows.
    rows = class_rows(fresh)
    assert len(rows) == 1
    name, code, owner = rows[0]
    assert (name, owner) == ("Math 101", teacher_id)
    output = capsys.readouterr()
    assert f'Class "Math 101" created. Code: {code}' in output.out
    assert output.err == ""


@pytest.mark.parametrize(
    ("email", "class_name", "message"),
    [
        ("nobody@example.com", "Math 101", "No teacher has that email"),
        (EMAIL, "   ", "cannot be empty"),
    ],
)
def test_cli_create_class_failure_exits_1_and_creates_nothing(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    email: str,
    class_name: str,
    message: str,
) -> None:
    seed_teacher(db)

    with pytest.raises(SystemExit) as exit_info:
        run_create_class(argparse.Namespace(teacher_email=email, class_name=class_name))

    assert exit_info.value.code == 1
    assert class_rows(fresh) == []
    output = capsys.readouterr()
    assert output.out == ""  # errors go to stderr
    assert message in output.err
    assert "Nothing was created" in output.err


# --- create_assignment: the work function ---

# Comment and trailing newline on purpose: the text must be stored exactly as written.
VALID_TEST_FILE = """# sum of two numbers
cases:
  - name: small
    input: "1 2\\n"
    expected_output: "3\\n"
  - name: hidden
    hidden: true
    input: "10 20\\n"
    expected_output: "30\\n"
"""


def assignment_rows(conn: psycopg.Connection) -> list[tuple[str, str, str, str | None]]:
    rows = conn.execute(
        "SELECT title, description, test_file, reference_solution "
        "FROM assignments ORDER BY id"
    ).fetchall()
    return [(r[0], r[1], r[2], r[3]) for r in rows]


def make_assignment(
    conn: psycopg.Connection,
    *,
    class_code: str = CLASS_CODE,
    title: str = "Sum",
    description: str = "Add two numbers.",
    test_file: str = VALID_TEST_FILE,
    reference_solution: str | None = "print(1)\n",
    time_limit_ms: int = 2000,
    memory_limit_mb: int = 128,
) -> object:
    return create_assignment(
        conn,
        class_code,
        title,
        description,
        test_file,
        reference_solution,
        time_limit_ms,
        memory_limit_mb,
    )


@pytest.fixture
def seeded_class(db: psycopg.Connection) -> int:
    return seed_class(db, seed_teacher(db))


def test_create_assignment_stores_the_text_as_written_and_closed(
    db: psycopg.Connection, seeded_class: int
) -> None:
    record = create_assignment(
        db, CLASS_CODE, "  Sum  ", "Add.\n", VALID_TEST_FILE, "print(1)\n", 2000, 128
    )

    assert record.class_id == seeded_class
    assert assignment_rows(db) == [("Sum", "Add.\n", VALID_TEST_FILE, "print(1)\n")]
    row = db.execute(
        "SELECT open, time_limit_ms, memory_limit_mb FROM assignments WHERE id = %s",
        (record.id,),
    ).fetchone()
    assert row == (False, 2000, 128)


def test_create_assignment_without_a_reference_solution_stores_null(
    db: psycopg.Connection, seeded_class: int
) -> None:
    make_assignment(db, reference_solution=None)

    assert assignment_rows(db)[0][3] is None


@pytest.mark.parametrize(
    "test_file",
    [
        "cases: [",  # not YAML
        "",  # empty file
        "cases: []",  # no cases
        "cases:\n  - name: a\n    input: ''\n",  # missing expected_output
        "cases:\n  - name: a\n    input: ''\n    expected_ouput: ''\n",  # typo
        (
            "cases:\n  - {name: a, input: '', expected_output: ''}\n"
            "  - {name: a, input: '', expected_output: ''}\n"
        ),  # duplicate names
        "cases:\n  - {name: a, input: 12, expected_output: ''}\n",  # unquoted number
    ],
)
def test_create_assignment_with_an_invalid_test_file_writes_nothing(
    db: psycopg.Connection, seeded_class: int, test_file: str
) -> None:
    with pytest.raises(ValueError, match="Invalid test file format"):
        make_assignment(db, test_file=test_file)

    assert assignment_rows(db) == []


def test_create_assignment_checks_the_size_before_parsing(
    db: psycopg.Connection, seeded_class: int
) -> None:
    # Valid YAML in every other way, so only the size check can reject it.
    too_big = VALID_TEST_FILE + "#" * MAX_TEST_FILE_BYTES

    with pytest.raises(ValueError, match="larger than"):
        make_assignment(db, test_file=too_big)

    assert assignment_rows(db) == []


def test_create_assignment_for_an_unknown_class_code_writes_nothing(
    db: psycopg.Connection, seeded_class: int
) -> None:
    with pytest.raises(ValueError, match="No class has that code"):
        make_assignment(db, class_code="NOSUCHCODE")

    assert assignment_rows(db) == []


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"title": "   "}, "Title cannot be empty"),
        ({"title": "a" * (MAX_ASSIGNMENT_TITLE_LENGTH + 1)}, "Title cannot exceed"),
        ({"description": " \n"}, "Description cannot be empty"),
        ({"reference_solution": " \n"}, "Reference solution cannot be empty"),
        ({"time_limit_ms": 0}, "Time limit must be positive"),
        ({"time_limit_ms": -1}, "Time limit must be positive"),
        ({"memory_limit_mb": 0}, "Memory limit must be positive"),
        ({"time_limit_ms": 100}, "Time limit cannot be below 500 ms"),
        ({"time_limit_ms": 10_001}, "Time limit cannot exceed 10000 ms"),
        ({"memory_limit_mb": 4}, "Memory limit cannot be below 8 MB"),
        ({"memory_limit_mb": 257}, "Memory limit cannot exceed 256 MB"),
    ],
)
def test_create_assignment_rejects_bad_fields_and_writes_nothing(
    db: psycopg.Connection,
    seeded_class: int,
    overrides: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        make_assignment(db, **overrides)  # type: ignore[arg-type]

    assert assignment_rows(db) == []


def test_create_assignment_accepts_the_longest_title(
    db: psycopg.Connection, seeded_class: int
) -> None:
    make_assignment(db, title="a" * MAX_ASSIGNMENT_TITLE_LENGTH)

    assert len(assignment_rows(db)) == 1


# --- run_create_assignment: the command ---


def write_inputs(
    tmp_path: Path, test_file: str = VALID_TEST_FILE
) -> argparse.Namespace:
    (tmp_path / "description.md").write_text("Add two numbers.\n", encoding="utf-8")
    (tmp_path / "tests.yaml").write_text(test_file, encoding="utf-8")
    (tmp_path / "solution.py").write_text("print(1)\n", encoding="utf-8")
    return argparse.Namespace(
        class_code=CLASS_CODE,
        title="Sum",
        description_file=str(tmp_path / "description.md"),
        test_file=str(tmp_path / "tests.yaml"),
        reference_file=str(tmp_path / "solution.py"),
        time_limit_ms=2000,
        memory_limit_mb=128,
        reference_language=None,
    )


def test_cli_create_assignment_commits_and_prints_the_id(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed_class(db, seed_teacher(db))

    run_create_assignment(write_inputs(tmp_path))

    # `fresh` only sees committed rows.
    assert assignment_rows(fresh) == [
        ("Sum", "Add two numbers.\n", VALID_TEST_FILE, "print(1)\n")
    ]
    row = fresh.execute("SELECT id FROM assignments").fetchone()
    assert row is not None
    output = capsys.readouterr()
    assert f'Assignment {row[0]} "Sum" created' in output.out
    assert output.err == ""


def test_cli_create_assignment_uses_the_config_limits_when_none_are_given(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    tmp_path: Path,
) -> None:
    seed_class(db, seed_teacher(db))
    args = write_inputs(tmp_path)
    args.time_limit_ms = None
    args.memory_limit_mb = None
    args.reference_file = None

    run_create_assignment(args)

    sandbox = load_settings().sandbox
    row = fresh.execute(
        "SELECT time_limit_ms, memory_limit_mb, reference_solution FROM assignments"
    ).fetchone()
    assert row == (sandbox.timeout_s * 1000, sandbox.memory_mb, None)


def test_cli_create_assignment_with_an_invalid_test_file_exits_1_and_writes_nothing(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed_class(db, seed_teacher(db))

    with pytest.raises(SystemExit) as exit_info:
        run_create_assignment(write_inputs(tmp_path, test_file="cases: ["))

    assert exit_info.value.code == 1
    assert assignment_rows(fresh) == []
    output = capsys.readouterr()
    assert output.out == ""
    assert "Invalid test file format" in output.err
    assert "Nothing was created" in output.err


def test_cli_create_assignment_with_a_missing_file_exits_1_and_writes_nothing(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed_class(db, seed_teacher(db))
    args = write_inputs(tmp_path)
    args.description_file = str(tmp_path / "missing.md")

    with pytest.raises(SystemExit) as exit_info:
        run_create_assignment(args)

    assert exit_info.value.code == 1
    assert assignment_rows(fresh) == []
    assert "Nothing was created" in capsys.readouterr().err


def test_cli_create_assignment_with_a_file_that_is_not_utf8_exits_1(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed_class(db, seed_teacher(db))
    args = write_inputs(tmp_path)
    (tmp_path / "description.md").write_bytes(b"\xff\xfe not utf-8")

    with pytest.raises(SystemExit) as exit_info:
        run_create_assignment(args)

    assert exit_info.value.code == 1
    assert assignment_rows(fresh) == []
    assert "not valid UTF-8" in capsys.readouterr().err


# --- run_set_assignment_open: open-assignment and close-assignment ---


def seed_assignment(
    db: psycopg.Connection, class_id: int, is_open: bool = False
) -> int:
    row = db.execute(
        "INSERT INTO assignments "
        "(class_id, title, description, test_file, time_limit_ms, memory_limit_mb, open) "
        "VALUES (%s, 'A', 'd', 'cases: []', 1000, 64, %s) RETURNING id",
        (class_id, is_open),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def open_flags(conn: psycopg.Connection) -> list[bool]:
    rows = conn.execute("SELECT open FROM assignments ORDER BY id").fetchall()
    return [bool(r[0]) for r in rows]


def test_cli_open_assignment_commits_and_confirms(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assignment_id = seed_assignment(db, seed_class(db, seed_teacher(db)))

    run_set_assignment_open(
        argparse.Namespace(assignment_id=assignment_id, is_open=True)
    )

    assert open_flags(fresh) == [True]  # `fresh` only sees committed rows
    output = capsys.readouterr()
    assert f"Assignment {assignment_id} opened" in output.out
    assert output.err == ""


def test_cli_close_assignment_commits_and_confirms(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assignment_id = seed_assignment(db, seed_class(db, seed_teacher(db)), is_open=True)

    run_set_assignment_open(
        argparse.Namespace(assignment_id=assignment_id, is_open=False)
    )

    assert open_flags(fresh) == [False]
    assert f"Assignment {assignment_id} closed" in capsys.readouterr().out


def test_cli_open_assignment_changes_only_the_named_one(
    cli_env: None, db: psycopg.Connection, fresh: psycopg.Connection
) -> None:
    class_id = seed_class(db, seed_teacher(db))
    target = seed_assignment(db, class_id)
    seed_assignment(db, class_id)

    run_set_assignment_open(argparse.Namespace(assignment_id=target, is_open=True))

    assert open_flags(fresh) == [True, False]


@pytest.mark.parametrize("is_open", [True, False])
def test_cli_open_or_close_with_an_unknown_id_exits_1_and_changes_nothing(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    is_open: bool,
) -> None:
    assignment_id = seed_assignment(db, seed_class(db, seed_teacher(db)), is_open=True)

    with pytest.raises(SystemExit) as exit_info:
        run_set_assignment_open(
            argparse.Namespace(assignment_id=assignment_id + 1000, is_open=is_open)
        )

    assert exit_info.value.code == 1
    assert open_flags(fresh) == [True]
    output = capsys.readouterr()
    assert output.out == ""  # no false confirmation
    assert "Nothing was changed" in output.err


@pytest.mark.parametrize(
    ("command", "start_open", "expected"),
    [("open-assignment", False, True), ("close-assignment", True, False)],
)
def test_cli_open_and_close_commands_are_wired_to_the_right_state(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    command: str,
    start_open: bool,
    expected: bool,
) -> None:
    # Goes through the argument parser: the runner tests above pass `is_open` by hand,
    # so they cannot notice a subparser wired to the wrong value.
    assignment_id = seed_assignment(
        db, seed_class(db, seed_teacher(db)), is_open=start_open
    )
    monkeypatch.setattr("sys.argv", ["hintrun-cli", command, str(assignment_id)])

    main()

    assert open_flags(fresh) == [expected]


# --- reset_student_password: the work function ---


def student_hash(conn: psycopg.Connection, student_id: int) -> str:
    row = conn.execute(
        "SELECT password_hash FROM students WHERE id = %s", (student_id,)
    ).fetchone()
    assert row is not None
    return str(row[0])


def test_student_reset_replaces_the_password(
    db: psycopg.Connection, fresh: psycopg.Connection
) -> None:
    student_id = seed_student(db)

    assert reset_student_password(db, USERNAME, NEW_PASSWORD) is True
    db.commit()

    assert authenticate(fresh, USERNAME, NEW_PASSWORD) == AuthenticatedUser(
        id=student_id, role="student", must_change_password=True
    )
    assert authenticate(fresh, USERNAME, PASSWORD) is None


def test_student_reset_finds_the_username_regardless_of_case(
    db: psycopg.Connection,
) -> None:
    student_id = seed_student(db, username="Student01")
    before = student_hash(db, student_id)

    assert reset_student_password(db, "STUDENT01", NEW_PASSWORD) is True

    assert student_hash(db, student_id) != before


def test_student_reset_for_an_unknown_username_returns_false_and_changes_nothing(
    db: psycopg.Connection,
) -> None:
    student_id = seed_student(db)
    before = student_hash(db, student_id)

    assert reset_student_password(db, "nobody", NEW_PASSWORD) is False

    assert student_hash(db, student_id) == before


def test_student_reset_with_a_password_that_breaks_the_policy_raises(
    db: psycopg.Connection,
) -> None:
    student_id = seed_student(db)
    before = student_hash(db, student_id)

    with pytest.raises(ValueError):
        reset_student_password(db, USERNAME, "short")

    assert student_hash(db, student_id) == before


def test_student_reset_changes_only_the_named_student(db: psycopg.Connection) -> None:
    target = seed_student(db, username="2024-1a-01")
    other = seed_student(db, username="2024-1a-02")
    other_before = student_hash(db, other)

    reset_student_password(db, "2024-1a-01", NEW_PASSWORD)

    assert student_hash(db, other) == other_before
    assert student_hash(db, target) != other_before


# --- run_reset_student_password: the command ---


def test_cli_reset_student_password_commits_and_confirms(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    student_id = seed_student(db)
    type_passwords(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

    run_reset_student_password(argparse.Namespace(student_username=USERNAME))

    assert authenticate(fresh, USERNAME, NEW_PASSWORD) == AuthenticatedUser(
        id=student_id, role="student", must_change_password=True
    )
    output = capsys.readouterr()
    assert "updated" in output.out
    assert NEW_PASSWORD not in output.out + output.err


@pytest.mark.parametrize(
    ("username", "first", "second"),
    [
        (USERNAME, NEW_PASSWORD, "something else1"),  # the two entries differ
        (USERNAME, "short", "short"),  # breaks the policy
        ("nobody", NEW_PASSWORD, NEW_PASSWORD),  # unknown student
    ],
)
def test_cli_reset_student_password_failure_exits_1_and_changes_nothing(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    username: str,
    first: str,
    second: str,
) -> None:
    student_id = seed_student(db)
    before = student_hash(fresh, student_id)
    type_passwords(monkeypatch, first, second)

    with pytest.raises(SystemExit) as exit_info:
        run_reset_student_password(argparse.Namespace(student_username=username))

    assert exit_info.value.code == 1
    assert student_hash(fresh, student_id) == before
    output = capsys.readouterr()
    assert output.out == ""  # no false "updated"
    assert "Nothing was changed" in output.err
    assert first not in output.err


def test_cli_reset_student_password_is_wired_to_its_subcommand(
    cli_env: None,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
) -> None:
    student_id = seed_student(db)
    type_passwords(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)
    monkeypatch.setattr("sys.argv", ["hintrun-cli", "reset-student-password", USERNAME])

    main()

    assert authenticate(fresh, USERNAME, NEW_PASSWORD) == AuthenticatedUser(
        id=student_id, role="student", must_change_password=True
    )


def test_create_assignment_stores_the_reference_language(
    db: psycopg.Connection, seeded_class: int
) -> None:
    # FR-54: the seed's NASM example is stored with a NASM reference this way.

    record = create_assignment(
        db,
        CLASS_CODE,
        "Zbir",
        "Opis",
        VALID_TEST_FILE,
        "; asm",
        time_limit_ms=1000,
        memory_limit_mb=64,
        reference_language="nasm",
    )

    row = db.execute(
        "SELECT reference_language FROM assignments WHERE id = %s", (record.id,)
    ).fetchone()
    assert row == ("nasm",)


def test_create_assignment_refuses_an_unconfigured_reference_language(
    db: psycopg.Connection, seeded_class: int
) -> None:

    with pytest.raises(ValueError, match="not configured"):
        create_assignment(
            db,
            CLASS_CODE,
            "Zbir",
            "Opis",
            VALID_TEST_FILE,
            "x",
            time_limit_ms=1000,
            memory_limit_mb=64,
            reference_language="fortran",
        )


# --- Ticket 058: web assignments from the CLI (FR-74, FR-75) ---


def _reference_language(db: psycopg.Connection, assignment_id: int) -> object:
    row = db.execute(
        "SELECT reference_language FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert row is not None
    return row[0]


def test_create_assignment_takes_a_web_test_file_with_a_web_reference(
    db: psycopg.Connection, seeded_class: int
) -> None:
    record = create_assignment(
        db, CLASS_CODE, "Prijava", "Opis", NOTES_EXAMPLE, None, 2000, 64
    )

    assert assignment_rows(db) == [("Prijava", "Opis", NOTES_EXAMPLE, None)]
    # The first configured profile of the file's kind (config.toml: flask).
    assert _reference_language(db, record.id) == "flask"


def test_create_assignment_keeps_python_as_a_stdin_files_reference(
    db: psycopg.Connection, seeded_class: int
) -> None:
    record = create_assignment(
        db, CLASS_CODE, "Zbir", "Opis", VALID_TEST_FILE, None, 2000, 64
    )

    assert _reference_language(db, record.id) == "python"


@pytest.mark.parametrize(
    ("test_file", "language"),
    [
        pytest.param(NOTES_EXAMPLE, "python", id="program-for-a-web-file"),
        pytest.param(VALID_TEST_FILE, "flask", id="web-app-for-a-stdin-file"),
    ],
)
def test_create_assignment_refuses_a_reference_of_the_other_kind(
    db: psycopg.Connection, seeded_class: int, test_file: str, language: str
) -> None:
    with pytest.raises(ValueError, match="not configured for this kind"):
        create_assignment(
            db,
            CLASS_CODE,
            "Zbir",
            "Opis",
            test_file,
            None,
            2000,
            64,
            reference_language=language,
        )

    assert assignment_rows(db) == []


def test_create_assignment_runs_the_web_files_sql_first(
    db: psycopg.Connection, seeded_class: int
) -> None:
    broken = NOTES_EXAMPLE.replace("FROM users ORDER BY id", "FROM korisnici")

    with pytest.raises(ValueError, match="no such table: korisnici"):
        make_assignment(db, test_file=broken)

    assert assignment_rows(db) == []


def test_hintrun_create_assignment_takes_a_web_file_and_its_reference_language(
    cli_env: None,
    db: psycopg.Connection,
    fresh: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    seed_class(db, seed_teacher(db))
    db.commit()
    args = write_inputs(tmp_path, NOTES_EXAMPLE)
    monkeypatch.setattr(
        "sys.argv",
        [
            "hintrun",
            "create-assignment",
            CLASS_CODE,
            "Prijava",
            args.description_file,
            args.test_file,
            "--reference-file",
            args.reference_file,
            "--reference-language",
            "flask",
        ],
    )

    main()

    row = fresh.execute(
        "SELECT test_file, reference_language FROM assignments"
    ).fetchone()
    assert row == (NOTES_EXAMPLE, "flask")


def test_create_assignment_names_the_missing_profile_kind(
    db: psycopg.Connection, seeded_class: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A server without a Flask profile: the message is about the kind, not about a
    # reference solution nobody gave.
    monkeypatch.setattr("hintrun.cli.names_of_kind", lambda settings, kind: [])

    with pytest.raises(ValueError, match="No language for http test files"):
        make_assignment(db, test_file=NOTES_EXAMPLE, reference_solution=None)

    assert assignment_rows(db) == []
