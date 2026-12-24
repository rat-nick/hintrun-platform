import pytest
from argon2 import PasswordHasher

from hintrun.passwords import (
    DUMMY_HASH,
    MAX_LENGTH,
    MIN_LENGTH,
    PasswordProblem,
    find_password_problem,
    hash_password,
    needs_rehash,
    validate_password,
    verify_password,
)


def test_hash_starts_with_correct_prefix() -> None:
    password = "mysecretpassword"
    hashed = hash_password(password)

    assert hashed.startswith(
        "$argon2"
    )  # Check that the hash starts with the expected prefix


def test_verify_password() -> None:
    password = "mysecretpassword"
    hashed = hash_password(password)
    ph = PasswordHasher()

    assert ph.verify(
        hashed, password
    )  # Verify that the hashed password matches the original password


def test_two_hashes_are_different() -> None:
    password = "mysecretpassword"
    hashed1 = hash_password(password)
    hashed2 = hash_password(password)

    assert hashed1 != hashed2  # Each hash should be unique due to salting


def test_hash_doesnt_reveal_password() -> None:
    password = "mysecretpassword"
    hashed = hash_password(password)

    assert (
        password not in hashed
    )  # The original password should not be present in the hash


def test_verify_right_password() -> None:
    assert (
        verify_password(hash_password("mysecretpassword"), "mysecretpassword") is True
    )


def test_verify_wrong_password() -> None:
    assert verify_password(hash_password("mysecretpassword"), "other") is False


def test_verify_argon2_shaped_invalid_hash() -> None:
    invalid_hash = "$argon2id$v=19$m=65536,t=3,p=4$invalidsalt$invalidhash"

    assert verify_password(invalid_hash, "mysecretpassword") is False


@pytest.mark.parametrize("stored", ["", "plaintext", "$argon2id$truncated"])
def test_verify_garbage_hash_is_false_not_an_error(stored: str) -> None:
    # A broken row must look like a failed login, not a 500 that marks the account.
    assert verify_password(stored, "mysecretpassword") is False


def test_dummy_hash_is_valid_and_never_matches() -> None:
    assert DUMMY_HASH.startswith("$argon2")
    assert verify_password(DUMMY_HASH, "anything") is False


def test_the_apps_own_hash_cost_is_argon2s_recommended_one() -> None:
    # DUMMY_HASH is made when the module loads, before conftest.py swaps in a cheap
    # hasher for the tests, so it still shows the cost production uses.
    assert PasswordHasher().check_needs_rehash(DUMMY_HASH) is False


def test_needs_rehash_false_for_current_hash() -> None:
    assert needs_rehash(hash_password("mysecretpassword")) is False


def test_needs_rehash_true_for_weaker_hash() -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)

    assert needs_rehash(weak.hash("mysecretpassword")) is True


# The policy is FR-2d / D31: 8 to 128 printable ASCII characters, none of "," ";" "|",
# not only spaces, never trimmed.
@pytest.mark.parametrize(
    ("password", "expected"),
    [
        ("a" * (MIN_LENGTH - 1), PasswordProblem.TOO_SHORT),
        ("", PasswordProblem.TOO_SHORT),
        ("a" * MIN_LENGTH, None),
        ("a" * MAX_LENGTH, None),
        ("a" * (MAX_LENGTH + 1), PasswordProblem.TOO_LONG),
        (" " * MIN_LENGTH, PasswordProblem.BLANK),
        (" " * MAX_LENGTH, PasswordProblem.BLANK),
        (" abcdefg", None),
        ("abc defg", None),
        ("abcdefg,", PasswordProblem.BAD_CHARACTERS),
        ("abcdefg;", PasswordProblem.BAD_CHARACTERS),
        ("abcdefg|", PasswordProblem.BAD_CHARACTERS),
        ("abcdefgš", PasswordProblem.BAD_CHARACTERS),
        ("abcdefg😀", PasswordProblem.BAD_CHARACTERS),
        ("abcdefg\tx", PasswordProblem.BAD_CHARACTERS),
        ("abcdefg\n", PasswordProblem.BAD_CHARACTERS),
        # Length is reported before characters, so a short password with a comma is
        # first told it is short.
        ("a,", PasswordProblem.TOO_SHORT),
    ],
)
def test_find_password_problem(password: str, expected: PasswordProblem | None) -> None:
    assert find_password_problem(password) is expected


def test_every_printable_ascii_except_the_separators_is_allowed() -> None:
    allowed = [chr(c) for c in range(0x20, 0x7F) if chr(c) not in ",;|"]

    assert find_password_problem("".join(allowed)) is None


@pytest.mark.parametrize("separator", [",", ";", "|"])
def test_each_separator_is_rejected(separator: str) -> None:
    assert (
        find_password_problem(f"abcdefg{separator}") is PasswordProblem.BAD_CHARACTERS
    )


def test_validate_password_is_none_for_a_valid_password() -> None:
    assert validate_password("correct horse") is None


@pytest.mark.parametrize("problem", list(PasswordProblem))
def test_every_problem_has_a_message(problem: PasswordProblem) -> None:
    # A problem without a message would be a KeyError at the CLI, after the teacher
    # has typed the password twice.
    samples = {
        PasswordProblem.TOO_SHORT: "short",
        PasswordProblem.TOO_LONG: "a" * (MAX_LENGTH + 1),
        PasswordProblem.BAD_CHARACTERS: "abcdefg,",
        PasswordProblem.BLANK: " " * MIN_LENGTH,
    }

    message = validate_password(samples[problem])

    assert isinstance(message, str)
    assert message != ""


def test_the_message_never_contains_the_password() -> None:
    message = validate_password("secret,x")

    assert message is not None
    assert "secret" not in message
