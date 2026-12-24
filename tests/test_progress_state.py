"""FR-104 (ticket 134): the Napredak cell state rule and the rail counts."""

from dataclasses import dataclass

import pytest

from hintrun.progress_state import (
    CellState,
    CheckedAttempt,
    build_rail,
    cell_state,
    earlier_summary,
)

FAIL0 = CheckedAttempt(0, False)  # also a crash or a compile error
SOLVED = CheckedAttempt(3, True)


def failed(passed: int) -> CheckedAttempt:
    return CheckedAttempt(passed, False)


@pytest.mark.parametrize(
    ("attempts", "expected"),
    [
        ([], CellState.NOT_STARTED),
        ([failed(1)], CellState.WORKING),
        ([failed(1), failed(1)], CellState.WORKING),  # 2 failures
        ([FAIL0, FAIL0, FAIL0], CellState.STUCK),  # exactly 3, no increase
        ([FAIL0, FAIL0, failed(1)], CellState.WORKING),  # the last one raised the best
        (
            [failed(2), failed(2), failed(2)],
            CellState.STUCK,
        ),  # first attempt is baseline
        ([failed(2), failed(1), failed(2)], CellState.STUCK),
        ([failed(2), failed(3), failed(3)], CellState.WORKING),
        ([failed(1), FAIL0, FAIL0], CellState.STUCK),
        ([failed(2), failed(1), FAIL0, failed(2)], CellState.STUCK),  # 2 not above 2
        ([failed(2), failed(1), FAIL0, failed(3)], CellState.WORKING),
        ([failed(1), failed(2), FAIL0, FAIL0, FAIL0], CellState.STUCK),
        ([SOLVED], CellState.SOLVED),
        ([FAIL0, FAIL0, SOLVED], CellState.SOLVED),  # solved in exactly attempt 3
        ([FAIL0, FAIL0, FAIL0, SOLVED], CellState.SOLVED_HARD),  # attempt 4
        ([FAIL0, FAIL0, FAIL0, FAIL0, SOLVED], CellState.SOLVED_HARD),
        ([SOLVED, FAIL0, FAIL0, FAIL0], CellState.SOLVED),  # solved stays solved
    ],
)
def test_cell_state(attempts: list[CheckedAttempt], expected: CellState) -> None:
    assert cell_state(attempts) is expected


@dataclass(frozen=True)
class Cell:
    state: CellState
    attempts: int = 1
    best_passed: int | None = 0
    total: int | None = 3


def test_rail_counts_and_stuck_list() -> None:
    cells = {
        (1, 10): Cell(CellState.STUCK, attempts=5, best_passed=1),
        (1, 11): Cell(CellState.SOLVED),
        (2, 10): Cell(CellState.SOLVED),
        (2, 11): Cell(CellState.SOLVED_HARD),
        (3, 10): Cell(CellState.WORKING),
    }
    rail = build_rail([1, 2, 3, 4], [10, 11], cells)
    assert rail.stuck_now == (1,)
    assert rail.solved_all == (2,)
    assert rail.nothing_yet == (4,)
    assert [
        (e.student_id, e.assignment_id, e.attempts, e.best_passed, e.total)
        for e in rail.stuck_list
    ] == [(1, 10, 5, 1, 3)]


def test_rail_with_no_assignment_today() -> None:
    rail = build_rail([1, 2], [], {})
    assert rail.solved_all == ()
    assert rail.stuck_now == ()
    assert rail.nothing_yet == (1, 2)


def test_earlier_summary_counts_solved_of_all_earlier() -> None:
    cells = {
        (1, 20): Cell(CellState.SOLVED),
        (1, 21): Cell(CellState.WORKING),
        (1, 22): Cell(CellState.SOLVED_HARD),
    }
    summary = earlier_summary(1, [20, 21, 22, 23], cells)
    assert (summary.solved, summary.of) == (2, 4)
