"""The assignment form's three steps (FR-114) for tests that need to reach one."""

import re

from flask.testing import FlaskClient
from web_helpers import post_form


def step_url(assignment_id: int, step: str) -> str:
    return f"/teacher/assignment/{assignment_id}/edit/{step}"


def start_assignment(
    client: FlaskClient,
    class_id: int,
    *,
    kind: str = "stdin",
    title: str = "Zbir",
    go: str = "resenje",
) -> int:
    """Step 1's first save: the id of the closed assignment it made. `go` names the step
    it answers with (any of the three)."""
    response = post_form(
        client,
        f"/teacher/class/{class_id}/assignments/new",
        {
            "step": "tekst",
            "title": title,
            "description": "Saberi brojeve.",
            "kind": kind,
            "go": go,
        },
    )
    assert response.status_code == 303, response.get_data(as_text=True)[:300]
    match = re.search(r"/assignment/(\d+)/edit/", response.location)
    assert match is not None
    return int(match.group(1))
