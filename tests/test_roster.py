import string
from pathlib import Path

import pytest

from hintrun.roster import (
    DISPLAY_LIMIT,
    EXPECTED_COLUMNS,
    ImportRow,
    ParsedFile,
    Problem,
    RowResult,
    read_rows,
)

HEADER = "username,firstname,lastname,password\n"
MAX_ROWS = 2


def csv_bytes(*lines: str, header: str = HEADER) -> bytes:
    return (header + "".join(line + "\n" for line in lines)).encode()


def test_valid_file_import() -> None:
    csv_content = csv_bytes("user1,User,One,password123")

    parsed = read_rows(csv_content, MAX_ROWS)
    assert parsed.is_valid
    assert parsed.rows[0].row is not None
    assert parsed.rows[0].name == "User One"


def test_duplicate_username_with_different_case() -> None:
    csv_content = csv_bytes("user1,User,One,password123", "User1,User,Two,password456")

    parsed = read_rows(csv_content, MAX_ROWS)
    assert not parsed.is_valid
    assert len(parsed.rows) == 2
    assert parsed.rows[0].row is not None
    assert parsed.rows[1].row is None
    assert any(p.code == "duplicate_username" for p in parsed.rows[1].problems)


def test_too_many_rows() -> None:
    csv_content = csv_bytes(
        "user1,User,One,password123",
        "user2,User,Two,password456",
        "user3,User,Three,password789",
    )

    parsed = read_rows(csv_content, MAX_ROWS)
    assert not parsed.is_valid
    # The rows read before the limit was hit are kept, so the page can show them.
    assert len(parsed.rows) == MAX_ROWS
    assert any(p.code == "too_many_rows" for p in parsed.problems)


def test_file_with_bad_header() -> None:
    csv_content = csv_bytes(
        "user1,User,One,password123",
        header="username,lastname,password\n",
    )

    parsed = read_rows(csv_content, MAX_ROWS)
    assert not parsed.is_valid
    assert parsed.rows == []
    assert any(p.code == "invalid_header" for p in parsed.problems)


# --- Tests below were added after the first four, in the same style. ---

EXAMPLES = Path(__file__).parents[1] / "docs" / "examples"


def only_row(parsed: ParsedFile) -> RowResult:
    assert len(parsed.rows) == 1
    return parsed.rows[0]


def test_exactly_max_rows_is_allowed() -> None:
    csv_content = csv_bytes(
        "user1,User,One,password123",
        "user2,User,Two,password456",
    )

    parsed = read_rows(csv_content, MAX_ROWS)
    assert parsed.is_valid
    assert len(parsed.rows) == MAX_ROWS


def test_trailing_blank_lines_are_ignored() -> None:
    csv_content = csv_bytes("user1,User,One,password123", "", "")

    parsed = read_rows(csv_content, MAX_ROWS)
    assert parsed.is_valid
    assert len(parsed.rows) == 1


def test_rows_carry_their_line_numbers() -> None:
    csv_content = csv_bytes(
        "user1,User,One,password123",
        "user2,User,Two,password456",
    )

    parsed = read_rows(csv_content, MAX_ROWS)
    assert [r.line for r in parsed.rows] == [2, 3]


def test_bom_at_start_of_file_is_accepted() -> None:
    csv_content = b"\xef\xbb\xbf" + csv_bytes("user1,User,One,password123")

    parsed = read_rows(csv_content, MAX_ROWS)
    assert parsed.is_valid


def test_quoted_name_with_line_break_stays_one_row() -> None:
    csv_content = csv_bytes(
        'user1,"Us\ner",One,password123',
        "user2,User,Two,password456",
    )

    parsed = read_rows(csv_content, MAX_ROWS)
    assert parsed.is_valid
    assert len(parsed.rows) == 2


def test_file_that_is_not_utf8() -> None:
    parsed = read_rows(b"\xff\xfe\x00bad", MAX_ROWS)

    assert parsed.problems == [Problem(None, "not_utf8")]
    assert parsed.rows == []


def test_empty_file() -> None:
    parsed = read_rows(b"", MAX_ROWS)

    assert parsed.problems == [Problem(None, "empty_file")]
    assert parsed.rows == []


def test_file_with_header_only() -> None:
    parsed = read_rows(csv_bytes(), MAX_ROWS)

    assert not parsed.is_valid
    assert parsed.problems == [Problem(None, "no_rows")]


@pytest.mark.parametrize(
    ("line", "field", "code"),
    [
        ("user1,User,One,short", "password", "string_too_short"),
        ("user1,User,One,         ", "password", "password_blank"),
        ("user1,User,One," + "p" * 129, "password", "string_too_long"),
        ("user@1,User,One,password123", "username", "username_has_at"),
        ("us\x00er1,User,One,password123", "username", "username_has_control"),
        ("us\ter1,User,One,password123", "username", "username_has_control"),
        ("u" * 31 + ",User,One,password123", "username", "string_too_long"),
        (",User,One,password123", "username", "string_too_short"),
        ("user1,,One,password123", "firstname", "string_too_short"),
        ("user1,User,,password123", "lastname", "string_too_short"),
        ("user1," + "A" * 101 + ",One,password123", "firstname", "string_too_long"),
        ("user1,User," + "A" * 101 + ",password123", "lastname", "string_too_long"),
    ],
)
def test_single_field_problem(line: str, field: str, code: str) -> None:
    parsed = read_rows(csv_bytes(line), MAX_ROWS)

    row = only_row(parsed)
    assert row.problems == [Problem(field, code)]
    assert row.row is None
    assert not parsed.is_valid


def test_username_at_the_length_limit_is_accepted() -> None:
    parsed = read_rows(csv_bytes("u" * 30 + ",User,One,password123"), MAX_ROWS)

    assert parsed.is_valid


@pytest.mark.parametrize("line", ["user1,User,One", "user1,User,One,password123,extra"])
def test_wrong_number_of_columns(line: str) -> None:
    parsed = read_rows(csv_bytes(line), MAX_ROWS)

    row = only_row(parsed)
    assert row.problems == [Problem(None, "wrong_column_count")]
    assert row.row is None


def test_row_with_several_problems_appears_once() -> None:
    parsed = read_rows(csv_bytes("ab@,,,x"), MAX_ROWS)

    row = only_row(parsed)
    assert {p.code for p in row.problems} >= {"username_has_at", "string_too_short"}
    assert len(row.problems) == 4
    assert row.row is None


def test_invalid_row_does_not_stop_the_valid_ones() -> None:
    csv_content = csv_bytes(
        "user1,User,One,short",
        "user2,User,Two,password456",
    )

    parsed = read_rows(csv_content, MAX_ROWS)
    assert not parsed.is_valid
    assert parsed.rows[0].row is None
    assert parsed.rows[1].row is not None
    assert parsed.rows[1].problems == []


def test_invalid_row_still_shows_what_the_teacher_wrote() -> None:
    parsed = read_rows(csv_bytes("user1,User,One,short"), MAX_ROWS)

    row = only_row(parsed)
    assert row.username == "user1"
    assert row.name == "User One"


def test_displayed_text_is_truncated() -> None:
    parsed = read_rows(csv_bytes("user1," + "A" * 500 + ",One,password123"), MAX_ROWS)

    row = only_row(parsed)
    assert row.name == "A" * DISPLAY_LIMIT + " One"


def test_password_never_reaches_the_row_result_display() -> None:
    parsed = read_rows(csv_bytes("user1,User,One,short-secret"), MAX_ROWS)

    row = only_row(parsed)
    assert "short-secret" not in row.username
    assert "short-secret" not in row.name
    assert "short-secret" not in repr(row)


def test_password_is_hidden_in_repr_of_a_valid_row() -> None:
    parsed = read_rows(csv_bytes("user1,User,One,secret-pw-123"), MAX_ROWS)

    row = only_row(parsed)
    assert row.row is not None
    assert "secret-pw-123" not in repr(row.row)
    assert "secret-pw-123" not in repr(parsed)


def test_whitespace_is_stripped_from_username_and_names() -> None:
    parsed = read_rows(csv_bytes("  user1  ,  User  ,  One  ,password123"), MAX_ROWS)

    row = only_row(parsed).row
    assert row is not None
    assert (row.username, row.firstname, row.lastname) == ("user1", "User", "One")


def import_row(firstname: str, lastname: str) -> ImportRow:
    return ImportRow(
        username="user1", firstname=firstname, lastname=lastname, password="password123"
    )


def test_name_joins_first_and_last_name_with_one_space() -> None:
    assert import_row("Ana", "Petrović").name == "Ana Petrović"


@pytest.mark.parametrize(
    ("firstname", "lastname", "expected"),
    [
        ("Jan", "van der Berg", "Jan van der Berg"),
        ("Ana Marija", "Petrović", "Ana Marija Petrović"),
        ("Ana Marija", "Petrović Jovanović", "Ana Marija Petrović Jovanović"),
    ],
    ids=["spaced-last-name", "spaced-first-name", "both-spaced"],
)
def test_name_keeps_spaces_inside_a_name(
    firstname: str, lastname: str, expected: str
) -> None:
    assert import_row(firstname, lastname).name == expected


def test_name_is_built_from_the_stripped_parts() -> None:
    # Padding in the file must not leave a double space in the stored name.
    assert import_row("  Ana  ", "  van der Berg  ").name == "Ana van der Berg"


def test_name_of_a_parsed_row_matches_the_name_shown_on_the_page() -> None:
    parsed = read_rows(csv_bytes("user1,Jan,van der Berg,password123"), MAX_ROWS)

    result = only_row(parsed)
    assert result.row is not None
    assert result.row.name == result.name == "Jan van der Berg"


def test_name_is_not_a_field_of_the_row() -> None:
    # It is derived, so it must not appear where the row is dumped or compared.
    assert "name" not in import_row("Ana", "Petrović").model_dump()


def test_password_is_kept_exactly_as_given() -> None:
    parsed = read_rows(csv_bytes("user1,User,One, pass word 1 "), MAX_ROWS)

    row = only_row(parsed).row
    assert row is not None
    assert row.password == " pass word 1 "


# Password characters: printable ASCII only (letters, digits, space, punctuation),
# and never "," ";" or "|". Comma and semicolon are the CSV separators, so a password
# containing one breaks a teacher's spreadsheet export; the pipe is the other
# separator common in exports.
PASSWORD_PUNCTUATION = "".join(c for c in string.punctuation if c not in ",;|")


def test_password_may_use_all_printable_ascii_except_the_separators() -> None:
    password = "Aa1 " + PASSWORD_PUNCTUATION
    raw = csv_bytes(f'user1,User,One,"{password.replace(chr(34), chr(34) * 2)}"')

    parsed = read_rows(raw, MAX_ROWS)
    row = only_row(parsed).row
    assert row is not None
    assert row.password == password


@pytest.mark.parametrize(
    "password",
    [
        "pass,word1",
        "pass;word1",
        "pass|word1",
        "šifra12345",
        "Đorđe12345",
        "лозинка123",  # noqa: RUF001 - Cyrillic on purpose
        "pass\tword1",
        "pass\x7fword1",
        "pass😀word1",
    ],
    ids=[
        "comma",
        "semicolon",
        "pipe",
        "s-caron",
        "d-stroke",
        "cyrillic",
        "tab",
        "delete",
        "emoji",
    ],
)
def test_password_with_a_forbidden_character_is_rejected(password: str) -> None:
    # Quoted, so the separator cases reach the password rule instead of
    # failing earlier as a wrong column count.
    parsed = read_rows(csv_bytes(f'user1,User,One,"{password}"'), MAX_ROWS)

    row = only_row(parsed)
    assert row.problems == [Problem("password", "string_pattern_mismatch")]
    assert row.row is None


@pytest.mark.parametrize("password", ["pass;word1", "pass,word1", "pass|word1"])
def test_forbidden_separator_in_a_quoted_password_of_a_semicolon_file(
    password: str,
) -> None:
    raw = csv_bytes(f'user1;User;One;"{password}"', header=SEMICOLON_HEADER)

    parsed = read_rows(raw, MAX_ROWS)
    assert only_row(parsed).problems == [Problem("password", "string_pattern_mismatch")]


def test_short_password_with_a_forbidden_character_reports_the_length_first() -> None:
    # Pydantic stops at the first failing constraint of a field, so the teacher
    # sees the character problem only after fixing the length.
    parsed = read_rows(csv_bytes("user1,User,One,š1"), MAX_ROWS)

    assert only_row(parsed).problems == [Problem("password", "string_too_short")]


def test_rejected_password_is_not_echoed_back() -> None:
    parsed = read_rows(csv_bytes('user1,User,One,"sifra-š-tajna"'), MAX_ROWS)

    row = only_row(parsed)
    assert "tajna" not in repr(row)
    assert "tajna" not in repr(parsed)


def test_unclosed_quote_is_a_file_problem() -> None:
    parsed = read_rows(csv_bytes('user1,"User,One,password123'), MAX_ROWS)

    assert parsed.problems == [Problem(None, "malformed_csv")]
    assert not parsed.is_valid


def test_oversized_cell_is_a_file_problem_not_a_crash() -> None:
    parsed = read_rows(
        csv_bytes("user1,User," + "x" * 200_000 + ",password123"), MAX_ROWS
    )

    assert parsed.problems == [Problem(None, "malformed_csv")]


def test_windows_line_endings_are_accepted() -> None:
    raw = (
        b"username,firstname,lastname,password\r\n"
        b"user1,User,One,password123\r\n"
        b"user2,User,Two,password456\r\n"
    )

    parsed = read_rows(raw, MAX_ROWS)
    assert parsed.is_valid
    assert len(parsed.rows) == 2


@pytest.mark.parametrize(
    "header",
    [
        "username,firstname,lastname,password \n",
        "username,firstname,lastname\n",
        "user name,firstname,lastname,password\n",
        "username,username,firstname,lastname,password\n",
        "username,firstname,lastname,password,password\n",
        "username,firstname,lastname,password,extra,Password\n",
        "username,Username,firstname,lastname,password\n",
        "username;firstname;lastname;password \n",
        "username;firstname;lastname\n",
        "username;firstname;lastname;firstname;password\n",
        "username;firstname;lastname;password;PASSWORD\n",
        "username|firstname|lastname|password\n",
    ],
)
def test_required_columns_must_be_present_exactly_once(header: str) -> None:
    # Letter case does not matter, whitespace and spelling do. Two columns that
    # differ only in case are the same name, so they are ambiguous. Extra columns
    # are fine (see below) but never make up for a missing required one.
    parsed = read_rows(csv_bytes("user1,User,One,password123", header=header), MAX_ROWS)

    assert parsed.problems == [Problem(None, "invalid_header")]
    assert parsed.rows == []


@pytest.mark.parametrize(
    "header",
    [
        "Username,Firstname,Lastname,Password\n",
        "USERNAME,FIRSTNAME,LASTNAME,PASSWORD\n",
        "uSeRnAmE,fIrStNaMe,lAsTnAmE,pAsSwOrD\n",
        "Username;Firstname;Lastname;Password\n",
        "USERNAME;FIRSTNAME;LASTNAME;PASSWORD\n",
    ],
)
def test_column_names_are_case_insensitive(header: str) -> None:
    delimiter = ";" if ";" in header else ","
    line = delimiter.join(["user1", "User", "One", "password123"])

    parsed = read_rows(csv_bytes(line, header=header), MAX_ROWS)

    assert parsed.is_valid
    row = only_row(parsed).row
    assert row is not None
    assert (row.username, row.firstname, row.lastname) == ("user1", "User", "One")


def test_case_insensitive_names_map_the_right_columns() -> None:
    raw = csv_bytes(
        "password123,One,User,user1,3a",
        header="PASSWORD,LastName,FirstName,UserName,Class\n",
    )

    parsed = read_rows(raw, MAX_ROWS)
    row = only_row(parsed)
    assert row.problems == []
    assert (row.username, row.name) == ("user1", "User One")
    assert row.row is not None
    assert row.row.password == "password123"


def test_extra_column_names_may_differ_only_in_case() -> None:
    # Only the required names have to be unique. "Notes" and "notes" are two
    # extra columns and both are ignored.
    raw = csv_bytes(
        "user1,User,One,password123,a,b",
        header="username,firstname,lastname,password,Notes,notes\n",
    )

    assert read_rows(raw, MAX_ROWS).is_valid


# --- Extra columns are ignored, matching `extra="ignore"` on ImportRow. ---


def test_extra_column_after_the_required_ones_is_ignored() -> None:
    raw = csv_bytes(
        "user1,User,One,password123,anything",
        header="username,firstname,lastname,password,notes\n",
    )

    parsed = read_rows(raw, MAX_ROWS)
    assert parsed.is_valid
    row = only_row(parsed).row
    assert row is not None
    assert set(row.model_dump()) == set(EXPECTED_COLUMNS)


def test_extra_columns_between_and_before_the_required_ones_are_ignored() -> None:
    raw = csv_bytes(
        "3a,user1,x,User,y,One,password123",
        header="class,username,a,firstname,b,lastname,password\n",
    )

    parsed = read_rows(raw, MAX_ROWS)
    row = only_row(parsed).row
    assert row is not None
    assert (row.username, row.firstname, row.lastname, row.password) == (
        "user1",
        "User",
        "One",
        "password123",
    )


def test_required_columns_may_come_in_any_order() -> None:
    raw = csv_bytes(
        "password123,One,User,user1",
        header="password,lastname,firstname,username\n",
    )

    parsed = read_rows(raw, MAX_ROWS)
    row = only_row(parsed)
    assert row.problems == []
    assert row.username == "user1"
    assert row.name == "User One"
    assert row.row is not None
    assert row.row.password == "password123"


def test_extra_columns_in_a_semicolon_file_are_ignored() -> None:
    raw = csv_bytes(
        "3a;user1;User;One;password123",
        header="class;username;firstname;lastname;password\n",
    )

    parsed = read_rows(raw, MAX_ROWS)
    assert parsed.is_valid
    assert only_row(parsed).username == "user1"


def test_two_extra_columns_with_the_same_name_are_harmless() -> None:
    raw = csv_bytes(
        "user1,User,One,password123,a,b",
        header="username,firstname,lastname,password,note,note\n",
    )

    parsed = read_rows(raw, MAX_ROWS)
    assert parsed.is_valid


def test_content_of_an_extra_column_is_never_validated() -> None:
    long_garbage = "x" * 5000 + ",;|\tš\U0001f600"
    raw = csv_bytes(
        f'user1,User,One,password123,"{long_garbage}"',
        header="username,firstname,lastname,password,notes\n",
    )

    parsed = read_rows(raw, MAX_ROWS)
    assert parsed.is_valid


def test_content_of_an_extra_column_is_not_kept_or_shown() -> None:
    # An export can carry an email or phone number, which must never be stored
    # (CLAUDE.md). Ignored means dropped, not carried along.
    raw = csv_bytes(
        "user1,User,One,password123,ana@example.com,+381641234567",
        header="username,firstname,lastname,password,email,phone\n",
    )

    parsed = read_rows(raw, MAX_ROWS)
    row = only_row(parsed)
    assert parsed.is_valid
    for secret in ("ana@example.com", "+381641234567"):
        assert secret not in repr(parsed)
        assert secret not in row.username
        assert secret not in row.name
        assert row.row is not None
        assert secret not in str(row.row.model_dump())


def test_a_row_must_have_as_many_cells_as_the_header() -> None:
    header = "username,firstname,lastname,password,notes\n"
    raw = csv_bytes(
        "user1,User,One,password123",
        "user2,User,Two,password456,note,too-many",
        header=header,
    )

    parsed = read_rows(raw, max_rows=2)
    assert [r.problems for r in parsed.rows] == [
        [Problem(None, "wrong_column_count")],
        [Problem(None, "wrong_column_count")],
    ]


def test_invalid_row_shows_the_right_cells_when_columns_are_reordered() -> None:
    raw = csv_bytes(
        "Zq9-7,One,User,user1",
        header="password,lastname,firstname,username\n",
    )

    parsed = read_rows(raw, MAX_ROWS)
    row = only_row(parsed)
    assert row.problems == [Problem("password", "string_too_short")]
    assert (row.username, row.name) == ("user1", "User One")
    assert "Zq9-7" not in repr(row)


SEMICOLON_HEADER = "username;firstname;lastname;password\n"


def test_semicolon_separated_file_is_accepted() -> None:
    raw = csv_bytes(
        "user1;User;One;password123",
        "user2;User;Two;password456",
        header=SEMICOLON_HEADER,
    )

    parsed = read_rows(raw, MAX_ROWS)
    assert parsed.is_valid
    assert [r.username for r in parsed.rows] == ["user1", "user2"]


def test_semicolon_file_with_windows_line_endings() -> None:
    raw = b"username;firstname;lastname;password\r\nuser1;User;One;password123\r\n"

    parsed = read_rows(raw, MAX_ROWS)
    assert parsed.is_valid


def test_commas_are_plain_text_in_a_semicolon_file() -> None:
    raw = csv_bytes("user1;User;One, Jr;password123", header=SEMICOLON_HEADER)

    parsed = read_rows(raw, MAX_ROWS)
    row = only_row(parsed).row
    assert row is not None
    assert row.lastname == "One, Jr"


def test_quoted_semicolon_in_a_name_stays_in_one_cell() -> None:
    raw = csv_bytes('user1;User;"One; Jr";password123', header=SEMICOLON_HEADER)

    parsed = read_rows(raw, MAX_ROWS)
    row = only_row(parsed).row
    assert row is not None
    assert row.lastname == "One; Jr"


def test_semicolon_file_with_comma_rows_reports_wrong_column_count() -> None:
    raw = csv_bytes("user1,User,One,password123", header=SEMICOLON_HEADER)

    parsed = read_rows(raw, MAX_ROWS)
    row = only_row(parsed)
    assert row.problems == [Problem(None, "wrong_column_count")]


def test_comma_file_with_semicolon_rows_reports_wrong_column_count() -> None:
    parsed = read_rows(csv_bytes("user1;User;One;password123"), MAX_ROWS)

    row = only_row(parsed)
    assert row.problems == [Problem(None, "wrong_column_count")]


def test_invalid_row_does_not_reserve_its_username() -> None:
    # Only valid rows count as taken. Otherwise a typo in row 1 would make the
    # correct row 2 look like the duplicate.
    csv_content = csv_bytes(
        "user1,User,One,short",
        "user1,User,Two,password456",
    )

    parsed = read_rows(csv_content, MAX_ROWS)
    assert parsed.rows[0].problems == [Problem("password", "string_too_short")]
    assert parsed.rows[1].problems == []
    assert parsed.rows[1].row is not None


def test_blank_lines_do_not_count_towards_the_row_limit() -> None:
    csv_content = csv_bytes(
        "",
        "user1,User,One,password123",
        "",
        "user2,User,Two,password456",
        "",
    )

    parsed = read_rows(csv_content, MAX_ROWS)
    assert parsed.is_valid
    assert len(parsed.rows) == MAX_ROWS


def test_duplicate_is_detected_after_stripping_whitespace() -> None:
    csv_content = csv_bytes(
        "user1,User,One,password123",
        "  user1  ,User,Two,password456",
    )

    parsed = read_rows(csv_content, MAX_ROWS)
    assert parsed.rows[1].problems == [Problem("username", "duplicate_username")]


def test_every_repeat_of_a_username_is_flagged() -> None:
    csv_content = csv_bytes(
        "user1,User,One,password123",
        "user1,User,Two,password456",
        "USER1,User,Three,password789",
    )

    parsed = read_rows(csv_content, max_rows=3)
    assert parsed.rows[0].problems == []
    assert parsed.rows[1].problems == [Problem("username", "duplicate_username")]
    assert parsed.rows[2].problems == [Problem("username", "duplicate_username")]


@pytest.mark.parametrize(
    "line",
    [
        "user1,User,One," + "p" * 8,
        "user1,User,One," + "p" * 128,
        "user1," + "A" * 100 + ",One,password123",
        "user1,User," + "A" * 100 + ",password123",
        "u,U,O,password123",
    ],
)
def test_values_at_the_limits_are_accepted(line: str) -> None:
    parsed = read_rows(csv_bytes(line), MAX_ROWS)

    assert parsed.is_valid


def test_names_with_diacritics_are_kept() -> None:
    parsed = read_rows(csv_bytes("user1,Đorđe,Petrović,password123"), MAX_ROWS)

    row = only_row(parsed)
    assert row.name == "Đorđe Petrović"
    assert row.row is not None
    assert row.row.lastname == "Petrović"


def test_quoted_comma_in_a_name_stays_in_one_cell() -> None:
    parsed = read_rows(csv_bytes('user1,User,"One, Jr",password123'), MAX_ROWS)

    row = only_row(parsed)
    assert row.problems == []
    assert row.row is not None
    assert row.row.lastname == "One, Jr"


@pytest.mark.parametrize(
    ("line", "username", "name"),
    [
        ("user1", "user1", ""),
        ("user1,User", "user1", "User"),
        ("user1,User,One", "user1", "User One"),
    ],
)
def test_short_row_shows_the_cells_that_exist(
    line: str, username: str, name: str
) -> None:
    parsed = read_rows(csv_bytes(line), MAX_ROWS)

    row = only_row(parsed)
    assert row.problems == [Problem(None, "wrong_column_count")]
    assert (row.username, row.name) == (username, name)


# --- A file is imported entirely or not at all. ---


def test_a_valid_file_yields_every_row_to_import() -> None:
    csv_content = csv_bytes(
        "user1,User,One,password123",
        "user2,User,Two,password456",
    )

    to_import = read_rows(csv_content, MAX_ROWS).rows_to_import()

    assert [r.username for r in to_import] == ["user1", "user2"]


def test_one_bad_row_blocks_the_whole_file() -> None:
    # Row 1 is fine on its own and still must not be imported.
    csv_content = csv_bytes(
        "user1,User,One,password123",
        "user2,User,Two,short",
    )
    parsed = read_rows(csv_content, MAX_ROWS)

    assert parsed.rows[0].row is not None  # kept for display only
    with pytest.raises(ValueError):
        parsed.rows_to_import()


def test_a_duplicate_blocks_the_whole_file() -> None:
    csv_content = csv_bytes(
        "user1,User,One,password123",
        "USER1,User,Two,password456",
    )

    with pytest.raises(ValueError):
        read_rows(csv_content, MAX_ROWS).rows_to_import()


def test_a_file_problem_blocks_rows_that_were_already_read() -> None:
    # Too many rows: the first MAX_ROWS rows are valid and are returned for
    # display, but the file is rejected.
    csv_content = csv_bytes(
        "user1,User,One,password123",
        "user2,User,Two,password456",
        "user3,User,Three,password789",
    )
    parsed = read_rows(csv_content, MAX_ROWS)

    assert all(r.row is not None for r in parsed.rows)
    with pytest.raises(ValueError):
        parsed.rows_to_import()


def test_a_malformed_tail_blocks_the_rows_before_it() -> None:
    csv_content = csv_bytes(
        "user1,User,One,password123",
        'user2,"User,Two,password456',
    )
    parsed = read_rows(csv_content, MAX_ROWS)

    assert parsed.problems == [Problem(None, "malformed_csv")]
    with pytest.raises(ValueError):
        parsed.rows_to_import()


@pytest.mark.parametrize("raw", [b"", b"\xff\xfe\x00", csv_bytes()])
def test_a_file_without_rows_has_nothing_to_import(raw: bytes) -> None:
    with pytest.raises(ValueError):
        read_rows(raw, MAX_ROWS).rows_to_import()


def test_the_refusal_does_not_leak_the_file_content() -> None:
    parsed = read_rows(csv_bytes("user1,User,One,secret-pw-123,", "bad"), MAX_ROWS)

    with pytest.raises(ValueError) as error:
        parsed.rows_to_import()

    assert "secret-pw-123" not in str(error.value)
    assert "user1" not in str(error.value)


def test_documented_sample_file_is_valid() -> None:
    raw = (EXAMPLES / "roster_sample.csv").read_bytes()

    parsed = read_rows(raw, max_rows=200)
    assert parsed.is_valid
    assert len(parsed.rows) == 10


def test_documented_error_file_reports_each_kind_of_problem() -> None:
    raw = (EXAMPLES / "roster_sample_errors.csv").read_bytes()

    parsed = read_rows(raw, max_rows=200)
    assert not parsed.is_valid
    assert [r.line for r in parsed.rows if r.problems] == [4, 5, 6, 7, 8]
