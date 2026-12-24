"""The teacher's list of all submissions of one assignment (FR-45)."""

import re
from typing import Any

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    enroll,
    make_admin,
    seed_assignment,
    seed_class_with_student,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, seed_student

from hintrun.list_params import read_list_params
from hintrun.teacher_db import (
    SUBMISSION_LIST_SPEC,
    list_submissions,
    list_submitters,
)

ALL_PASSED = {"visible one": "passed", "SECRET_HIDDEN_CASE": "passed"}
ONE_FAILED = {"visible one": "passed", "SECRET_HIDDEN_CASE": "failed"}
NONE_PASSED = {"visible one": "failed", "SECRET_HIDDEN_CASE": "failed"}
MAX_PER_PAGE = 50


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def set_time(db: psycopg.Connection, submission_id: int, moment: str) -> None:
    db.execute(
        "UPDATE submissions SET created_at = %s::timestamptz WHERE id = %s",
        (moment, submission_id),
    )
    db.commit()


def add_hint(db: psycopg.Connection, submission_id: int, state: str) -> None:
    if state == "failed":
        db.execute(
            "INSERT INTO hints (submission_id, error_reason, prompt_version, model, "
            "leak_check_passed, attempts) VALUES (%s, 'timeout', 'v2', 'm', FALSE, 1)",
            (submission_id,),
        )
    else:
        db.execute(
            "INSERT INTO hints (submission_id, text, target_test, prompt_version, "
            "model, leak_check_passed, leak_check_reason, attempts) "
            "VALUES (%s, 'x', 'visible one', 'v2', 'm', %s, %s, 1)",
            (
                submission_id,
                state == "shown",
                None if state == "shown" else "code_block",
            ),
        )
    db.commit()


def request_hint_without_row(db: psycopg.Connection, submission_id: int) -> None:
    db.execute(
        "UPDATE submissions SET finished_at = NOW(), hint_requested_at = NOW() "
        "WHERE id = %s",
        (submission_id,),
    )
    db.commit()


def mark_failed(db: psycopg.Connection, submission_id: int) -> None:
    db.execute(
        "UPDATE submissions SET status = 'failed', error_reason = 'sandbox' "
        "WHERE id = %s",
        (submission_id,),
    )
    db.commit()


def rows_of(body: str) -> list[int]:
    """Submission ids in the table, in page order."""
    table = body[body.index("<tbody>") :] if "<tbody>" in body else ""
    return [int(i) for i in re.findall(r"/teacher/submission/(\d+)", table)]


def list_url(assignment_id: int, query: str = "") -> str:
    return f"/teacher/assignment/{assignment_id}/submissions{query}"


def get_ids(client: FlaskClient, assignment_id: int, query: str = "") -> list[int]:
    response = client.get(list_url(assignment_id, query))
    assert response.status_code == 200
    return rows_of(response.data.decode())


@pytest.fixture
def setup(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> tuple[int, int, int]:
    """(class_id, assignment_id, first student). A second class student is made by
    the tests that need one."""
    class_id, student = seed_class_with_student(db, me, "MINE000001", "alma-01")
    return class_id, seed_assignment(db, class_id), student


# --- the page ---


def test_default_order_is_newest_first_and_rows_open_the_submission(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    old = seed_submission(db, assignment_id, student, NONE_PASSED)
    new = seed_submission(db, assignment_id, student, ALL_PASSED)
    set_time(db, old, "2026-11-01 10:00+01")
    set_time(db, new, "2026-11-02 10:00+01")

    body = logged_in_teacher.get(list_url(assignment_id)).data.decode()

    assert rows_of(body) == [new, old]
    assert "alma-01" in body and "Student One" in body
    assert "2 od 2" in body and "0 od 2" in body
    # The per-student attempt number is the same as on the other pages.
    assert re.search(r'data-label="Pokušaj" class="hr-num">2<', body)


def test_empty_assignment_says_so(
    logged_in_teacher: FlaskClient, setup: tuple[int, int, int]
) -> None:
    _, assignment_id, _ = setup

    body = logged_in_teacher.get(list_url(assignment_id)).data.decode()

    assert "Još nema predaja." in body
    assert rows_of(body) == []


def test_filter_with_no_match_says_so(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    seed_submission(db, assignment_id, student, NONE_PASSED)

    body = logged_in_teacher.get(
        list_url(assignment_id, "?result=all_passed")
    ).data.decode()

    assert "Nijedna predaja ne odgovara filterima." in body


def test_assignment_page_links_to_the_list(
    logged_in_teacher: FlaskClient, setup: tuple[int, int, int]
) -> None:
    _, assignment_id, _ = setup

    body = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}").data.decode()

    assert list_url(assignment_id) in body


def test_list_shows_only_this_assignments_submissions(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    class_id, assignment_id, student = setup
    other_assignment = seed_assignment(db, class_id)
    mine = seed_submission(db, assignment_id, student, ALL_PASSED)
    seed_submission(db, other_assignment, student, ALL_PASSED)

    assert get_ids(logged_in_teacher, assignment_id) == [mine]


# --- filters ---


def test_filter_by_student(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    class_id, assignment_id, alma = setup
    boris = seed_student(db, username="boris-02")
    enroll(db, boris, class_id)
    alma_sub = seed_submission(db, assignment_id, alma, ALL_PASSED)
    boris_sub = seed_submission(db, assignment_id, boris, ALL_PASSED)

    assert get_ids(logged_in_teacher, assignment_id, f"?student={boris}") == [boris_sub]
    assert get_ids(logged_in_teacher, assignment_id, f"?student={alma}") == [alma_sub]
    # The select offers only students who submitted.
    nobody = seed_student(db, username="clan-03")
    enroll(db, nobody, class_id)
    body = logged_in_teacher.get(list_url(assignment_id)).data.decode()
    assert "clan-03" not in body and "boris-02" in body


def test_filter_by_result(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    solved = seed_submission(db, assignment_id, student, ALL_PASSED)
    partial = seed_submission(db, assignment_id, student, ONE_FAILED)
    # Correct output but over the memory limit is not "passed".
    memory = seed_submission(
        db, assignment_id, student, {**ALL_PASSED, "visible one": "correct_mle"}
    )
    broken = seed_submission(db, assignment_id, student, ALL_PASSED)
    mark_failed(db, broken)

    def ids(result: str) -> set[int]:
        return set(get_ids(logged_in_teacher, assignment_id, f"?result={result}"))

    assert ids("all_passed") == {solved}
    assert ids("not_all_passed") == {partial, memory}
    assert ids("check_failed") == {broken}


def test_filter_by_date_range_is_inclusive_in_the_school_timezone(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    before = seed_submission(db, assignment_id, student, ALL_PASSED)
    first_day = seed_submission(db, assignment_id, student, ALL_PASSED)
    last_day = seed_submission(db, assignment_id, student, ALL_PASSED)
    after = seed_submission(db, assignment_id, student, ALL_PASSED)
    set_time(db, before, "2026-11-01 12:00+01")
    # 00:30 in Belgrade on the 2nd is still the 1st in UTC: the school's day counts.
    set_time(db, first_day, "2026-11-02 00:30+01")
    set_time(db, last_day, "2026-11-03 23:30+01")
    set_time(db, after, "2026-11-04 12:00+01")

    def ids(query: str) -> set[int]:
        return set(get_ids(logged_in_teacher, assignment_id, query))

    assert ids("?from=2026-11-02&to=2026-11-03") == {first_day, last_day}
    assert ids("?from=2026-11-03") == {last_day, after}
    assert ids("?to=2026-11-01") == {before}


def test_filter_by_hint_state(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    by_state = {}
    for state in ("shown", "rejected", "failed", "requested", "none"):
        by_state[state] = seed_submission(db, assignment_id, student, ONE_FAILED)
        if state == "requested":
            # Asked, but no hints row: skipped at the cost cap, expired or waiting.
            request_hint_without_row(db, by_state[state])
        elif state != "none":
            add_hint(db, by_state[state], state)

    for state, submission_id in by_state.items():
        assert get_ids(logged_in_teacher, assignment_id, f"?hint={state}") == [
            submission_id
        ]


def test_filters_combine(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    seed_submission(db, assignment_id, student, ALL_PASSED)
    wanted = seed_submission(db, assignment_id, student, ONE_FAILED)
    add_hint(db, wanted, "shown")

    ids = get_ids(logged_in_teacher, assignment_id, "?result=not_all_passed&hint=shown")

    assert ids == [wanted]


def test_malformed_filters_are_ignored_not_errors(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    sub = seed_submission(db, assignment_id, student, ALL_PASSED)

    query = "?student=1%20OR%201=1&result=x&from=nope&to=2026-13-45&hint=%27--&page=abc"

    assert get_ids(logged_in_teacher, assignment_id, query) == [sub]


# --- sorts ---


def test_sort_by_time_in_both_directions(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    a = seed_submission(db, assignment_id, student, ALL_PASSED)
    b = seed_submission(db, assignment_id, student, ALL_PASSED)
    set_time(db, a, "2026-11-01 10:00+01")
    set_time(db, b, "2026-11-02 10:00+01")

    assert get_ids(logged_in_teacher, assignment_id, "?sort=time&dir=asc") == [a, b]
    assert get_ids(logged_in_teacher, assignment_id, "?sort=time&dir=desc") == [b, a]


def test_sort_by_student(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    class_id, assignment_id, alma = setup
    boris = seed_student(db, username="Boris-02")
    enroll(db, boris, class_id)
    boris_sub = seed_submission(db, assignment_id, boris, ALL_PASSED)
    alma_sub = seed_submission(db, assignment_id, alma, ALL_PASSED)

    # Case-insensitive, like the roster order.
    assert get_ids(logged_in_teacher, assignment_id, "?sort=student&dir=asc") == [
        alma_sub,
        boris_sub,
    ]
    assert get_ids(logged_in_teacher, assignment_id, "?sort=student&dir=desc") == [
        boris_sub,
        alma_sub,
    ]


def test_sort_by_tests_passed(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    none = seed_submission(db, assignment_id, student, NONE_PASSED)
    one = seed_submission(db, assignment_id, student, ONE_FAILED)
    both = seed_submission(db, assignment_id, student, ALL_PASSED)
    unchecked = seed_submission(db, assignment_id, student)  # still queued

    # An unchecked attempt has no score: last in both directions, never ranked as 0.
    assert get_ids(logged_in_teacher, assignment_id, "?sort=passed&dir=desc") == [
        both,
        one,
        none,
        unchecked,
    ]
    assert get_ids(logged_in_teacher, assignment_id, "?sort=passed&dir=asc") == [
        none,
        one,
        both,
        unchecked,
    ]


def test_sort_injection_in_the_url_gives_the_default_order(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    old = seed_submission(db, assignment_id, student, ALL_PASSED)
    new = seed_submission(db, assignment_id, student, ALL_PASSED)
    set_time(db, old, "2026-11-01 10:00+01")
    set_time(db, new, "2026-11-02 10:00+01")

    for query in (
        "?sort=created_at;DROP%20TABLE%20submissions;--",
        "?sort=time&dir=asc;DROP%20TABLE%20submissions",
        "?sort=(SELECT%20pg_sleep(5))",
    ):
        assert get_ids(logged_in_teacher, assignment_id, query) in (
            [new, old],
            [old, new],
        )

    assert get_ids(logged_in_teacher, assignment_id, "?sort=a.created_at") == [new, old]
    assert get_ids(logged_in_teacher, assignment_id, "?sort=time&dir=sideways") == [
        new,
        old,
    ]
    count = db.execute("SELECT COUNT(*) FROM submissions").fetchone()
    assert count is not None and count[0] == 2


def test_rows_with_equal_sort_values_keep_a_stable_order(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    ids = [seed_submission(db, assignment_id, student, ALL_PASSED) for _ in range(4)]

    # Same score everywhere: the id tiebreak decides, in the sort's direction.
    assert get_ids(logged_in_teacher, assignment_id, "?sort=passed&dir=asc") == ids
    assert (
        get_ids(logged_in_teacher, assignment_id, "?sort=passed&dir=desc") == ids[::-1]
    )


# --- paging ---


def seed_many(db: psycopg.Connection, assignment_id: int, student: int, n: int) -> None:
    db.execute(
        "INSERT INTO submissions (assignment_id, student_id, code, status) "
        "SELECT %s, %s, 'x', 'queued' FROM generate_series(1, %s)",
        (assignment_id, student, n),
    )
    db.commit()


def test_fifty_per_page_and_the_pages_do_not_overlap(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    seed_many(db, assignment_id, student, MAX_PER_PAGE + 5)

    first = get_ids(logged_in_teacher, assignment_id)
    second = get_ids(logged_in_teacher, assignment_id, "?page=2")

    assert len(first) == MAX_PER_PAGE and len(second) == 5
    assert not set(first) & set(second)
    assert first == sorted(first, reverse=True)


def test_paging_links_keep_filters_and_sort(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    seed_many(db, assignment_id, student, MAX_PER_PAGE + 5)

    body = logged_in_teacher.get(
        list_url(assignment_id, "?result=not_all_passed&sort=student&dir=desc")
    ).data.decode()
    assert "Nijedna predaja" in body  # queued rows are not "checked": filtered out

    body = logged_in_teacher.get(
        list_url(assignment_id, f"?student={student}&sort=passed&dir=asc")
    ).data.decode()
    link = re.search(r'rel="next" href="([^"]+)"', body)
    assert link is not None
    href = link.group(1).replace("&amp;", "&")
    assert "page=2" in href
    assert f"student={student}" in href
    assert "sort=passed" in href and "dir=asc" in href


def test_page_past_the_end_shows_the_last_page(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    seed_many(db, assignment_id, student, MAX_PER_PAGE + 5)

    assert len(get_ids(logged_in_teacher, assignment_id, "?page=99")) == 5
    assert len(get_ids(logged_in_teacher, assignment_id, "?page=0")) == MAX_PER_PAGE
    assert len(get_ids(logged_in_teacher, assignment_id, "?page=-3")) == MAX_PER_PAGE


def test_header_links_keep_filters(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    seed_submission(db, assignment_id, student, ALL_PASSED)

    body = logged_in_teacher.get(
        list_url(assignment_id, "?hint=none&page=1")
    ).data.decode()

    headers = re.findall(r'<th scope="col"[^>]*>\s*<a href="([^"]+)"', body)
    assert len(headers) == 3
    assert all("hint=none" in h for h in headers)


# --- queries per page ---


def test_no_per_row_queries(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, assignment_id, student = setup
    seed_many(db, assignment_id, student, 20)
    statements: list[str] = []
    original: Any = psycopg.Cursor.execute

    def spy(self: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        statements.append(
            query.as_string(self.connection) if hasattr(query, "as_string") else query
        )
        return original(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", spy)

    assert len(get_ids(logged_in_teacher, assignment_id)) == 20

    page_queries = [s for s in statements if "FROM a" in s or "submissions" in s]
    # The count, the rows and the student select: independent of the row count.
    assert len(page_queries) <= 4


# --- access ---


def test_other_teachers_assignment_is_404(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    other_class, other_student = seed_class_with_student(
        db, seed_other_teacher(db), "THEIRS0001", "s-2"
    )
    assignment_id = seed_assignment(db, other_class)
    seed_submission(db, assignment_id, other_student, ALL_PASSED)

    assert logged_in_teacher.get(list_url(assignment_id)).status_code == 404


def test_admin_can_open_any_assignments_list(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    other_class, other_student = seed_class_with_student(
        db, seed_other_teacher(db), "THEIRS0001", "s-2"
    )
    assignment_id = seed_assignment(db, other_class)
    sub = seed_submission(db, assignment_id, other_student, ALL_PASSED)
    make_admin(db, me)

    assert get_ids(logged_in_teacher, assignment_id) == [sub]


def test_missing_assignment_is_404(logged_in_teacher: FlaskClient) -> None:
    assert logged_in_teacher.get(list_url(999999)).status_code == 404


def test_anonymous_is_sent_to_login(anon_client: FlaskClient) -> None:
    assert anon_client.get(list_url(1)).status_code == 302


def test_student_gets_404(logged_in_student: FlaskClient) -> None:
    assert logged_in_student.get(list_url(1)).status_code == 404


def test_sort_by_student_uses_the_name_first_then_the_username(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    class_id, assignment_id, alma = setup  # named "Student One"
    zed = seed_student(db, username="aaa-00")
    enroll(db, zed, class_id)
    db.execute("UPDATE students SET name = 'Ana Anic' WHERE id = %s", (zed,))
    db.commit()
    alma_sub = seed_submission(db, assignment_id, alma, ALL_PASSED)
    zed_sub = seed_submission(db, assignment_id, zed, ALL_PASSED)

    # "Ana Anic" sorts before "Student One" although its username sorts first anyway;
    # flip it: the username "zzz" must not push Ana after Student.
    db.execute("UPDATE students SET username = 'zzz-99' WHERE id = %s", (zed,))
    db.commit()

    assert get_ids(logged_in_teacher, assignment_id, "?sort=student&dir=asc") == [
        zed_sub,
        alma_sub,
    ]


def test_requested_hint_without_a_row_is_shown_on_the_list_and_the_attempt_table(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    asked = seed_submission(db, assignment_id, student, ONE_FAILED)
    seed_submission(
        db, assignment_id, student, ALL_PASSED
    )  # the table needs 2+ attempts
    request_hint_without_row(db, asked)

    list_body = logged_in_teacher.get(list_url(assignment_id)).data.decode()
    page_body = logged_in_teacher.get(f"/teacher/submission/{asked}").data.decode()

    assert "Tražen, bez saveta" in list_body
    assert "Tražen, bez saveta" in page_body[page_body.index("Svi pokušaji") :]


def test_paging_back_to_page_one_is_the_plain_url(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    setup: tuple[int, int, int],
) -> None:
    _, assignment_id, student = setup
    seed_many(db, assignment_id, student, MAX_PER_PAGE + 5)

    body = logged_in_teacher.get(list_url(assignment_id, "?page=2")).data.decode()

    link = re.search(r'rel="prev" href="([^"]+)"', body)
    assert link is not None and link.group(1) == list_url(assignment_id)


def test_the_queries_apply_the_access_rule_themselves(
    db: psycopg.Connection, setup: tuple[int, int, int]
) -> None:
    _, assignment_id, student = setup
    seed_submission(db, assignment_id, student, ALL_PASSED)
    stranger = seed_other_teacher(db)
    params = read_list_params(SUBMISSION_LIST_SPEC, {})
    owner = teacher_id_of(db, EMAIL)

    def listed(teacher_id: int, is_admin: bool) -> int:
        page = list_submissions(
            db, assignment_id, params, "Europe/Belgrade", teacher_id, is_admin
        )
        return len(page.rows)

    assert listed(owner, False) == 1
    assert listed(stranger, False) == 0
    assert listed(stranger, True) == 1
    assert list_submitters(db, assignment_id, stranger, False) == []
    assert len(list_submitters(db, assignment_id, stranger, True)) == 1
