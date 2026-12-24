import re
from enum import StrEnum

import argon2

# Use a single instance of the PasswordHasher for hashing passwords since creating hashers per call is expensive. The PasswordHasher is thread-safe, so it can be shared across requests.
_hasher = argon2.PasswordHasher()

DUMMY_HASH = _hasher.hash(
    "dummy_password"
)  # Used to prevent timing attacks when verifying passwords

# Printable ASCII (letters, digits, space, punctuation) except "," ";" and "|".
# Comma and semicolon are the CSV separators (D31), and a password containing one
# would split the cell; the pipe is the other separator common in exports.
PASSWORD_PATTERN = r"^[ !\"#$%&'()*+\-./:<=>?@\[\\\]^_`{}~0-9A-Za-z]+$"  # noqa: S105 - a regex, not a password

MIN_LENGTH = 8
MAX_LENGTH = 128


def hash_password(password: str) -> str:
    """Hash a password for storage."""
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Verify a stored password against one provided by user."""
    try:
        return _hasher.verify(password_hash, password)
    except (argon2.exceptions.InvalidHashError, argon2.exceptions.VerificationError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Check if a password hash needs to be rehashed."""
    return _hasher.check_needs_rehash(password_hash)


class PasswordProblem(StrEnum):
    # The values are the error codes the roster result page and its tests already key
    # on (roster.html), so the roster import can report them unchanged.
    BLANK = "password_blank"
    BAD_CHARACTERS = "string_pattern_mismatch"
    TOO_SHORT = "string_too_short"
    TOO_LONG = "string_too_long"


_PROBLEM_MESSAGES = {
    PasswordProblem.BLANK: "Password cannot be empty or whitespace only",
    PasswordProblem.BAD_CHARACTERS: "Password cannot contain ',', ';', or '|'",
    PasswordProblem.TOO_SHORT: f"Password must be at least {MIN_LENGTH} characters long",
    PasswordProblem.TOO_LONG: f"Password must be at most {MAX_LENGTH} characters long",
}


def find_password_problem(password: str) -> PasswordProblem | None:
    """Return the first rule the password breaks, or None if it is valid.

    This is the one place the password policy (FR-2d) is written down.
    """
    # Length first: a teacher fixing a short password with a comma in it should see
    # the length problem before the character problem (pinned in test_roster.py).
    if len(password) < MIN_LENGTH:
        return PasswordProblem.TOO_SHORT

    if len(password) > MAX_LENGTH:
        return PasswordProblem.TOO_LONG

    if not re.fullmatch(PASSWORD_PATTERN, password):
        return PasswordProblem.BAD_CHARACTERS

    # Only spaces pass every check above, so this one cannot move into the pattern.
    if password.strip() == "":
        return PasswordProblem.BLANK

    return None


def validate_password(password: str) -> str | None:
    """Return a message for the first broken rule, or None if the password is valid."""
    problem = find_password_problem(password)
    if problem is None:
        return None
    return _PROBLEM_MESSAGES[problem]
