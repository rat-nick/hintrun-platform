"""Load test for NFR-1 and NFR-3: a whole class submits within the same few seconds.

    make seed                      # demo class, code DEMOKLASA1, assignment 1 open
    uv run python scripts/load_test.py setup     # adds 30 load-test students to it
    # start the app (gunicorn, like production) and the worker, then:
    uv run python scripts/load_test.py run --base-url http://127.0.0.1:8000

`run` logs every student in at once over HTTP (the start of a lesson), then sends the
submissions through the real submit form, CSRF token included: all at the same moment
by default (worse than NFR-3), or evenly over `--spread 60` seconds (NFR-3's "within
the same minute"). Half
the submissions are correct and half are wrong. Nobody asks for a hint: since D47 a
hint is generated only on request, so it is not on the path to the results. Timings come from the database (created_at to
finished_at), not from polling the results page, so the page's refresh interval does
not blur the numbers.

Dev only, like seed_dev.py: `setup` refuses a database that is not on this machine.
The students are invented (load-NN usernames, fake names).
"""

import argparse
import http.cookiejar
import os
import re
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

from hintrun.db_accounts import NewStudent, get_student_by_username, insert_students
from hintrun.db_classes import enroll_student
from hintrun.passwords import hash_password

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}

CLASS_CODE = "DEMOKLASA1"  # from seed_dev.py
USERNAME_PREFIX = "load-"
PASSWORD = "load-test-pass"  # noqa: S105 - a fake dev login shared by the fake students
CORRECT_CODE = (REPO_ROOT / "docs/examples/assignment_sum/solution.py").read_text()
# Runs fine but prints the wrong number, so every case fails and a hint is requested.
WRONG_CODE = "n = int(input())\nprint(n)\n"

# NFR-1: results within 10 s for 95% of submissions.
NFR1_LIMIT_S = 10.0
FINISHED = ("done", "failed")
CSRF_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
SUBMISSION_PATTERN = re.compile(r"/results/(\d+)$")


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL is not set. Load .env first (set -a; . ./.env; set +a).")
    host = conninfo_to_dict(url).get("host") or ""
    if host not in LOCAL_HOSTS:
        sys.exit(f"Refusing to touch a database on {host!r}: this script is dev only.")
    return url


def usernames(count: int) -> list[str]:
    return [f"{USERNAME_PREFIX}{i:02d}" for i in range(1, count + 1)]


# --- setup ---


def delete_load_students(conn: psycopg.Connection) -> None:
    # Written out in full (no string building, ruff S608), in dependency order.
    params = {"prefix": USERNAME_PREFIX + "%"}
    conn.execute(
        """DELETE FROM hint_ratings WHERE student_id IN
           (SELECT id FROM students WHERE username LIKE %(prefix)s)""",
        params,
    )
    # A teacher may have written a better hint (FR-64) on a load-test student's hint.
    conn.execute(
        """DELETE FROM teacher_hints WHERE hint_id IN
           (SELECT h.id FROM hints h JOIN submissions s ON s.id = h.submission_id
            JOIN students st ON st.id = s.student_id
            WHERE st.username LIKE %(prefix)s)""",
        params,
    )
    conn.execute(
        """DELETE FROM hints WHERE submission_id IN
           (SELECT s.id FROM submissions s JOIN students st ON st.id = s.student_id
            WHERE st.username LIKE %(prefix)s)""",
        params,
    )
    conn.execute(
        """DELETE FROM test_results WHERE submission_id IN
           (SELECT s.id FROM submissions s JOIN students st ON st.id = s.student_id
            WHERE st.username LIKE %(prefix)s)""",
        params,
    )
    conn.execute(
        """DELETE FROM submissions WHERE student_id IN
           (SELECT id FROM students WHERE username LIKE %(prefix)s)""",
        params,
    )
    conn.execute(
        """DELETE FROM enrollments WHERE student_id IN
           (SELECT id FROM students WHERE username LIKE %(prefix)s)""",
        params,
    )
    conn.execute("DELETE FROM students WHERE username LIKE %(prefix)s", params)


def setup(count: int) -> None:
    with psycopg.connect(database_url()) as conn:
        row = conn.execute(
            "SELECT id FROM classes WHERE class_code = %s", (CLASS_CODE,)
        ).fetchone()
        if row is None:
            sys.exit(f"Class {CLASS_CODE} not found. Run `make seed` first.")
        class_id: int = row[0]

        # Start clean so every setup gives the same students. The foreign keys have no
        # ON DELETE CASCADE, so the rows that point at a student go first, leaves first.
        delete_load_students(conn)
        # One hash for all: argon2 is slow on purpose, and the students share a password.
        password_hash = hash_password(PASSWORD)
        names = usernames(count)
        insert_students(
            conn,
            [
                NewStudent(
                    username=u, name=f"Load Test {u}", password_hash=password_hash
                )
                for u in names
            ],
        )
        # The test logs in and submits; the forced password change (D46) would send
        # every request to the password page instead.
        conn.execute(
            "UPDATE students SET must_change_password = FALSE WHERE username LIKE %s",
            (USERNAME_PREFIX + "%",),
        )
        for username in names:
            student = get_student_by_username(conn, username)
            if student is None:  # unreachable: inserted just above
                raise RuntimeError("load-test student not found")
            enroll_student(conn, student.id, class_id)
    print(f"Created {count} students {names[0]}..{names[-1]} in class {CLASS_CODE}.")


# --- run ---


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the 303 after submit, so its Location gives the submission id."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


@dataclass
class Student:
    username: str
    code: str
    opener: urllib.request.OpenerDirector = field(init=False)
    login_s: float | None = None
    submit_s: float | None = None
    submission_id: int | None = None
    error: str | None = None
    # Seconds after the common start before this student clicks submit.
    delay_s: float = 0.0

    def __post_init__(self) -> None:
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar), NoRedirect()
        )


def fetch_csrf(student: Student, url: str) -> str:
    with student.opener.open(url, timeout=30) as response:
        html = response.read().decode()
    match = CSRF_PATTERN.search(html)
    if match is None:
        raise RuntimeError(f"no CSRF token on {url}")
    return match.group(1)


def post_form(student: Student, url: str, fields: dict[str, str]) -> tuple[int, str]:
    """POST a form; return the status and the Location header (empty if none)."""
    data = urllib.parse.urlencode(fields).encode()
    try:
        with student.opener.open(url, data=data, timeout=30) as response:
            return response.status, response.headers.get("Location", "")
    except urllib.error.HTTPError as e:  # 3xx lands here because redirects are off
        return e.code, e.headers.get("Location", "")


def log_in(student: Student, base_url: str, start: threading.Barrier) -> None:
    try:
        token = fetch_csrf(student, f"{base_url}/login")
        start.wait()
        began = time.monotonic()
        status, _ = post_form(
            student,
            f"{base_url}/login",
            {"username": student.username, "password": PASSWORD, "csrf_token": token},
        )
        student.login_s = time.monotonic() - began
        if status not in (302, 303):
            student.error = f"login returned {status}"
    except Exception as e:  # noqa: BLE001 - one failed student must not stop the test
        student.error = f"login: {type(e).__name__}: {e}"


def submit(
    student: Student, base_url: str, assignment_id: int, start: threading.Barrier
) -> None:
    try:
        url = f"{base_url}/assignment/{assignment_id}"
        token = fetch_csrf(student, url)
        start.wait()
        time.sleep(student.delay_s)
        began = time.monotonic()
        status, location = post_form(
            student, f"{url}/submit", {"code": student.code, "csrf_token": token}
        )
        student.submit_s = time.monotonic() - began
        match = SUBMISSION_PATTERN.search(location)
        if status != 303 or match is None:
            student.error = f"submit returned {status}"
            return
        student.submission_id = int(match.group(1))
    except Exception as e:  # noqa: BLE001 - one failed student must not stop the test
        student.error = f"submit: {type(e).__name__}: {e}"


def run_all_at_once(students: list[Student], target: object, *args: object) -> None:
    """Start one thread per student; the barrier releases them all at the same moment."""
    # A student whose setup fails before the barrier would leave the others waiting
    # forever, so the barrier has a timeout and is broken on failure.
    start = threading.Barrier(len(students), timeout=60)
    threads = [
        threading.Thread(target=target, args=(s, *args, start))  # type: ignore[arg-type]
        for s in students
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


@dataclass(frozen=True)
class Outcome:
    submission_id: int
    status: str
    result_s: float | None  # created_at to finished_at
    queue_wait_s: float | None  # created_at to started_at
    hint_s: float | None  # finished_at to hint row, None if no hint row


def wait_for_results(
    conn: psycopg.Connection, ids: list[int], timeout_s: float
) -> list[Outcome]:
    deadline = time.monotonic() + timeout_s
    while True:
        rows = conn.execute(
            """
            SELECT s.id, s.status,
                   EXTRACT(EPOCH FROM s.finished_at - s.created_at),
                   EXTRACT(EPOCH FROM s.started_at - s.created_at),
                   EXTRACT(EPOCH FROM h.created_at - s.finished_at)
            FROM submissions s
            LEFT JOIN hints h ON h.submission_id = s.id
            WHERE s.id = ANY(%s)
            """,
            (ids,),
        ).fetchall()
        conn.commit()  # new snapshot on the next round
        unfinished = sum(1 for r in rows if r[1] not in FINISHED)
        if unfinished == 0 or time.monotonic() > deadline:
            if unfinished:
                print(f"Timed out with {unfinished} submissions still unfinished.")
            return [
                Outcome(
                    submission_id=r[0],
                    status=r[1],
                    result_s=float(r[2]) if r[2] is not None else None,
                    queue_wait_s=float(r[3]) if r[3] is not None else None,
                    hint_s=float(r[4]) if r[4] is not None else None,
                )
                for r in rows
            ]
        print(f"  {len(ids) - unfinished}/{len(ids)} finished...", end="\r")
        time.sleep(1)


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile: with 30 values, p95 is the 29th smallest."""
    ordered = sorted(values)
    rank = max(1, round(p / 100 * len(ordered) + 0.5))
    return ordered[min(rank, len(ordered)) - 1]


def describe(label: str, values: list[float]) -> None:
    if not values:
        print(f"  {label}: no data")
        return
    print(
        f"  {label}: n={len(values)}  p50={statistics.median(values):.2f}s  "
        f"p95={percentile(values, 95):.2f}s  max={max(values):.2f}s"
    )


def run(
    base_url: str, assignment_id: int, count: int, timeout_s: float, spread_s: float
) -> int:
    students = [
        Student(username=u, code=CORRECT_CODE if i % 2 == 0 else WRONG_CODE)
        for i, u in enumerate(usernames(count))
    ]

    print(f"Logging in {count} students at once...")
    run_all_at_once(students, log_in, base_url)
    logged_in = [s for s in students if s.error is None]
    describe("login response", [s.login_s for s in logged_in if s.login_s is not None])

    # Evenly spaced over spread_s; 0 means everyone in the same instant.
    for i, s in enumerate(logged_in):
        s.delay_s = i * spread_s / len(logged_in)
    print(f"Submitting {len(logged_in)} solutions over {spread_s:.0f} s...")
    run_all_at_once(logged_in, submit, base_url, assignment_id)
    describe(
        "submit response", [s.submit_s for s in logged_in if s.submit_s is not None]
    )

    for s in students:
        if s.error:
            print(f"  ERROR {s.username}: {s.error}")
    ids = [s.submission_id for s in students if s.submission_id is not None]
    if not ids:
        print("No submission was accepted.")
        return 1

    print("Waiting for the worker...")
    with psycopg.connect(database_url()) as conn:
        outcomes = wait_for_results(conn, ids, timeout_s)

    print("\nResults (from the database)")
    statuses = {
        st: sum(1 for o in outcomes if o.status == st)
        for st in {o.status for o in outcomes}
    }
    print(f"  statuses: {statuses}")
    describe(
        "queue wait", [o.queue_wait_s for o in outcomes if o.queue_wait_s is not None]
    )
    result_times = [o.result_s for o in outcomes if o.result_s is not None]
    describe("submit to result", result_times)
    describe("result to hint", [o.hint_s for o in outcomes if o.hint_s is not None])

    accepted_all = len(ids) == count and all(o.status == "done" for o in outcomes)
    # Unfinished submissions count as over the limit, not as missing.
    within = sum(1 for t in result_times if t <= NFR1_LIMIT_S)
    nfr1 = within / count >= 0.95
    print("\nVerdict")
    print(
        f"  NFR-3 all {count} accepted and done: {'PASS' if accepted_all else 'FAIL'}"
    )
    print(
        f"  NFR-1 results within {NFR1_LIMIT_S:.0f}s for 95%: "
        f"{'PASS' if nfr1 else 'FAIL'} ({within}/{count})"
    )
    return 0 if accepted_all and nfr1 else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    setup_parser = sub.add_parser("setup", help="create the load-test students")
    setup_parser.add_argument("--students", type=int, default=30)
    run_parser = sub.add_parser("run", help="log in and submit all at once")
    run_parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    run_parser.add_argument("--assignment", type=int, default=1)
    run_parser.add_argument("--students", type=int, default=30)
    run_parser.add_argument("--timeout", type=float, default=300)
    run_parser.add_argument(
        "--spread",
        type=float,
        default=0,
        help="seconds over which the submissions are spread (NFR-3 says 60)",
    )
    args = parser.parse_args()

    if args.command == "setup":
        setup(args.students)
    else:
        sys.exit(
            run(
                args.base_url.rstrip("/"),
                args.assignment,
                args.students,
                args.timeout,
                args.spread,
            )
        )


if __name__ == "__main__":
    main()
