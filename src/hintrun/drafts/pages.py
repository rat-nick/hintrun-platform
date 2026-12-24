"""What the teacher's draft pages read and decide (FR-90, D67, ticket 099).

Access follows D40: a teacher sees only their own drafts, an admin all of them, and
the caller turns None into 404, so another teacher's draft looks like a missing one.
"""

import datetime
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import psycopg
import psycopg.rows

from hintrun.config import Settings
from hintrun.drafts.budget import draft_spending_this_month, drafts_are_off
from hintrun.drafts.queue import StoredDraft, get_draft

# The class page shows this many of the newest drafts.
DRAFT_LIST_MAX = 10

OffReason = Literal["no_budget", "spent"]


def drafts_off_reason(conn: psycopg.Connection, settings: Settings) -> OffReason | None:
    """Why no draft can be asked for now, or None when one can.

    The same rule and the same month's spending the job applies (drafts.budget): off
    is what fails a claimed draft `drafts_off` (also an empty llm.provider, shown as
    "no_budget"), spent is what makes its first LLM call raise DraftBudgetExceeded.
    """
    if drafts_are_off(settings):
        return "no_budget"
    spent = draft_spending_this_month(conn, settings.llm.budget_timezone)
    if spent >= settings.drafts.monthly_cost_cap:
        return "spent"
    return None


def has_waiting_draft(conn: psycopg.Connection, teacher_id: int) -> bool:
    """Whether the teacher has a draft queued or running: drafts run one at a time."""
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM assignment_drafts "
        "WHERE teacher_id = %s AND status IN ('queued', 'running'))",
        (teacher_id,),
    ).fetchone()
    return bool(row and row[0])


def lock_teacher(conn: psycopg.Connection, teacher_id: int) -> None:
    """Serialise two requests of one teacher, so both cannot pass `has_waiting_draft`."""
    conn.execute("SELECT id FROM teachers WHERE id = %s FOR UPDATE", (teacher_id,))


def visible_draft(
    conn: psycopg.Connection, draft_id: int, staff_id: int, is_admin: bool
) -> StoredDraft | None:
    found = get_draft(conn, draft_id)
    if found is None or not (is_admin or found.teacher_id == staff_id):
        return None
    return found


@dataclass(frozen=True)
class DraftListItem:
    id: int
    topic: str
    status: str
    verified: bool
    title: str | None
    created_at: datetime.datetime
    teacher_name: str


def list_drafts(
    conn: psycopg.Connection, staff_id: int, is_admin: bool
) -> list[DraftListItem]:
    """The staff member's drafts, newest first; all of them for an admin."""
    with conn.cursor(row_factory=psycopg.rows.class_row(DraftListItem)) as cur:
        cur.execute(
            """
            SELECT d.id, d.topic, d.status, d.verified,
                   d.outcome -> 'draft' ->> 'title' AS title, d.created_at,
                   t.name AS teacher_name
            FROM assignment_drafts d JOIN teachers t ON t.id = d.teacher_id
            WHERE %(admin)s OR d.teacher_id = %(staff)s
            ORDER BY d.created_at DESC, d.id DESC
            LIMIT %(max)s
            """,
            {"admin": is_admin, "staff": staff_id, "max": DRAFT_LIST_MAX},
        )
        return cur.fetchall()


@dataclass(frozen=True)
class StepRow:
    step_no: int
    kind: str
    name: str
    duration_ms: int
    cost: Decimal | None
    summary: str | None


def list_steps(conn: psycopg.Connection, draft_id: int) -> list[StepRow]:
    with conn.cursor(row_factory=psycopg.rows.class_row(StepRow)) as cur:
        cur.execute(
            """
            SELECT step_no, kind, name, duration_ms, cost, summary
            FROM draft_steps WHERE draft_id = %s ORDER BY step_no
            """,
            (draft_id,),
        )
        return cur.fetchall()
