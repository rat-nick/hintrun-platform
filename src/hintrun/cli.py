import argparse
import getpass
import os
import secrets
import sys
from typing import Literal, NoReturn

import psycopg

from hintrun.admin_db import admin_exists, make_teacher_admin
from hintrun.config import load_settings, school_today
from hintrun.db import connect
from hintrun.db_accounts import (
    get_student_by_username,
    get_teacher_by_email,
    insert_teacher,
    set_student_password,
    set_teacher_password,
)
from hintrun.db_assignments import (
    AssignmentRecord,
    insert_assignment,
    set_assignment_open,
)
from hintrun.db_classes import Class, get_class_id_by_code, insert_class
from hintrun.languages import DEFAULT_LANGUAGE, names_of_kind
from hintrun.limits import limit_problems
from hintrun.passwords import hash_password, validate_password
from hintrun.testcases import (
    MAX_TEST_FILE_BYTES,
    SQL_CHECK_TIMEOUT_S,
    HttpTestFile,
    check_database_sql,
    parse_test_file,
)

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # O, I, 0, 1 removed to avoid confusion
MAX_CLASS_NAME_LENGTH = 100
CLASS_CODE_LENGTH = 10
MAX_ASSIGNMENT_TITLE_LENGTH = 255  # matches assignments.title varchar(255)


def generate_class_code(n: int = CLASS_CODE_LENGTH) -> str:
    """Generate a random class code, uniform over ALPHABET.

    Length and alphabet must satisfy the CHECK constraint on classes.class_code
    (^[A-Z0-9]{10}$); nothing else enforces that link.
    """
    return "".join(secrets.choice(ALPHABET) for _ in range(n))


def create_class(conn: psycopg.Connection, teacher_email: str, name: str) -> Class:
    """Create a class with this name for the teacher with this email.

    Returns the new class. Raises ValueError, with a message that is safe to show,
    if the name is blank or longer than MAX_CLASS_NAME_LENGTH, or if no teacher has
    this email. The caller owns the transaction and decides whether to commit.
    """
    name = name.strip()
    if name == "":
        raise ValueError("Class name cannot be empty")
    if len(name) > MAX_CLASS_NAME_LENGTH:
        raise ValueError(f"Class name cannot exceed {MAX_CLASS_NAME_LENGTH} characters")

    teacher = get_teacher_by_email(conn, teacher_email)
    if teacher is None:
        raise ValueError("No teacher has that email")

    class_code = generate_class_code()

    new_class = insert_class(conn, teacher.id, name, class_code)
    return new_class


def run_create_class(args: argparse.Namespace) -> None:
    # Leaving the block normally commits; sys.exit inside it rolls back.
    with connect() as conn:
        try:
            new_class = create_class(conn, args.teacher_email, args.class_name)
        except ValueError as problem:
            fail(f"{problem}. Nothing was created.")

    print(f'Class "{new_class.name}" created. Code: {new_class.class_code}')


def create_teacher(
    conn: psycopg.Connection, email: str, name: str, password: str
) -> bool:
    """Create a teacher with this email, name and password.

    Returns False if a teacher already has this email. Raises ValueError, with a
    message that is safe to show, if the email or name is blank or the password breaks
    the policy. The caller owns the transaction and decides whether to commit.
    """
    # Stripped before storing: login compares the email exactly, so a stored trailing
    # space would lock the teacher out.
    email = email.strip()
    name = name.strip()
    if email == "":
        raise ValueError("Email cannot be empty")
    if name == "":
        raise ValueError("Name cannot be empty")

    problem = validate_password(password)
    if problem is not None:
        raise ValueError(problem)

    return insert_teacher(conn, email, name, hash_password(password))


def reset_teacher_password(
    conn: psycopg.Connection, email: str, new_password: str
) -> bool:
    """Set a new password for the teacher with this email.

    Returns False if there is no such teacher. Raises ValueError, with a message that
    is safe to show, if the password breaks the policy. The caller owns the transaction
    and decides whether to commit.
    """
    teacher = get_teacher_by_email(conn, email)
    if teacher is None:
        return False

    problem = validate_password(new_password)
    if problem is not None:
        raise ValueError(problem)

    set_teacher_password(conn, teacher.id, hash_password(new_password))
    return True


def fail(message: str) -> NoReturn:
    print(message, file=sys.stderr)
    sys.exit(1)


def run_set_teacher_password(args: argparse.Namespace) -> None:
    # getpass keeps the password out of argv, shell history and the terminal.
    password = getpass.getpass("New teacher password: ")
    confirmation = getpass.getpass("Repeat the password: ")
    if password != confirmation:
        fail("The two passwords do not match. Nothing was changed.")

    # Leaving the block normally commits; sys.exit inside it rolls back.
    with connect() as conn:
        try:
            found = reset_teacher_password(conn, args.email, password)
        except ValueError as problem:
            fail(f"{problem}. Nothing was changed.")
        if not found:
            fail("No teacher has that email. Nothing was changed.")

    print("Password updated.")


def run_create_teacher(args: argparse.Namespace) -> None:
    password = getpass.getpass("Teacher password: ")
    confirmation = getpass.getpass("Repeat the password: ")
    if password != confirmation:
        fail("The two passwords do not match. Nothing was created.")

    # Leaving the block normally commits; sys.exit inside it rolls back.
    with connect() as conn:
        try:
            created = create_teacher(conn, args.email, args.name, password)
        except ValueError as problem:
            fail(f"{problem}. Nothing was created.")
        if not created:
            fail("A teacher with that email already exists. Nothing was created.")

    print("Teacher created.")


ADMIN_EMAIL_VAR = "ADMIN_EMAIL"
ADMIN_NAME_VAR = "ADMIN_NAME"
ADMIN_PASSWORD_VAR = "ADMIN_PASSWORD"  # noqa: S105 - the variable's name, not a password
DEFAULT_ADMIN_NAME = "Administrator"

AdminResult = Literal["created", "promoted", "exists"]


def ensure_admin(
    conn: psycopg.Connection, email: str, name: str, password: str
) -> AdminResult:
    """Make sure the system has an admin, creating one from these values if not (D41).

    - "exists": some teacher is already admin. Nothing changes, even if the email
      differs or the password was changed in the environment: the variables only
      bootstrap the first admin, they never overwrite an account.
    - "promoted": a teacher with this email existed; they become admin and keep their
      password.
    - "created": a new admin teacher with this email, name and password.

    Raises ValueError, with a message that is safe to show, if a value is invalid.
    The caller owns the transaction and decides whether to commit.
    """
    if admin_exists(conn):
        return "exists"

    email = email.strip()
    # Login tells teachers from students by "@" (D29): without one, no one could log in.
    if "@" not in email:
        raise ValueError("Admin email must contain @")

    if get_teacher_by_email(conn, email) is not None:
        make_teacher_admin(conn, email)
        return "promoted"

    # insert_teacher's ON CONFLICT covers a second process creating the same email
    # at the same moment; then that row is promoted instead.
    create_teacher(conn, email, name, password)
    make_teacher_admin(conn, email)
    return "created"


def run_ensure_admin(args: argparse.Namespace) -> None:
    """Bootstrap the first admin from ADMIN_EMAIL / ADMIN_NAME / ADMIN_PASSWORD.

    Meant for the container's start command, after `dbmate up`. Safe to run on every
    start. Without ADMIN_EMAIL it does nothing and exits 0, so a deploy that does not
    use it is not blocked. Invalid values exit 1 so a broken deploy is noticed.
    """
    email = os.environ.get(ADMIN_EMAIL_VAR, "")
    name = os.environ.get(ADMIN_NAME_VAR, "") or DEFAULT_ADMIN_NAME
    password = os.environ.get(ADMIN_PASSWORD_VAR, "")
    if email.strip() == "":
        print(f"{ADMIN_EMAIL_VAR} is not set; no admin bootstrap.")
        return

    # Leaving the block normally commits; sys.exit inside it rolls back.
    with connect() as conn:
        try:
            result = ensure_admin(conn, email, name, password)
        except ValueError as problem:
            fail(f"{problem}. No admin was created.")

    if result == "exists":
        print("An admin already exists; nothing changed.")
    elif result == "promoted":
        print("The existing teacher with that email is now admin (password unchanged).")
    else:
        print(
            f"Admin created. Remove {ADMIN_PASSWORD_VAR} from the environment now; "
            "it is only read once and changing it later has no effect."
        )


_LIMIT_MESSAGES = {
    "time_too_high": "Time limit cannot exceed {max_time_ms} ms",
    "time_too_low": "Time limit cannot be below {sandbox.min_time_limit_ms} ms",
    "memory_too_high": "Memory limit cannot exceed {sandbox.memory_mb} MB",
    "memory_too_low": "Memory limit cannot be below {sandbox.min_memory_limit_mb} MB",
}


def create_assignment(
    conn: psycopg.Connection,
    class_code: str,
    title: str,
    description: str,
    test_file: str,
    reference_solution: str | None,
    time_limit_ms: int,
    memory_limit_mb: int,
    reference_language: str | None = None,
) -> AssignmentRecord:
    """Create an assignment, closed for submissions, in the class with this code.

    `reference_language` is the reference solution's language (FR-54): a configured
    one of the test file's kind (FR-75). None is Python for a stdin file and the first
    configured profile of the kind otherwise.

    Returns the new row. Raises ValueError, with a message that is safe to show, if
    the title or description is blank, the title is too long, the reference solution
    is given but blank, a limit is not positive, the test file is too large or invalid,
    or no class has this code. Everything is checked before anything is written. The
    caller owns the transaction and decides whether to commit.
    """
    title = title.strip()
    if title == "":
        raise ValueError("Title cannot be empty")
    if len(title) > MAX_ASSIGNMENT_TITLE_LENGTH:
        raise ValueError(
            f"Title cannot exceed {MAX_ASSIGNMENT_TITLE_LENGTH} characters"
        )
    if description.strip() == "":
        raise ValueError("Description cannot be empty")
    if reference_solution is not None and reference_solution.strip() == "":
        raise ValueError("Reference solution cannot be empty")
    if time_limit_ms <= 0:
        raise ValueError("Time limit must be positive")
    if memory_limit_mb <= 0:
        raise ValueError("Memory limit must be positive")
    # The same range the teacher form enforces (limits.py).
    settings = load_settings()
    sandbox = settings.sandbox
    for code in limit_problems(sandbox, time_limit_ms, memory_limit_mb):
        raise ValueError(
            _LIMIT_MESSAGES[code].format(
                sandbox=sandbox, max_time_ms=sandbox.timeout_s * 1000
            )
        )

    # Size first: the limits in the test file model apply only after YAML has built the
    # whole structure, and aliases can expand a small file into a huge one.
    if len(test_file.encode("utf-8")) > MAX_TEST_FILE_BYTES:
        raise ValueError(f"Test file is larger than {MAX_TEST_FILE_BYTES // 1024} KB")
    # Validation only. The text is stored as written, so what passed is what the worker
    # parses later.
    parsed = parse_test_file(test_file)
    if isinstance(parsed, HttpTestFile):
        # FR-74: the SQL and every check query must run on an empty database.
        check_database_sql(parsed, timeout_s=SQL_CHECK_TIMEOUT_S)
    # FR-75: a web assignment's reference is a web app, a stdin one's a program.
    names = names_of_kind(settings, parsed.kind)
    if not names:
        raise ValueError(f"No language for {parsed.kind} test files is configured")
    if reference_language is None:
        # Python for a stdin file, as before web files; else the first of the kind.
        reference_language = DEFAULT_LANGUAGE if DEFAULT_LANGUAGE in names else names[0]
    if reference_language not in names:
        raise ValueError(
            "The reference solution's language is not configured for this kind of "
            "test file"
        )

    class_id = get_class_id_by_code(conn, class_code)
    if class_id is None:
        raise ValueError("No class has that code")

    return insert_assignment(
        conn,
        class_id=class_id,
        title=title,
        description=description,
        test_file=test_file,
        reference_solution=reference_solution,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        reference_language=reference_language,
    )


def read_text_file(path: str, what: str) -> str:
    # UTF-8 explicitly: the default depends on the machine's locale, and descriptions
    # contain non-ASCII letters.
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except UnicodeDecodeError:
        fail(f"The {what} is not valid UTF-8: {path}. Nothing was created.")
    except OSError as problem:
        fail(
            f"Cannot read the {what} ({problem.strerror}): {path}. Nothing was created."
        )


def run_create_assignment(args: argparse.Namespace) -> None:
    description = read_text_file(args.description_file, "description file")
    test_file = read_text_file(args.test_file, "test file")
    reference_solution = None
    if args.reference_file is not None:
        reference_solution = read_text_file(args.reference_file, "reference solution")

    time_limit_ms = args.time_limit_ms
    memory_limit_mb = args.memory_limit_mb
    if time_limit_ms is None or memory_limit_mb is None:
        sandbox = load_settings().sandbox
        if time_limit_ms is None:
            time_limit_ms = sandbox.timeout_s * 1000
        if memory_limit_mb is None:
            memory_limit_mb = sandbox.memory_mb

    # Leaving the block normally commits; sys.exit inside it rolls back.
    with connect() as conn:
        try:
            record = create_assignment(
                conn,
                args.class_code,
                args.title,
                description,
                test_file,
                reference_solution,
                time_limit_ms,
                memory_limit_mb,
                args.reference_language,
            )
        except ValueError as problem:
            fail(f"{problem}. Nothing was created.")

    print(f'Assignment {record.id} "{record.title}" created. It starts closed.')


def run_set_assignment_open(args: argparse.Namespace) -> None:
    """Open or close an assignment for submissions, as args.is_open says.

    Exits with code 1 if no assignment has this ID, or when opening an archived one
    (FR-39: it stays closed until restored). Commits on success.
    """
    # Leaving the block normally commits; sys.exit inside it rolls back.
    with connect() as conn:
        found = set_assignment_open(
            conn, args.assignment_id, args.is_open, school_today(load_settings())
        )
        if not found:
            fail(
                f"No assignment has ID {args.assignment_id}, or it is archived. "
                "Nothing was changed."
            )

    state = "opened" if args.is_open else "closed"
    print(f"Assignment {args.assignment_id} {state} for submissions.")


def reset_student_password(
    conn: psycopg.Connection, username: str, new_password: str
) -> bool:
    """Set a new password for the student with this username.

    Returns False if there is no such student. Raises ValueError, with a message that
    is safe to show, if the password breaks the policy. The caller owns the transaction
    and decides whether to commit.
    """
    student = get_student_by_username(conn, username)
    if student is None:
        return False

    problem = validate_password(new_password)
    if problem is not None:
        raise ValueError(problem)

    set_student_password(conn, student.id, hash_password(new_password))
    return True


def run_reset_student_password(args: argparse.Namespace) -> None:
    # getpass keeps the password out of argv, shell history and the terminal.
    password = getpass.getpass("New student password: ")
    confirmation = getpass.getpass("Repeat the password: ")
    if password != confirmation:
        fail("The two passwords do not match. Nothing was changed.")

    # Leaving the block normally commits; sys.exit inside it rolls back.
    with connect() as conn:
        try:
            found = reset_student_password(conn, args.student_username, password)
        except ValueError as problem:
            fail(f"{problem}. Nothing was changed.")
        if not found:
            fail("No student has that username. Nothing was changed.")

    print(f"Password for student {args.student_username} updated.")


def main() -> None:
    parser = argparse.ArgumentParser(description="hintrun command line interface")
    subparsers = parser.add_subparsers(
        title="subcommands", dest="command", required=True
    )
    create_teacher_parser = subparsers.add_parser(
        "create-teacher", help="Create a new teacher"
    )
    create_teacher_parser.add_argument("email", help="Email of the new teacher")
    create_teacher_parser.add_argument("name", help="Name of the new teacher")
    create_teacher_parser.set_defaults(func=run_create_teacher)

    set_password_parser = subparsers.add_parser(
        "set-teacher-password", help="Set a new password for a teacher"
    )
    set_password_parser.add_argument("email", help="Email of the teacher")
    set_password_parser.set_defaults(func=run_set_teacher_password)

    create_class_parser = subparsers.add_parser(
        "create-class", help="Create a new class for a teacher"
    )
    create_class_parser.add_argument("teacher_email", help="Email of the teacher")
    create_class_parser.add_argument("class_name", help="Name of the new class")
    create_class_parser.set_defaults(func=run_create_class)

    create_assignment_parser = subparsers.add_parser(
        "create-assignment", help="Create a new assignment for a class"
    )
    create_assignment_parser.add_argument("class_code", help="Code of the class")
    create_assignment_parser.add_argument("title", help="Title of the assignment")
    create_assignment_parser.add_argument(
        "description_file", help="Path to the description (Markdown) file"
    )
    create_assignment_parser.add_argument(
        "test_file", help="Path to the test cases (YAML) file"
    )
    create_assignment_parser.add_argument(
        "--reference-file", help="Path to a reference solution (optional)"
    )
    create_assignment_parser.add_argument(
        "--reference-language",
        help=(
            "Language profile of the reference solution (default: the first configured "
            "one of the test file's kind, e.g. flask for a kind: http file)"
        ),
    )
    create_assignment_parser.add_argument(
        "--time-limit-ms",
        type=int,
        help="Time limit per case in milliseconds (default: sandbox.timeout_s)",
    )
    create_assignment_parser.add_argument(
        "--memory-limit-mb",
        type=int,
        help="Memory limit in megabytes (default: sandbox.memory_mb)",
    )
    create_assignment_parser.set_defaults(func=run_create_assignment)

    open_assignment_parser = subparsers.add_parser(
        "open-assignment", help="Open an assignment for submissions"
    )
    open_assignment_parser.add_argument(
        "assignment_id", type=int, help="ID of the assignment to open"
    )
    open_assignment_parser.set_defaults(func=run_set_assignment_open, is_open=True)

    close_assignment_parser = subparsers.add_parser(
        "close-assignment", help="Close an assignment for submissions"
    )
    close_assignment_parser.add_argument(
        "assignment_id", type=int, help="ID of the assignment to close"
    )
    close_assignment_parser.set_defaults(func=run_set_assignment_open, is_open=False)

    reset_student_password_parser = subparsers.add_parser(
        "reset-student-password", help="Reset a student's password"
    )
    reset_student_password_parser.add_argument(
        "student_username", help="Username of the student whose password to reset"
    )
    reset_student_password_parser.set_defaults(func=run_reset_student_password)

    ensure_admin_parser = subparsers.add_parser(
        "ensure-admin",
        help=(
            f"Create the first admin from {ADMIN_EMAIL_VAR}, {ADMIN_NAME_VAR} and "
            f"{ADMIN_PASSWORD_VAR} if no admin exists (run on every deploy)"
        ),
    )
    ensure_admin_parser.set_defaults(func=run_ensure_admin)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
