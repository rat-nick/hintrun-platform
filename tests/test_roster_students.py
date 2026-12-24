import pytest
from argon2 import PasswordHasher

from hintrun import roster
from hintrun.roster import classify_rows, read_rows, students_to_create
from hintrun.roster_previews import Action

HEADER = "username,firstname,lastname,password\n"
MAX_ROWS = 5


def csv_bytes(*lines: str) -> bytes:
    return (HEADER + "".join(line + "\n" for line in lines)).encode()


def two_students() -> bytes:
    return csv_bytes(
        "user1,User,One,password123",
        "user2,Jan,van der Berg,password456",
    )


def test_classify_marks_unknown_usernames_as_create() -> None:
    parsed = read_rows(two_students(), MAX_ROWS)

    assert classify_rows(parsed, existing=set()) == {2: "create", 3: "create"}


def test_classify_marks_existing_usernames_as_exists() -> None:
    parsed = read_rows(two_students(), MAX_ROWS)

    actions = classify_rows(parsed, existing={"user2"})

    assert actions == {2: "create", 3: "exists"}


def test_classify_is_keyed_by_csv_line_so_build_view_can_use_it() -> None:
    parsed = read_rows(
        csv_bytes("", "user1,User,One,password123", "", "user2,A,B,password456"),
        MAX_ROWS,
    )

    actions: dict[int, Action] = classify_rows(parsed, existing={"user2"})

    assert actions == {3: "create", 5: "exists"}


def test_classify_compares_the_usernames_exactly_as_given() -> None:
    # find_existing_usernames returns the spellings it was given, so there is no
    # lowering here. A different spelling in `existing` is simply not a match.
    parsed = read_rows(csv_bytes("User1,User,One,password123"), MAX_ROWS)

    assert classify_rows(parsed, existing={"user1"}) == {2: "create"}


def test_classify_refuses_a_rejected_file() -> None:
    parsed = read_rows(csv_bytes("user1,User,One,short"), MAX_ROWS)

    with pytest.raises(ValueError):
        classify_rows(parsed, existing=set())


def test_new_students_carry_username_and_joined_name() -> None:
    parsed = read_rows(two_students(), MAX_ROWS)

    students = students_to_create(parsed, existing=set())

    assert [(s.username, s.name) for s in students] == [
        ("user1", "User One"),
        ("user2", "Jan van der Berg"),
    ]


def test_new_students_have_verifiable_argon2_hashes() -> None:
    parsed = read_rows(two_students(), MAX_ROWS)

    students = students_to_create(parsed, existing=set())

    assert students[0].password_hash.startswith("$argon2id$")
    assert PasswordHasher().verify(students[0].password_hash, "password123")
    assert PasswordHasher().verify(students[1].password_hash, "password456")


def test_the_plaintext_password_is_nowhere_in_a_new_student() -> None:
    parsed = read_rows(two_students(), MAX_ROWS)

    students = students_to_create(parsed, existing=set())

    assert "password123" not in repr(students)


def test_existing_students_are_not_created_again() -> None:
    parsed = read_rows(two_students(), MAX_ROWS)

    students = students_to_create(parsed, existing={"user1"})

    assert [s.username for s in students] == ["user2"]


def test_only_students_that_will_be_created_are_hashed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hashed: list[str] = []

    def fake_hash(password: str) -> str:
        hashed.append(password)
        return "hash"

    monkeypatch.setattr(roster, "hash_password", fake_hash)
    parsed = read_rows(two_students(), MAX_ROWS)

    students_to_create(parsed, existing={"user1"})

    assert hashed == ["password456"]


def test_nothing_is_hashed_for_a_rejected_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_if_called(password: str) -> str:
        raise AssertionError("a rejected file must not be hashed")

    monkeypatch.setattr(roster, "hash_password", fail_if_called)
    parsed = read_rows(
        csv_bytes("user1,User,One,password123", "user2,User,Two,short"), MAX_ROWS
    )

    with pytest.raises(ValueError):
        students_to_create(parsed, existing=set())
