"""Ticket 171 (FR-113): "pre N min" on teacher pages follows the boards' rule: minutes
under an hour, hours under a day, then days."""

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from test_assignment_live import me, row_of, seed_live  # noqa: F401


def render(app: Flask, macro: str, minutes: int) -> str:
    source = (
        '{% from "_course_parts.html" import ago_minutes, last_ago_minutes %}'
        "{{ " + macro + "(" + str(minutes) + ") }}"
    )
    return app.jinja_env.from_string(source).render().strip()


@pytest.mark.parametrize(
    ("minutes", "plain", "last"),
    [
        (5, "pre 5 min", "poslednji pre 5 min"),
        (59, "pre 59 min", "poslednji pre 59 min"),
        (129, "pre 2 h", "poslednji pre 2 h"),
        (60 * 24 * 3 + 7, "pre 3 d", "poslednji pre 3 d"),
    ],
)
def test_the_macros_use_the_boards_rule(
    app: Flask, minutes: int, plain: str, last: str
) -> None:
    # Predaje rows use ago_minutes; Uživo and the Napredak "Zapeo" list use last_ago_minutes.
    assert render(app, "ago_minutes", minutes) == plain
    assert render(app, "last_ago_minutes", minutes) == last


def test_uzivo_says_hours_for_a_last_attempt_129_minutes_old(
    logged_in_teacher: FlaskClient,
    me: int,  # noqa: F811
    db: psycopg.Connection,
) -> None:
    assignment_id, ids = seed_live(db, me)
    db.execute(
        "UPDATE submissions SET created_at = now() - interval '129 minutes' "
        "WHERE student_id = %s",
        (ids["stuck"],),
    )
    db.commit()

    body = logged_in_teacher.get(f"/teacher/assignment/{assignment_id}").data.decode()

    assert "4 pok. · poslednji pre 2 h" in row_of(body, "Sara Zapeli")
