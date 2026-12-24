import pytest

from hintrun.roster import Problem, build_view, read_rows
from hintrun.roster_previews import Action

HEADER = "username,firstname,lastname,password\n"
MAX_ROWS = 5

# Lines 2 and 3 of a file with two students.
TWO_ACTIONS: dict[int, Action] = {2: "create", 3: "exists"}


def csv_bytes(*lines: str) -> bytes:
    return (HEADER + "".join(line + "\n" for line in lines)).encode()


def valid_file() -> bytes:
    return csv_bytes(
        "user1,User,One,password123",
        "user2,User,Two,password456",
    )


def test_valid_file_gets_an_action_for_every_row() -> None:
    parsed = read_rows(valid_file(), MAX_ROWS)

    view = build_view(parsed, TWO_ACTIONS, committed=False)

    assert [(r.line, r.action) for r in view.rows] == [
        (2, "create"),
        (3, "exists"),
    ]
    assert view.file_problems == []
    assert not view.committed


def test_row_view_carries_the_display_fields() -> None:
    parsed = read_rows(valid_file(), MAX_ROWS)

    view = build_view(parsed, TWO_ACTIONS, committed=False)

    assert (view.rows[0].username, view.rows[0].name) == ("user1", "User One")
    assert view.rows[0].problems == []


def test_committed_flag_is_passed_through_for_a_valid_file() -> None:
    parsed = read_rows(valid_file(), MAX_ROWS)

    view = build_view(parsed, TWO_ACTIONS, committed=True)

    assert view.committed


def test_one_bad_row_removes_the_action_from_every_row() -> None:
    # The good row must not look like a new account: nothing is imported.
    parsed = read_rows(
        csv_bytes("user1,User,One,password123", "user2,User,Two,short"), MAX_ROWS
    )

    view = build_view(parsed, TWO_ACTIONS, committed=False)

    assert [r.action for r in view.rows] == [None, None]
    assert view.rows[0].problems == []
    assert view.rows[1].problems == [Problem("password", "string_too_short")]


def test_actions_are_not_needed_for_a_rejected_file() -> None:
    parsed = read_rows(csv_bytes("user1,User,One,short"), MAX_ROWS)

    view = build_view(parsed, {}, committed=False)

    assert view.rows[0].action is None


def test_file_problems_are_passed_on_and_clear_the_actions() -> None:
    # Too many rows: the rows already read are valid, but the file is rejected.
    parsed = read_rows(valid_file(), max_rows=1)

    view = build_view(parsed, TWO_ACTIONS, committed=False)

    assert view.file_problems == [Problem(None, "too_many_rows")]
    assert [r.action for r in view.rows] == [None]


def test_file_without_rows_gives_an_empty_table() -> None:
    parsed = read_rows(b"", MAX_ROWS)

    view = build_view(parsed, {}, committed=False)

    assert view.rows == []
    assert view.file_problems == [Problem(None, "empty_file")]


def test_a_rejected_file_cannot_be_reported_as_committed() -> None:
    parsed = read_rows(csv_bytes("user1,User,One,short"), MAX_ROWS)

    with pytest.raises(ValueError):
        build_view(parsed, {}, committed=True)


def test_a_valid_file_needs_an_action_for_every_row() -> None:
    parsed = read_rows(valid_file(), MAX_ROWS)

    with pytest.raises(KeyError):
        build_view(parsed, {2: "create"}, committed=False)


def test_actions_for_unknown_lines_are_ignored() -> None:
    parsed = read_rows(valid_file(), MAX_ROWS)

    view = build_view(parsed, {**TWO_ACTIONS, 99: "exists"}, committed=False)

    assert [r.line for r in view.rows] == [2, 3]


def test_rows_keep_the_order_of_the_file() -> None:
    parsed = read_rows(
        csv_bytes(
            "user3,User,Three,password789",
            "user1,User,One,password123",
            "user2,User,Two,password456",
        ),
        MAX_ROWS,
    )
    actions: dict[int, Action] = {2: "exists", 3: "create", 4: "create"}

    view = build_view(parsed, actions, committed=False)

    assert [r.username for r in view.rows] == ["user3", "user1", "user2"]


@pytest.mark.parametrize(
    "raw",
    [
        csv_bytes("user1,User,One,secret-pw-123"),
        csv_bytes("user1,User,One,secret-pw-123", "user1,User,Two,secret-pw-456"),
        csv_bytes("user1,User,One,secret-pw-123,", "bad"),
    ],
    ids=["valid", "duplicate", "bad-column-count"],
)
def test_the_password_is_nowhere_in_the_view(raw: bytes) -> None:
    parsed = read_rows(raw, MAX_ROWS)
    actions: dict[int, Action] = {2: "create", 3: "create"}

    view = build_view(parsed, actions, committed=False)

    assert "secret-pw" not in repr(view)
    assert "secret-pw" not in str(view)
