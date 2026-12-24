"""FR-107: what the assignment page's Uživo tab shows about the students, built once
for the page and for its refresh fragment so the two never differ.

The state of a student is `progress_state.cell_state` (via `StudentProgress.state`),
the same rule as the Napredak grid; the refresh choices and cookie are Napredak's.
"""

import datetime
import statistics
from dataclasses import dataclass

from hintrun.napredak import SOLVED_STATES, minutes_since, surname_key
from hintrun.progress_state import CellState
from hintrun.teacher_db import StudentProgress

# Filter value in `?ucenici=` -> the states it keeps. "svi" (or anything else) keeps all.
FILTERS: dict[str, tuple[CellState, ...]] = {
    "zapeli": (CellState.STUCK,),
    "rade": (CellState.WORKING,),
    "nisu-poceli": (CellState.NOT_STARTED,),
    "resili": SOLVED_STATES,
}
ALL_FILTER = "svi"
# Zapeo first (the teacher acts on them), then Radi, Nije počeo, Rešeno.
_STATE_ORDER = {
    CellState.STUCK: 0,
    CellState.WORKING: 1,
    CellState.NOT_STARTED: 2,
    CellState.SOLVED: 3,
    CellState.SOLVED_HARD: 3,
}


@dataclass(frozen=True)
class LiveStudent:
    name: str
    state: CellState
    attempts: int
    minutes_ago: int | None  # since the last submission; None: nothing submitted
    best_passed: int | None
    total: int | None
    submission_id: int | None  # the latest submission (T-5b)


@dataclass(frozen=True)
class LiveStrip:
    enrolled: int
    submitted: int
    solved: int
    stuck: int
    median_attempts: float | None  # over students who solved it; None: nobody did


@dataclass(frozen=True)
class LiveView:
    strip: LiveStrip
    students: list[LiveStudent]  # after the filter
    counts: dict[str, int]  # filter value -> students, for every filter and "svi"
    chosen: str


def chosen_filter(value: str | None) -> str:
    return value if value in FILTERS else ALL_FILTER


def _state(p: StudentProgress) -> CellState:
    state = p.state
    if state is CellState.NOT_STARTED and p.attempts:
        # Attempts exist but none is checked yet (still queued): they are working.
        return CellState.WORKING
    return state


def build_live(
    progress: list[StudentProgress],
    chosen: str,
    now: datetime.datetime,
) -> LiveView:
    students = [
        LiveStudent(
            p.name,
            _state(p),
            p.attempts,
            minutes_since(p.latest_at, now) if p.latest_at else None,
            p.best_passed,
            p.total,
            p.latest_submission_id,
        )
        for p in progress
    ]
    counts = {ALL_FILTER: len(students)} | {
        key: sum(1 for s in students if s.state in kept)
        for key, kept in FILTERS.items()
    }
    kept_states = FILTERS.get(chosen)
    shown = [s for s in students if kept_states is None or s.state in kept_states]
    shown.sort(key=lambda s: surname_key(s.name))
    shown.sort(key=lambda s: _STATE_ORDER[s.state])
    solved_at = [p.solved_at for p in progress if p.solved_at is not None]
    strip = LiveStrip(
        enrolled=len(students),
        submitted=sum(1 for s in students if s.attempts),
        solved=counts["resili"],
        stuck=counts["zapeli"],
        # Median, not mean: one student with 40 attempts would drag a mean far from
        # what a typical student needed.
        median_attempts=statistics.median(solved_at) if solved_at else None,
    )
    return LiveView(strip, shown, counts, chosen)
