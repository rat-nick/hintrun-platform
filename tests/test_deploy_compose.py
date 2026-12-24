"""The production app container gets only the variables compose.yaml lists (no
env_file, and the config does not read .env), so a setting the deploy notes tell him to
put in production's .env reaches the app only if it is listed here."""

from pathlib import Path
from typing import Any

import pytest
import yaml

COMPOSE = Path(__file__).resolve().parent.parent / "compose.yaml"


def app_environment() -> dict[str, Any]:
    compose = yaml.safe_load(COMPOSE.read_text())
    environment: dict[str, Any] = compose["services"]["app"]["environment"]
    return environment


# FR-95: without both, the waitlist form stays closed. Empty is their default.
@pytest.mark.parametrize(
    "key", ["HINTRUN_WAITLIST__HOLDER_NAME", "HINTRUN_WAITLIST__HOLDER_EMAIL"]
)
def test_the_waitlist_holder_from_production_env_reaches_the_app(key: str) -> None:
    assert app_environment().get(key) == f"${{{key}:-}}"
