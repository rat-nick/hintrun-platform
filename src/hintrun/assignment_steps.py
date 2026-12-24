"""The three steps of the assignment form (FR-114) and what each one says about itself.

Pure logic, no request and no database: the route fills `Progress` from the stored
assignment, and the templates draw the answers. Texts are built in the templates, so
this module only decides.
"""

from dataclasses import dataclass
from typing import Literal

# The steps in order, and the URL part of each.
TEXT = "tekst"
SOLUTION = "resenje"
SETTINGS = "podesavanja"
STEPS = (TEXT, SOLUTION, SETTINGS)


def step_after(step: str) -> str | None:
    index = STEPS.index(step)
    return STEPS[index + 1] if index + 1 < len(STEPS) else None


def step_before(step: str) -> str | None:
    index = STEPS.index(step)
    return STEPS[index - 1] if index > 0 else None


@dataclass(frozen=True)
class Progress:
    """What is stored about an assignment. All false and zero for one not saved yet."""

    title: bool
    text: bool
    solution: bool
    tests: int
    visible_tests: int
    # Open now, or students have submitted: it has been opened at some point.
    opened: bool


@dataclass(frozen=True)
class StepView:
    slug: str
    number: int
    current: bool
    done: bool
    tests: int
    visible_tests: int


def step_is_done(step: str, progress: Progress) -> bool:
    """Step 1 with a title and a text, step 2 with a reference solution and at least
    one test, step 3 once the assignment has been opened."""
    if step == TEXT:
        return progress.title and progress.text
    if step == SOLUTION:
        return progress.solution and progress.tests > 0
    return progress.opened


def step_views(current: str, progress: Progress) -> list[StepView]:
    return [
        StepView(
            slug=step,
            number=number,
            current=step == current,
            done=step_is_done(step, progress),
            tests=progress.tests,
            visible_tests=progress.visible_tests,
        )
        for number, step in enumerate(STEPS, start=1)
    ]


# How the last run of the reference solution on the saved tests ended (FR-82).
SolutionCheck = Literal["none", "waiting", "passes", "fails", "failed"]


@dataclass(frozen=True)
class Readiness:
    """The "Spremno za učenike?" list. Only a missing text or missing tests keep the
    assignment from being opened: FR-82 says a solution that fails does not block."""

    text: bool
    tests: int
    visible_tests: int
    solution: SolutionCheck
    # Cases the solution does not pass, and all cases it ran on.
    solution_failing: int
    solution_total: int
    lesson_date: str

    @property
    def can_open(self) -> bool:
        return self.text and self.tests > 0
