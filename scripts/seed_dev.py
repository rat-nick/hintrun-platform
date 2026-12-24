"""Reset the local dev database to a known demo state.

    make seed

Wipes every teacher, student, class, assignment, submission and hint in the database
DATABASE_URL points at, then creates: one teacher, a Python class with three open
assignments, a NASM class (FR-55), a C/C++ class (FR-83) and a Flask class (FR-75) with
one each, all read from docs/examples, and one student enrolled in all of them. Run it as often as you like:
every run ends in the same state, with the same logins and the same class code.

Dev only. It refuses to touch a database that is not on this machine, because it
deletes everything first. The data is invented (example.com, a made-up student).
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

from hintrun.cli import create_assignment, create_teacher
from hintrun.config import load_settings, school_today
from hintrun.db_accounts import (
    NewStudent,
    get_student_by_username,
    get_teacher_by_email,
    insert_students,
)
from hintrun.db_assignments import set_assignment_open
from hintrun.db_classes import enroll_student, insert_class, set_class_languages
from hintrun.passwords import hash_password

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = REPO_ROOT / "docs" / "examples"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}

TEACHER_EMAIL = "nastavnik@example.com"
TEACHER_NAME = "Demo Nastavnik"
TEACHER_PASSWORD = "nastavnik-demo"  # noqa: S105 - a fake dev login, printed on purpose
STUDENT_USERNAME = "2526-1a-01"
STUDENT_NAME = "Demo Učenik"
STUDENT_PASSWORD = "ucenik-demo"  # noqa: S105 - a fake dev login, printed on purpose
CLASS_NAME = "1a demo"
# Fixed, not random like the CLI's, so the code is the same after every reset.
# Must match the classes.class_code CHECK: ten of A-Z and 0-9.
CLASS_CODE = "DEMOKLASA1"
# FR-55: a class that allows NASM only, with one assignment in it.
NASM_CLASS_NAME = "1a NASM demo"
NASM_CLASS_CODE = "DEMONASM01"
# FR-83: a class that allows C and C++, with one assignment in it.
C_CPP_CLASS_NAME = "1a C/C++ demo"
C_CPP_CLASS_CODE = "DEMOCCPP01"
# FR-75: a class that allows Flask only, with one web assignment in it.
FLASK_CLASS_NAME = "1a Flask demo"
FLASK_CLASS_CODE = "DEMOFLASK1"


@dataclass(frozen=True)
class ExampleAssignment:
    folder: str
    title: str
    class_code: str = CLASS_CODE
    # The reference solution's file and language (FR-54).
    solution: str = "solution.py"
    language: str = "python"


ASSIGNMENTS = [
    ExampleAssignment("assignment_sum", "Zbir brojeva"),
    ExampleAssignment("assignment_max", "Najveći od tri broja"),
    ExampleAssignment("assignment_vowels", "Brojanje samoglasnika"),
    ExampleAssignment(
        "assignment_nasm_sum",
        "Zbir brojeva u asembleru",
        class_code=NASM_CLASS_CODE,
        solution="solution.asm",
        language="nasm",
    ),
    ExampleAssignment(
        "assignment_cpp_sum",
        "Zbir velikih brojeva (C/C++)",
        class_code=C_CPP_CLASS_CODE,
        solution="solution.cpp",
        language="cpp",
    ),
    ExampleAssignment(
        "assignment_flask_shop",
        "Prodavnica (Flask)",
        class_code=FLASK_CLASS_CODE,
        solution="app.py",
        language="flask",
    ),
]


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL is not set. Run through `make seed`, which loads .env.")
    host = conninfo_to_dict(url).get("host") or ""
    if host not in LOCAL_HOSTS:
        sys.exit(
            f"Refusing to wipe a database on {host!r}: this script is for local dev only."
        )
    return url


def wipe(conn: psycopg.Connection) -> None:
    # Every other table hangs off teachers or students, so CASCADE reaches all of them.
    # RESTART IDENTITY makes the assignment ids 1, 2, 3 again on every run.
    conn.execute("TRUNCATE teachers, students RESTART IDENTITY CASCADE")


def seed_teacher_and_classes(conn: psycopg.Connection) -> list[int]:
    create_teacher(conn, TEACHER_EMAIL, TEACHER_NAME, TEACHER_PASSWORD)
    teacher = get_teacher_by_email(conn, TEACHER_EMAIL)
    if teacher is None:  # unreachable: created two lines up, in this transaction
        raise RuntimeError("seeded teacher not found")
    python_class = insert_class(conn, teacher.id, CLASS_NAME, CLASS_CODE).id
    nasm_class = insert_class(conn, teacher.id, NASM_CLASS_NAME, NASM_CLASS_CODE).id
    set_class_languages(conn, nasm_class, ["nasm"])
    c_cpp_class = insert_class(conn, teacher.id, C_CPP_CLASS_NAME, C_CPP_CLASS_CODE).id
    set_class_languages(conn, c_cpp_class, ["c", "cpp"])
    flask_class = insert_class(conn, teacher.id, FLASK_CLASS_NAME, FLASK_CLASS_CODE).id
    set_class_languages(conn, flask_class, ["flask"])
    return [python_class, nasm_class, c_cpp_class, flask_class]


def seed_student(conn: psycopg.Connection, class_ids: list[int]) -> None:
    student = NewStudent(
        username=STUDENT_USERNAME,
        name=STUDENT_NAME,
        password_hash=hash_password(STUDENT_PASSWORD),
    )
    insert_students(conn, [student])
    row = get_student_by_username(conn, STUDENT_USERNAME)
    if row is None:  # unreachable: inserted just above, in this transaction
        raise RuntimeError("seeded student not found")
    # Enrolled directly, so the assignments are there at the first login. Joining by
    # code still works from the dashboard and is a no-op for this class.
    for class_id in class_ids:
        enroll_student(conn, row.id, class_id)
    # The demo login should work as printed after every reset, so the forced password
    # change (D46) is switched off for this one invented account.
    conn.execute(
        "UPDATE students SET must_change_password = FALSE WHERE id = %s", (row.id,)
    )


def seed_assignments(conn: psycopg.Connection) -> list[int]:
    settings = load_settings()
    sandbox = settings.sandbox
    ids = []
    for example in ASSIGNMENTS:
        folder = EXAMPLES / example.folder
        # Through the CLI's create_assignment, so the files get the same validation a
        # real teacher's files get.
        record = create_assignment(
            conn,
            example.class_code,
            example.title,
            (folder / "description.md").read_text(encoding="utf-8"),
            (folder / "tests.yaml").read_text(encoding="utf-8"),
            (folder / example.solution).read_text(encoding="utf-8"),
            time_limit_ms=2000,
            memory_limit_mb=settings.languages[example.language].default_memory_limit_mb
            or sandbox.memory_mb,
            reference_language=example.language,
        )
        set_assignment_open(conn, record.id, True, school_today(settings))
        ids.append(record.id)
    return ids


def main() -> None:
    url = database_url()
    # One transaction: if any step fails, the database is left as it was.
    with psycopg.connect(url) as conn:
        wipe(conn)
        class_ids = seed_teacher_and_classes(conn)
        seed_student(conn, class_ids)
        assignment_ids = seed_assignments(conn)

    print("Dev database reset.")
    print(f"  Student login: {STUDENT_USERNAME} / {STUDENT_PASSWORD}")
    print(f"  Teacher login: {TEACHER_EMAIL} / {TEACHER_PASSWORD}")
    print(f"  Class: {CLASS_NAME}, code {CLASS_CODE}")
    print(f"  Class: {NASM_CLASS_NAME}, code {NASM_CLASS_CODE} (NASM only)")
    print(f"  Class: {C_CPP_CLASS_NAME}, code {C_CPP_CLASS_CODE} (C and C++)")
    print(f"  Class: {FLASK_CLASS_NAME}, code {FLASK_CLASS_CODE} (Flask only)")
    for example, assignment_id in zip(ASSIGNMENTS, assignment_ids, strict=True):
        print(
            f"  Assignment {assignment_id}: {example.title} ({example.language}, open)"
        )


if __name__ == "__main__":
    main()
