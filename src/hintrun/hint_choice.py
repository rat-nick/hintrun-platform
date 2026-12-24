"""Which failing test a hint request is about (FR-87).

The student may name one visible failing test, choose "hidden tests" as one choice, or
choose nothing. The form posts one field: empty, a visible test's real name, or
HINT_CHOICE_HIDDEN. Whether the choice is a failing test of that submission is checked
by the request's own UPDATE (REQUEST_HINT_QUERY), not here.
"""

from dataclasses import dataclass
from typing import Literal

# The form field, and its value for "hidden tests". The route and the results page's
# form (ticket 082) both use these, so the two cannot drift apart.
HINT_CHOICE_FIELD = "test"
# The select on the hint form. A row button posts HINT_CHOICE_FIELD and wins over it.
HINT_SELECT_FIELD = "test_select"
# A test could in principle carry this name too. The request query refuses "hidden
# tests" for a submission that has a visible test of this name, so the marker never
# silently stands for the wrong test.
HINT_CHOICE_HIDDEN = "__hidden_tests__"

HintChoiceKind = Literal["none", "visible", "hidden"]


@dataclass(frozen=True)
class HintChoice:
    """`test` is the real name of the chosen visible test; `hidden` means "hidden
    tests". At most one is set; neither means the model picks the test, as before."""

    test: str | None = None
    hidden: bool = False

    @property
    def kind(self) -> HintChoiceKind:
        """What is logged: never the name, which can describe the test's input."""
        if self.hidden:
            return "hidden"
        if self.test is not None:
            return "visible"
        return "none"


NO_CHOICE = HintChoice()


def parse_hint_choice(raw: str) -> HintChoice | None:
    """The choice a posted field value stands for, or None when no test can have that
    name. Names are compared exactly as stored, so nothing is stripped."""
    if raw == "":
        return NO_CHOICE
    if raw == HINT_CHOICE_HIDDEN:
        return HintChoice(hidden=True)
    # PostgreSQL text cannot hold NUL, so no stored test name has one, and the driver
    # would refuse to send it.
    if "\x00" in raw:
        return None
    return HintChoice(test=raw)
