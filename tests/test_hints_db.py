import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg
from db_helpers import insert_submission

from hintrun.db_hints import get_current_monthly_spending, insert_hint
from hintrun.hint_pipeline import HintErrorReason, HintFailure, HintSuccess
from hintrun.leak_check import LeakReason

TZ_NAME = "Europe/Belgrade"
TZ = ZoneInfo(TZ_NAME)


def make_success(
    *, passed: bool = True, reason: LeakReason | None = None, cost: str = "0.0012000"
) -> HintSuccess:
    return HintSuccess(
        attempts=1,
        latency_ms=120,
        input_tokens=100,
        output_tokens=20,
        cost=Decimal(cost),
        currency="USD",
        model="test-model",
        prompt_version="v1",
        used_reference_solution=True,
        text="Check your loop condition.",
        target_test="case_1",
        leak_check_passed=passed,
        leak_check_reason=reason,
    )


def make_failure(cost: str = "0.0005000") -> HintFailure:
    return HintFailure(
        attempts=2,
        latency_ms=300,
        input_tokens=200,
        output_tokens=0,
        cost=Decimal(cost),
        currency="USD",
        model="test-model",
        prompt_version="v1",
        used_reference_solution=False,
        error_reason=HintErrorReason.TIMEOUT,
    )


def fetch_hint(conn: psycopg.Connection, submission_id: int) -> tuple[object, ...]:
    row = conn.execute(
        """
        SELECT text, target_test, leak_check_passed, leak_check_reason, error_reason,
               used_reference_solution, cost, currency, attempts
        FROM hints WHERE submission_id = %s
        """,
        (submission_id,),
    ).fetchone()
    assert row is not None
    return row


def assignment_of(conn: psycopg.Connection, submission_id: int) -> int:
    row = conn.execute(
        "SELECT assignment_id FROM submissions WHERE id = %s", (submission_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def add_submission(
    conn: psycopg.Connection, student_id: int, assignment_id: int
) -> int:
    """A further submission by the same student; insert_submission makes a new student."""
    row = conn.execute(
        "INSERT INTO submissions (assignment_id, student_id, code) VALUES (%s, %s, 'x') RETURNING id",
        (assignment_id, student_id),
    ).fetchone()
    assert row is not None
    return int(row[0])


def hint_created_at(
    conn: psycopg.Connection,
    submission_id: int,
    when: datetime.datetime,
    outcome: HintSuccess | HintFailure,
) -> None:
    insert_hint(conn, submission_id, outcome)
    conn.execute(
        "UPDATE hints SET created_at = %s WHERE submission_id = %s",
        (when, submission_id),
    )


# --- insert_hint ---


def test_insert_accepted_hint(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)

    assert insert_hint(conn, submission_id, make_success()) is True

    assert fetch_hint(conn, submission_id) == (
        "Check your loop condition.",
        "case_1",
        True,
        None,
        None,
        True,
        Decimal("0.0012000"),
        "USD",
        1,
    )


def test_insert_rejected_hint_keeps_reason(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    outcome = make_success(passed=False, reason=LeakReason.CODE_BLOCK)

    insert_hint(conn, submission_id, outcome)

    row = fetch_hint(conn, submission_id)
    assert row[2] is False
    assert row[3] == "code_block"


def test_insert_failure_stores_error_and_no_content(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)

    insert_hint(conn, submission_id, make_failure())

    row = fetch_hint(conn, submission_id)
    assert row[:5] == (None, None, False, None, "timeout")
    assert row[6] == Decimal("0.0005000")  # a failed call is still billed


def test_second_insert_for_same_submission_is_ignored(conn: psycopg.Connection) -> None:
    submission_id, _ = insert_submission(conn)
    first = make_success()
    second = make_success(cost="0.0099000")

    assert insert_hint(conn, submission_id, first) is True
    assert insert_hint(conn, submission_id, second) is False

    count = conn.execute("SELECT count(*) FROM hints").fetchone()
    assert count == (1,)
    assert fetch_hint(conn, submission_id)[6] == Decimal(
        "0.0012000"
    )  # the first one wins


# --- get_current_monthly_spending ---


def month_start() -> datetime.datetime:
    return datetime.datetime.now(TZ).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )


def test_spending_is_zero_without_hints(conn: psycopg.Connection) -> None:
    assert get_current_monthly_spending(conn, TZ_NAME) == Decimal(0)


def test_spending_sums_all_outcomes_this_month(conn: psycopg.Connection) -> None:
    sub_a, student_id = insert_submission(conn)
    assignment_id = assignment_of(conn, sub_a)
    sub_b = add_submission(conn, student_id, assignment_id)
    sub_c = add_submission(conn, student_id, assignment_id)
    insert_hint(conn, sub_a, make_success(cost="0.0010000"))
    insert_hint(
        conn,
        sub_b,
        make_success(passed=False, reason=LeakReason.CODE_BLOCK, cost="0.0020000"),
    )
    insert_hint(conn, sub_c, make_failure(cost="0.0005000"))

    assert get_current_monthly_spending(conn, TZ_NAME) == Decimal("0.0035000")


def test_spending_excludes_last_month_and_includes_the_first_instant(
    conn: psycopg.Connection,
) -> None:
    start = month_start()
    sub_a, student_id = insert_submission(conn)
    assignment_id = assignment_of(conn, sub_a)
    sub_b = add_submission(conn, student_id, assignment_id)
    hint_created_at(
        conn,
        sub_a,
        start - datetime.timedelta(seconds=1),
        make_success(cost="0.0100000"),
    )
    hint_created_at(conn, sub_b, start, make_success(cost="0.0010000"))

    assert get_current_monthly_spending(conn, TZ_NAME) == Decimal("0.0010000")
