"""FR-104: the state of one Napredak cell, and the counts beside the grid.

Pure functions, no database: `get_class_progress` fetches the attempts, these decide
what they mean. The teacher pages (the grid, the Predaje labels, the assignment page)
all use `cell_state`, so "Zapeo" means the same everywhere. Students never see these
labels.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import NamedTuple, Protocol

# Solved in this many checked attempts or fewer is "Rešeno"; more is "uz muku".
EASY_ATTEMPTS = 3
# This many failed checked attempts in a row, none raising the best, is "Zapeo". With
# exactly this many attempts, the first one is the baseline the other two must beat.
STUCK_ATTEMPTS = 3


class CellState(StrEnum):
    NOT_STARTED = "not_started"  # Nije počeo
    WORKING = "working"  # Radi
    STUCK = "stuck"  # Zapeo
    SOLVED = "solved"  # Rešeno
    SOLVED_HARD = "solved_hard"  # Rešeno uz muku


class CheckedAttempt(NamedTuple):
    """One finished check: how many tests passed, and whether all of them did."""

    passed: int
    solved: bool


def cell_state(attempts: Sequence[CheckedAttempt]) -> CellState:
    """The state from a student's checked attempts at one assignment, oldest first.

    Only attempts that finished a check belong here. Still queued or running attempts
    and system failures ("Provera nije uspela") are left out by the caller; a crash or
    a compile error is a checked attempt that passed 0 tests.

    - no attempt: Nije počeo
    - solved in attempt 1 to 3: Rešeno; in attempt 4 or later: Rešeno uz muku
    - not solved, and the last 3 attempts all failed without any of them passing more
      tests than the best of the attempts before them: Zapeo. With exactly 3 attempts
      the first one is that baseline (2/5, 2/5, 2/5 is Zapeo), so attempts 2 and 3 must
      beat it. Fewer than 3 attempts is never Zapeo.
    - otherwise: Radi
    """
    if not attempts:
        return CellState.NOT_STARTED
    for number, attempt in enumerate(attempts, start=1):
        if attempt.solved:
            return (
                CellState.SOLVED if number <= EASY_ATTEMPTS else CellState.SOLVED_HARD
            )
    if len(attempts) >= STUCK_ATTEMPTS:
        if len(attempts) == STUCK_ATTEMPTS:
            before, last = attempts[:1], attempts[1:]
        else:
            before, last = attempts[:-STUCK_ATTEMPTS], attempts[-STUCK_ATTEMPTS:]
        best_before = max((a.passed for a in before), default=0)
        if max(a.passed for a in last) <= best_before:
            return CellState.STUCK
    return CellState.WORKING


class ProgressCell(Protocol):
    """What the counts below need from a cell (`ClassProgressCell` has it)."""

    @property
    def state(self) -> CellState: ...
    @property
    def attempts(self) -> int: ...
    @property
    def best_passed(self) -> int | None: ...
    @property
    def total(self) -> int | None: ...


@dataclass(frozen=True)
class StuckEntry:
    """One line of the "Zapeli sada" list."""

    student_id: int
    assignment_id: int
    attempts: int
    best_passed: int | None
    total: int | None


@dataclass(frozen=True)
class EarlierSummary:
    """The "Ranije" column of one student: solved X of Y older assignments."""

    solved: int
    of: int


@dataclass(frozen=True)
class ProgressRail:
    stuck_now: tuple[int, ...]  # student ids with any Zapeo cell today
    solved_all: tuple[int, ...]  # student ids who solved every assignment of today
    nothing_yet: tuple[int, ...]  # student ids with no attempt on today's assignments
    stuck_list: tuple[StuckEntry, ...]


def build_rail(
    student_ids: Iterable[int],
    today_assignment_ids: Sequence[int],
    cells: Mapping[tuple[int, int], ProgressCell],
) -> ProgressRail:
    """The side rail of the grid. `cells` is keyed (student_id, assignment_id) and
    holds only pairs with attempts. With no assignment today nobody has "solved all"
    (that would be true of everyone) and everybody has "nothing yet"."""
    stuck_now: list[int] = []
    solved_all: list[int] = []
    nothing_yet: list[int] = []
    stuck_list: list[StuckEntry] = []
    solved_states = (CellState.SOLVED, CellState.SOLVED_HARD)
    for student_id in student_ids:
        today = [cells.get((student_id, a)) for a in today_assignment_ids]
        if all(c is None for c in today):
            nothing_yet.append(student_id)
        if today and all(c is not None and c.state in solved_states for c in today):
            solved_all.append(student_id)
        is_stuck = False
        for assignment_id, cell in zip(today_assignment_ids, today, strict=True):
            if cell is not None and cell.state is CellState.STUCK:
                is_stuck = True
                stuck_list.append(
                    StuckEntry(
                        student_id,
                        assignment_id,
                        cell.attempts,
                        cell.best_passed,
                        cell.total,
                    )
                )
        if is_stuck:
            stuck_now.append(student_id)
    return ProgressRail(
        tuple(stuck_now), tuple(solved_all), tuple(nothing_yet), tuple(stuck_list)
    )


def earlier_summary(
    student_id: int,
    earlier_assignment_ids: Sequence[int],
    cells: Mapping[tuple[int, int], ProgressCell],
) -> EarlierSummary:
    """Solved X of Y over the assignments that are not today's."""
    solved_states = (CellState.SOLVED, CellState.SOLVED_HARD)
    solved = sum(
        1
        for a in earlier_assignment_ids
        if (c := cells.get((student_id, a))) is not None and c.state in solved_states
    )
    return EarlierSummary(solved, len(earlier_assignment_ids))
