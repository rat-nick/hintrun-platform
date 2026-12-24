"""What a self-refreshing page shows, and whether it still waits for more (FR-11, FR-48).

The student's results page and the teacher's submission page both poll a token route
(ticket 022, 025). This is the only place that decides "still waiting", so a page and
its poll route can never disagree and the two pages never drift apart.
"""

import math
from dataclasses import dataclass

from hintrun.config import Settings

# Statuses in which the result is not final yet.
UNFINISHED_STATUSES = ("queued", "running")
# After this long the check is "slower than usual"; after the second limit the page
# stops polling so a stuck submission does not keep a phone busy forever.
SLOW_AFTER_SECONDS = 30
STOP_REFRESH_AFTER_SECONDS = 120


def poll_every(settings: Settings) -> str:
    """The interval as htmx writes it after "every ": "1", "0.5" (no trailing ".0")."""
    return f"{settings.web.poll_interval_s:g}s"


def refresh_seconds(settings: Settings) -> int:
    """The no-JavaScript reload: a meta refresh takes whole seconds, never less than 1."""
    return max(1, math.ceil(settings.web.poll_interval_s))


@dataclass(frozen=True)
class PageState:
    """What the page shows, and whether it is still waiting for more."""

    token: str
    waiting: bool
    slow: bool
    stopped: bool


def page_state(
    status: str, age_seconds: float, hint_state: str, hint_shown: bool
) -> PageState:
    """The token is short and carries nothing personal. The poll route compares it with
    the one the page was rendered with: any difference means "reload".

    `hint_state` "pending" keeps the page waiting; any other value only goes into the
    token, so a change of it makes the page reload once.
    """
    unfinished = status in UNFINISHED_STATUSES
    slow = unfinished and age_seconds >= SLOW_AFTER_SECONDS
    stopped = unfinished and age_seconds >= STOP_REFRESH_AFTER_SECONDS
    # A stuck check stops waiting; a pending hint is bounded by its own timeout.
    waiting = (unfinished and not stopped) or hint_state == "pending"
    token = status
    if stopped:
        token += "-stopped"
    elif slow:
        token += "-slow"
    token += ".hint-" + ("shown" if hint_shown else hint_state)
    return PageState(token, waiting, slow, stopped)


HINT_PART = ".hint-"


def only_the_hint_changed(shown: str, current: str) -> bool:
    """The token a page was drawn with against the current one: true when the status
    part is the same and only the hint part differs, so the page can swap the hint
    area in place (ticket 121). Anything else, or a token this code did not write,
    is a reload."""
    shown_status, found_shown, _ = shown.partition(HINT_PART)
    current_status, found_current, _ = current.partition(HINT_PART)
    return bool(found_shown and found_current and shown_status == current_status)


def was_waiting_for_the_check(shown: str) -> bool:
    """The page was drawn while the check had not finished ("queued", "running", with
    or without the "-slow" mark), so whatever moved, it can swap the regions that
    waiting changes in place (ticket 122). A token this code did not write is false."""
    status, found, _ = shown.partition(HINT_PART)
    return bool(found) and status.split("-")[0] in UNFINISHED_STATUSES
