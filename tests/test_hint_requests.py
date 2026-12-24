"""Hint requests in the database (D47): who may ask, the daily limit, and how hint
threads claim requests."""

from collections.abc import Iterator

import psycopg
import pytest
from db_helpers import insert_assignment, insert_hint, insert_student

from hintrun.db_hints import (
    REQUEST_HINT_QUERY,
    count_hint_requests_today,
    request_hint_for_submission,
    solving_attempt,
)
from hintrun.db_queue import claim_hint_request
from hintrun.hint_choice import (
    HINT_CHOICE_HIDDEN,
    NO_CHOICE,
    HintChoice,
    parse_hint_choice,
)

TZ = "Europe/Belgrade"
LIMIT = 3


def checked_submission(
    conn: psycopg.Connection,
    student_id: int,
    assignment_id: int,
    outcomes: tuple[str, ...] = ("passed", "failed"),
    status: str = "done",
) -> int:
    row = conn.execute(
        """
        INSERT INTO submissions (assignment_id, student_id, code, status, finished_at)
        VALUES (%(a)s, %(s)s, 'print(1)', %(status)s::text,
                CASE WHEN %(status)s::text = 'done' THEN NOW() END)
        RETURNING id
        """,
        {"a": assignment_id, "s": student_id, "status": status},
    ).fetchone()
    assert row is not None
    submission_id = int(row[0])
    for i, outcome in enumerate(outcomes):
        conn.execute(
            "INSERT INTO test_results (submission_id, test_name, outcome, duration_ms) "
            "VALUES (%s, %s, %s, 1)",
            (submission_id, f"case {i}", outcome),
        )
    return submission_id


def ask(conn: psycopg.Connection, student_id: int, submission_id: int) -> str:
    return request_hint_for_submission(conn, student_id, submission_id, LIMIT, TZ)


@pytest.fixture
def student(conn: psycopg.Connection) -> int:
    return insert_student(conn)


@pytest.fixture
def assignment(conn: psycopg.Connection) -> int:
    return insert_assignment(conn)


# --- who may ask ---


def test_a_failing_checked_submission_can_be_asked_about_once(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    submission = checked_submission(conn, student, assignment)

    assert ask(conn, student, submission) == "requested"
    assert ask(conn, student, submission) == "not_allowed"
    assert count_hint_requests_today(conn, student, TZ) == 1


@pytest.mark.parametrize(
    ("outcomes", "status"),
    [
        (("passed", "passed"), "done"),  # FR-13: nothing to hint about
        (("failed",), "queued"),  # not checked yet
    ],
)
def test_nothing_to_ask_about_is_not_allowed(
    conn: psycopg.Connection,
    student: int,
    assignment: int,
    outcomes: tuple[str, ...],
    status: str,
) -> None:
    submission = checked_submission(conn, student, assignment, outcomes, status)

    assert ask(conn, student, submission) == "not_allowed"
    assert count_hint_requests_today(conn, student, TZ) == 0


def test_another_students_submission_is_not_allowed(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    other = insert_student(conn, username="2024-1a-02")
    submission = checked_submission(conn, other, assignment)

    assert ask(conn, student, submission) == "not_allowed"


def test_a_submission_that_already_has_a_hint_is_not_allowed(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # Hints from before D47 were automatic and have no request time.
    submission = checked_submission(conn, student, assignment)
    insert_hint(conn, submission)

    assert ask(conn, student, submission) == "not_allowed"


def test_hints_off_for_the_assignment_refuses_without_counting(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # FR-96: the assignment's setting now, also for an attempt sent while it was on.
    submission = checked_submission(conn, student, assignment)
    conn.execute(
        "UPDATE assignments SET hints_enabled = false WHERE id = %s", (assignment,)
    )

    assert ask(conn, student, submission) == "hints_off"
    assert count_hint_requests_today(conn, student, TZ) == 0
    conn.execute(
        "UPDATE assignments SET hints_enabled = true WHERE id = %s", (assignment,)
    )
    assert ask(conn, student, submission) == "requested"


def test_the_write_itself_refuses_when_hints_are_off(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # A teacher's flip committed between the check and the write is still seen.
    submission = checked_submission(conn, student, assignment)
    conn.execute(
        "UPDATE assignments SET hints_enabled = false WHERE id = %s", (assignment,)
    )

    row = conn.execute(
        REQUEST_HINT_QUERY,
        {
            "submission_id": submission,
            "student_id": student,
            "hint_test": None,
            "hint_hidden": False,
            "hidden_marker": HINT_CHOICE_HIDDEN,
        },
    ).fetchone()

    assert row is None


def test_a_solved_assignment_with_hints_off_is_refused_as_solved(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # The results page shows "already solved" first, so the log says the same.
    checked_submission(conn, student, assignment, ("passed",))
    later = checked_submission(conn, student, assignment)
    conn.execute(
        "UPDATE assignments SET hints_enabled = false WHERE id = %s", (assignment,)
    )

    assert ask(conn, student, later) == "already_solved"


def test_a_second_ask_after_hints_off_is_refused_as_already_asked(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # The page shows the stored request (pending or unavailable) before "hints off",
    # so the log names the same reason.
    submission = checked_submission(conn, student, assignment)
    assert ask(conn, student, submission) == "requested"
    conn.execute(
        "UPDATE assignments SET hints_enabled = false WHERE id = %s", (assignment,)
    )

    assert ask(conn, student, submission) == "not_allowed"


# --- the daily limit ---


def test_the_limit_refuses_the_next_request_of_the_day(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    for _ in range(LIMIT):
        assert ask(conn, student, checked_submission(conn, student, assignment)) == (
            "requested"
        )
    last = checked_submission(conn, student, assignment)

    assert ask(conn, student, last) == "daily_limit"
    assert count_hint_requests_today(conn, student, TZ) == LIMIT


def test_requests_before_the_schools_midnight_do_not_count(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    yesterday = checked_submission(conn, student, assignment)
    # One minute before midnight today, Belgrade time, whatever the server's zone.
    conn.execute(
        """
        UPDATE submissions
        SET hint_requested_at =
            date_trunc('day', NOW() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s
            - interval '1 minute'
        WHERE id = %(id)s
        """,
        {"tz": TZ, "id": yesterday},
    )

    assert count_hint_requests_today(conn, student, TZ) == 0


def test_the_limit_is_per_student(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    for _ in range(LIMIT):
        ask(conn, student, checked_submission(conn, student, assignment))
    other = insert_student(conn, username="2024-1a-02")

    assert ask(conn, other, checked_submission(conn, other, assignment)) == "requested"


# --- two requests at once ---


@pytest.fixture
def committed(db_url: str) -> Iterator[tuple[psycopg.Connection, int, int]]:
    """Committed rows, so a second connection can see them. Cleaned up afterwards."""
    conn = psycopg.connect(db_url)
    try:
        student = insert_student(conn)
        assignment = insert_assignment(conn)
        conn.commit()
        yield conn, student, assignment
    finally:
        conn.rollback()
        conn.execute("TRUNCATE teachers, students CASCADE")
        conn.commit()
        conn.close()


def test_a_second_request_by_the_same_student_waits_for_the_first(
    db_url: str, committed: tuple[psycopg.Connection, int, int]
) -> None:
    # Without the row lock, two requests at 19 of 20 could both pass. The second one
    # must wait until the first commits, and then count it.
    conn, student, assignment = committed
    first, second = (
        checked_submission(conn, student, assignment),
        checked_submission(conn, student, assignment),
    )
    conn.commit()

    assert ask(conn, student, first) == "requested"  # not committed: holds the lock
    with psycopg.connect(db_url) as other:
        other.execute("SET lock_timeout = '200ms'")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            ask(other, student, second)


# --- claiming (hint threads) ---


def test_claim_takes_the_oldest_request_with_its_results_in_case_order(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    older = checked_submission(conn, student, assignment, ("passed", "failed", "error"))
    newer = checked_submission(conn, student, assignment)
    ask(conn, student, older)
    ask(conn, student, newer)
    conn.execute(
        "UPDATE submissions SET hint_requested_at = NOW() - interval '5 seconds' "
        "WHERE id = %s",
        (older,),
    )

    claimed = claim_hint_request(conn, lease_s=60, window_s=60)

    assert claimed is not None and claimed.submission_id == older
    assert [r.name for r in claimed.judge_results] == ["case 0", "case 1", "case 2"]
    assert [r.outcome for r in claimed.judge_results] == ["passed", "failed", "error"]


def test_a_claimed_request_is_not_claimed_again_while_its_lease_lives(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    ask(conn, student, checked_submission(conn, student, assignment))

    assert claim_hint_request(conn, lease_s=60, window_s=60) is not None
    assert claim_hint_request(conn, lease_s=60, window_s=60) is None


def test_an_expired_lease_is_claimed_again(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    submission = checked_submission(conn, student, assignment)
    ask(conn, student, submission)
    claim_hint_request(conn, lease_s=60, window_s=60)
    conn.execute(
        "UPDATE submissions SET hint_locked_until = NOW() - interval '1 second' "
        "WHERE id = %s",
        (submission,),
    )

    claimed = claim_hint_request(conn, lease_s=60, window_s=60)

    assert claimed is not None and claimed.submission_id == submission


def test_answered_and_abandoned_requests_are_not_claimed(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    answered = checked_submission(conn, student, assignment)
    ask(conn, student, answered)
    insert_hint(conn, answered)
    abandoned = checked_submission(conn, student, assignment)
    ask(conn, student, abandoned)
    # Asked longer ago than the page waits: nobody is looking for the answer.
    conn.execute(
        "UPDATE submissions SET hint_requested_at = NOW() - interval '2 minutes' "
        "WHERE id = %s",
        (abandoned,),
    )

    assert claim_hint_request(conn, lease_s=60, window_s=60) is None


def test_a_submission_nobody_asked_about_is_not_claimed(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    checked_submission(conn, student, assignment)

    assert claim_hint_request(conn, lease_s=60, window_s=60) is None


# --- no hint once solved (FR-37) ---


def test_an_earlier_solve_blocks_a_later_failing_attempt(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    checked_submission(conn, student, assignment)  # attempt 1, failing
    checked_submission(conn, student, assignment, ("passed", "passed"))  # attempt 2
    later = checked_submission(conn, student, assignment)  # attempt 3, failing

    assert solving_attempt(conn, student, later) == 2
    assert ask(conn, student, later) == "already_solved"
    assert count_hint_requests_today(conn, student, TZ) == 0


def test_a_failing_attempt_before_the_solve_cannot_ask_any_more(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # No farming: after the solve, old failing attempts that never asked stay without.
    before = checked_submission(conn, student, assignment)
    checked_submission(conn, student, assignment, ("passed",))

    assert solving_attempt(conn, student, before) == 2
    assert ask(conn, student, before) == "already_solved"


def test_a_single_failed_case_means_not_solved(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    checked_submission(conn, student, assignment, ("passed", "failed"))
    later = checked_submission(conn, student, assignment)

    assert solving_attempt(conn, student, later) is None


def test_correct_output_over_the_memory_limit_is_not_a_solve(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # FR-43: right logic, too much memory. The student may still ask how to use less.
    over = checked_submission(conn, student, assignment, ("passed", "correct_mle"))
    later = checked_submission(conn, student, assignment)

    assert solving_attempt(conn, student, later) is None
    assert ask(conn, student, over) == "requested"
    assert ask(conn, student, later) == "requested"


def test_a_request_is_still_claimed_after_a_correct_mle_attempt(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    asked = checked_submission(conn, student, assignment)
    assert ask(conn, student, asked) == "requested"
    checked_submission(conn, student, assignment, ("passed", "correct_mle"))

    claimed = claim_hint_request(conn, lease_s=60, window_s=60)

    assert claimed is not None
    assert claimed.submission_id == asked


def test_a_claim_carries_the_measured_peak_and_the_limit_the_run_used(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # FR-44: the prompt compares the peak with the limit this run was judged by.
    asked = checked_submission(conn, student, assignment, ("correct_mle",))
    conn.execute(
        "UPDATE test_results SET peak_memory_kb = 40000 WHERE submission_id = %s",
        (asked,),
    )
    conn.execute(
        "UPDATE submissions SET memory_limit_mb = 16, time_limit_ms = 300 WHERE id = %s",
        (asked,),
    )
    assert ask(conn, student, asked) == "requested"

    claimed = claim_hint_request(conn, lease_s=60, window_s=60)

    assert claimed is not None
    assert claimed.memory_limit_mb == 16
    assert claimed.time_limit_ms == 300
    assert [r.peak_memory_kb for r in claimed.judge_results] == [40000]


def test_an_unfinished_or_empty_attempt_is_not_a_solve(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    checked_submission(conn, student, assignment, ("passed",), status="queued")
    checked_submission(conn, student, assignment, (), status="done")
    later = checked_submission(conn, student, assignment)

    assert solving_attempt(conn, student, later) is None


def test_another_students_solve_does_not_block(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    other = insert_student(conn, username="2024-1a-02")
    checked_submission(conn, other, assignment, ("passed",))
    mine = checked_submission(conn, student, assignment)

    assert ask(conn, student, mine) == "requested"


def test_a_solve_in_a_different_assignment_does_not_block(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    row = conn.execute(
        "INSERT INTO assignments (class_id, title, description, test_file, "
        "time_limit_ms, memory_limit_mb, open) "
        "SELECT class_id, 'Other', 'Other', 'cases: []', 1000, 128, false "
        "FROM assignments WHERE id = %s RETURNING id",
        (assignment,),
    ).fetchone()
    assert row is not None
    other_assignment = int(row[0])
    checked_submission(conn, student, other_assignment, ("passed",))
    mine = checked_submission(conn, student, assignment)

    assert ask(conn, student, mine) == "requested"


def test_a_request_waiting_when_the_solve_finishes_is_never_claimed(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    asked = checked_submission(conn, student, assignment)
    assert ask(conn, student, asked) == "requested"
    # The solving attempt finishes after the request was recorded.
    checked_submission(conn, student, assignment, ("passed", "passed"))

    assert claim_hint_request(conn, lease_s=60, window_s=60) is None


def test_another_students_solve_does_not_stop_a_claim(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    asked = checked_submission(conn, student, assignment)
    assert ask(conn, student, asked) == "requested"
    other = insert_student(conn, username="2425-3a-99")
    checked_submission(conn, other, assignment, ("passed", "passed"))

    claimed = claim_hint_request(conn, lease_s=60, window_s=60)
    assert claimed is not None and claimed.submission_id == asked


# --- the test the student chose (FR-87) ---

HIDDEN = HintChoice(hidden=True)


def add_result(
    conn: psycopg.Connection,
    submission_id: int,
    name: str,
    outcome: str,
    hidden: bool = False,
) -> None:
    conn.execute(
        "INSERT INTO test_results (submission_id, test_name, outcome, duration_ms, "
        "hidden) VALUES (%s, %s, %s, 1, %s)",
        (submission_id, name, outcome, hidden),
    )


def with_choice(
    conn: psycopg.Connection, student_id: int, submission_id: int, choice: HintChoice
) -> str:
    return request_hint_for_submission(
        conn, student_id, submission_id, LIMIT, TZ, choice
    )


def stored_choice(
    conn: psycopg.Connection, submission_id: int
) -> tuple[bool, str | None, bool]:
    row = conn.execute(
        "SELECT hint_requested_at IS NOT NULL, hint_test, hint_hidden "
        "FROM submissions WHERE id = %s",
        (submission_id,),
    ).fetchone()
    assert row is not None
    return bool(row[0]), row[1], bool(row[2])


def mixed_submission(conn: psycopg.Connection, student: int, assignment: int) -> int:
    """Visible "case 0" passed and "case 1" failed; hidden "skriveni a" failed and
    "skriveni b" passed."""
    submission = checked_submission(conn, student, assignment)
    add_result(conn, submission, "skriveni a", "failed", hidden=True)
    add_result(conn, submission, "skriveni b", "passed", hidden=True)
    return submission


@pytest.mark.parametrize(
    ("choice", "stored"),
    [
        (NO_CHOICE, (True, None, False)),
        (HintChoice(test="case 1"), (True, "case 1", False)),
        (HIDDEN, (True, None, True)),
    ],
)
def test_a_valid_choice_is_written_with_the_request(
    conn: psycopg.Connection,
    student: int,
    assignment: int,
    choice: HintChoice,
    stored: tuple[bool, str | None, bool],
) -> None:
    submission = mixed_submission(conn, student, assignment)

    assert with_choice(conn, student, submission, choice) == "requested"
    assert stored_choice(conn, submission) == stored
    assert count_hint_requests_today(conn, student, TZ) == 1


def test_a_correct_output_over_the_memory_limit_can_be_chosen(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # FR-43: correct_mle is not passed, so it is a failing test to ask about.
    submission = checked_submission(conn, student, assignment, ("correct_mle",))

    assert with_choice(conn, student, submission, HintChoice(test="case 0")) == (
        "requested"
    )


@pytest.mark.parametrize(
    "choice",
    [
        HintChoice(test="no such test"),
        HintChoice(test="case 0"),  # a visible test that passed
        HintChoice(test="skriveni a"),  # a hidden test named directly (D39)
        HintChoice(test="Case 1"),  # names are compared exactly
        HintChoice(test="case 1 "),
    ],
)
def test_a_name_that_is_not_a_failing_visible_test_is_refused(
    conn: psycopg.Connection, student: int, assignment: int, choice: HintChoice
) -> None:
    submission = mixed_submission(conn, student, assignment)

    assert with_choice(conn, student, submission, choice) == "not_allowed"
    assert stored_choice(conn, submission) == (False, None, False)
    assert count_hint_requests_today(conn, student, TZ) == 0
    # Nothing was used up: the same submission can still be asked about.
    assert with_choice(conn, student, submission, HintChoice(test="case 1")) == (
        "requested"
    )


@pytest.mark.parametrize(
    "hidden_outcomes",
    [
        (),  # no hidden test at all
        ("passed", "passed"),  # every hidden test passed
    ],
)
def test_hidden_tests_are_refused_when_no_hidden_test_failed(
    conn: psycopg.Connection,
    student: int,
    assignment: int,
    hidden_outcomes: tuple[str, ...],
) -> None:
    submission = checked_submission(conn, student, assignment)
    for i, outcome in enumerate(hidden_outcomes):
        add_result(conn, submission, f"skriveni {i}", outcome, hidden=True)

    assert with_choice(conn, student, submission, HIDDEN) == "not_allowed"
    assert stored_choice(conn, submission) == (False, None, False)
    assert count_hint_requests_today(conn, student, TZ) == 0


def test_hidden_tests_are_refused_when_a_visible_test_has_the_markers_name(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    # The form cannot tell this visible test from "hidden tests", so neither reading
    # of the posted value is recorded.
    submission = mixed_submission(conn, student, assignment)
    add_result(conn, submission, HINT_CHOICE_HIDDEN, "failed")

    assert with_choice(conn, student, submission, HIDDEN) == "not_allowed"
    assert stored_choice(conn, submission) == (False, None, False)


def test_a_failing_test_of_another_submission_is_refused(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    submission = checked_submission(conn, student, assignment, ("passed",))
    add_result(conn, submission, "only here", "error")
    other = checked_submission(conn, student, assignment)
    add_result(conn, other, "elsewhere", "failed")

    assert with_choice(conn, student, submission, HintChoice(test="elsewhere")) == (
        "not_allowed"
    )


def test_a_choice_does_not_get_past_the_solve_or_the_daily_limit(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    for _ in range(LIMIT):
        assert ask(conn, student, checked_submission(conn, student, assignment)) == (
            "requested"
        )
    at_limit = checked_submission(conn, student, assignment)
    assert with_choice(conn, student, at_limit, HintChoice(test="case 1")) == (
        "daily_limit"
    )

    checked_submission(conn, student, assignment, ("passed", "passed"))
    assert with_choice(conn, student, at_limit, HintChoice(test="case 1")) == (
        "already_solved"
    )
    assert stored_choice(conn, at_limit) == (False, None, False)


def test_the_database_refuses_both_choices_at_once(
    conn: psycopg.Connection, student: int, assignment: int
) -> None:
    submission = checked_submission(conn, student, assignment)

    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "UPDATE submissions SET hint_test = 'case 1', hint_hidden = TRUE "
            "WHERE id = %s",
            (submission,),
        )


@pytest.mark.parametrize(
    ("raw", "parsed"),
    [
        ("", NO_CHOICE),
        (HINT_CHOICE_HIDDEN, HIDDEN),
        ("case 1", HintChoice(test="case 1")),
        (" case 1", HintChoice(test=" case 1")),  # exact: nothing is stripped
        ("bad\x00name", None),  # PostgreSQL text cannot hold NUL: no test has it
    ],
)
def test_the_posted_value_becomes_a_choice(raw: str, parsed: HintChoice | None) -> None:
    assert parse_hint_choice(raw) == parsed


def test_the_logged_kind_never_carries_the_name() -> None:
    assert NO_CHOICE.kind == "none"
    assert HintChoice(test="negativni brojevi").kind == "visible"
    assert HIDDEN.kind == "hidden"
