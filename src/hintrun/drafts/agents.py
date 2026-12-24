"""The draft agents the worker can run, by the name `drafts.agent` gives in config.toml.

To add one, import its function and add it here.
"""

from hintrun.drafts.agent import graph_agent
from hintrun.drafts.contract import DraftAgent
from hintrun.drafts.stub import stub_agent

AGENTS: dict[str, DraftAgent] = {
    "stub": stub_agent,
    "graph": graph_agent,
}


def agent_by_name(name: str) -> DraftAgent:
    """The agent registered as `name`. Raises ValueError for a name nobody registered,
    which the worker does at startup, so a typo in config.toml stops it at once."""
    try:
        return AGENTS[name]
    except KeyError:
        known = ", ".join(sorted(AGENTS))
        raise ValueError(f"drafts.agent {name!r} is not one of: {known}") from None
