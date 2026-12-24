"""Accepted AI changes and "Poništi" (FR-118, ticket 177).

Every change the teacher accepts from the AI keeps the step's fields before and after
(`record_ai_change`). Undoing one puts the `before` fields back. When the step was
edited since, or a later change on the step exists, the route asks first (`undo_plan`),
because those are lost too: the plan counts them. Only AI changes are recorded, not the
teacher's own typing (that is autosave).
"""

import datetime
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from hintrun.reference_checks import queue_reference_check
from hintrun.tests_review import money_text

TEXT_STEP = "tekst"
SOLUTION_STEP = "resenje"

# The assignment columns each step holds; a change keeps exactly these.
STEP_FIELDS = {
    TEXT_STEP: ("title", "description"),
    SOLUTION_STEP: ("reference_solution", "reference_language", "test_file"),
}

TESTS_ADDED = "tests_added"

Fields = dict[str, Any]


def step_fields(conn: psycopg.Connection, assignment_id: int, step: str) -> Fields:
    """The step's fields as stored now."""
    columns = STEP_FIELDS[step]
    query = sql.SQL("SELECT {} FROM assignments WHERE id = %s").format(
        sql.SQL(", ").join(sql.Identifier(column) for column in columns)
    )
    row = conn.execute(query, (assignment_id,)).fetchone()
    if row is None:
        raise LookupError(assignment_id)
    return dict(zip(columns, row, strict=True))


def record_ai_change(
    conn: psycopg.Connection,
    *,
    assignment_id: int,
    run_id: int | None,
    step: str,
    action: str,
    before: Fields,
    after: Fields,
    teacher_id: int,
) -> int:
    """Keep the step's fields before and after an accepted AI change; returns its id.
    The caller owns the transaction."""
    row = conn.execute(
        "INSERT INTO assignment_changes "
        "(assignment_id, run_id, step, action, before, after, teacher_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            assignment_id,
            run_id,
            step,
            action,
            Jsonb(before),
            Jsonb(after),
            teacher_id,
        ),
    ).fetchone()
    if row is None:
        raise RuntimeError("insert returned no row")
    return int(row[0])


@dataclass(frozen=True)
class ChangeView:
    """One line of a step's "Izmene AI"."""

    id: int
    action: str
    when: str
    cost: str | None
    undone: bool


def list_changes(
    conn: psycopg.Connection, assignment_id: int, step: str, zone: ZoneInfo
) -> list[ChangeView]:
    """The step's AI changes, newest first, with what the run cost."""
    rows = conn.execute(
        "SELECT c.id, c.action, c.created_at, r.cost, c.undone_at IS NOT NULL "
        "FROM assignment_changes c LEFT JOIN assignment_ai_runs r ON r.id = c.run_id "
        "WHERE c.assignment_id = %s AND c.step = %s ORDER BY c.id DESC",
        (assignment_id, step),
    ).fetchall()
    return [
        ChangeView(
            id=row[0],
            action=row[1],
            when=_when(row[2], zone),
            cost=money_text(Decimal(row[3])) if row[3] is not None else None,
            undone=row[4],
        )
        for row in rows
    ]


def _when(moment: datetime.datetime, zone: ZoneInfo) -> str:
    return moment.astimezone(zone).strftime("%d. %m. %Y. %H:%M")


@dataclass(frozen=True)
class StoredChange:
    id: int
    assignment_id: int
    step: str
    before: Fields
    after: Fields
    undone: bool


def get_change(
    conn: psycopg.Connection, assignment_id: int, change_id: int
) -> StoredChange | None:
    row = conn.execute(
        "SELECT id, assignment_id, step, before, after, undone_at IS NOT NULL "
        "FROM assignment_changes WHERE id = %s AND assignment_id = %s",
        (change_id, assignment_id),
    ).fetchone()
    return StoredChange(*row) if row is not None else None


@dataclass(frozen=True)
class UndoPlan:
    """What undoing one change loses besides the change itself."""

    later_changes: int
    edited_since: bool

    @property
    def needs_confirmation(self) -> bool:
        return self.later_changes > 0 or self.edited_since


def undo_plan(conn: psycopg.Connection, change: StoredChange) -> UndoPlan:
    """The later changes on the step that are still in force, and whether the step's
    fields differ from what the newest change in force left there (the teacher edited
    them since)."""
    newest = conn.execute(
        "SELECT id, after FROM assignment_changes "
        "WHERE assignment_id = %s AND step = %s AND undone_at IS NULL "
        "ORDER BY id DESC LIMIT 1",
        (change.assignment_id, change.step),
    ).fetchone()
    later = conn.execute(
        "SELECT COUNT(*) FROM assignment_changes "
        "WHERE assignment_id = %s AND step = %s AND undone_at IS NULL AND id > %s",
        (change.assignment_id, change.step, change.id),
    ).fetchone()
    if newest is None or later is None:
        raise LookupError(change.id)
    current = step_fields(conn, change.assignment_id, change.step)
    return UndoPlan(later_changes=int(later[0]), edited_since=current != newest[1])


def undo_change(conn: psycopg.Connection, change: StoredChange) -> None:
    """Put the step's `before` fields back and mark the change, and every later one
    on the step, undone. A restored solution or test file queues the check (FR-82).
    The caller owns the transaction and has checked the plan."""
    columns = STEP_FIELDS[change.step]
    conn.execute(
        "SELECT 1 FROM assignments WHERE id = %s FOR UPDATE", (change.assignment_id,)
    )
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(column)) for column in columns
    )
    conn.execute(
        sql.SQL("UPDATE assignments SET {} WHERE id = %s").format(assignments),
        [*(change.before[column] for column in columns), change.assignment_id],
    )
    conn.execute(
        "UPDATE assignment_changes SET undone_at = CURRENT_TIMESTAMP "
        "WHERE assignment_id = %s AND step = %s AND undone_at IS NULL AND id >= %s",
        (change.assignment_id, change.step, change.id),
    )
    if change.step == SOLUTION_STEP:
        queue_reference_check(conn, change.assignment_id)
