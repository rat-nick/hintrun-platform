"""The registry of assignment AI actions (FR-115): a run's `action` names an entry.

An action takes the run's request (copied from the assignment when it was queued) and
the tools (`tools.ActionTools`), and returns its proposals as a JSON object, stored as
the run's result. Whatever it raises ends the run `failed` with the exception's class
name. "tests" is ticket 175's (`tests_action`), "clarity" ticket 178's
(`clarity_action`), "own_check" ticket 179's (`own_check_action`), "restory" ticket
188's (`restory_action`), "solve" ticket 189's (`solve_action`). A claimed run of an
action with no entry fails `unknown_action`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from hintrun.assignment_ai.clarity_action import run_clarity_action
from hintrun.assignment_ai.clarity_prompt import CLARITY_PROMPT_VERSION
from hintrun.assignment_ai.own_check_action import run_own_check_action
from hintrun.assignment_ai.own_check_prompt import OWN_CHECK_PROMPT_VERSION
from hintrun.assignment_ai.restory_action import run_restory_action
from hintrun.assignment_ai.restory_prompt import RESTORY_PROMPT_VERSION
from hintrun.assignment_ai.solve_action import run_solve_action
from hintrun.assignment_ai.solve_prompt import SOLVE_PROMPT_VERSION
from hintrun.assignment_ai.tests_action import run_tests_action
from hintrun.assignment_ai.tests_prompt import TESTS_PROMPT_VERSION
from hintrun.assignment_ai.tools import ActionTools

ActionRun = Callable[[dict[str, Any], ActionTools], dict[str, Any]]


@dataclass(frozen=True)
class AiAction:
    run: ActionRun
    # Stored with each run of the action: it labels the prompt text that ran.
    prompt_version: str


ACTIONS: dict[str, AiAction] = {
    "tests": AiAction(run_tests_action, TESTS_PROMPT_VERSION),
    "clarity": AiAction(run_clarity_action, CLARITY_PROMPT_VERSION),
    "own_check": AiAction(run_own_check_action, OWN_CHECK_PROMPT_VERSION),
    "restory": AiAction(run_restory_action, RESTORY_PROMPT_VERSION),
    "solve": AiAction(run_solve_action, SOLVE_PROMPT_VERSION),
}
