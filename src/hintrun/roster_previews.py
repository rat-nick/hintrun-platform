"""A checked roster file held between the preview and the import (FR-112, ticket 156).

The teacher uploads the file once. If it has no problem, its rows are stored here with
password hashes (never the passwords) and the preview page reads them back; the
"Uvezi" button imports from this record. A record belongs to one staff member and
expires; an expired record is never read and is deleted by the next preview.

None of these functions commits: the caller owns the transaction.
"""

import datetime
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb

from hintrun.structured_logging import log_event

logger = logging.getLogger(__name__)

Action = Literal["create", "exists"]


@dataclass(frozen=True)
class PreviewRow:
    line: int
    # Names and usernames stay out of repr (CLAUDE.md), as in db.Student.
    username: str = field(repr=False)
    firstname: str = field(repr=False)
    lastname: str = field(repr=False)
    action: Action
    # Set only for a row that creates an account; "exists" rows keep the old password.
    password_hash: str | None = field(repr=False)

    @property
    def name(self) -> str:
        # The same join as ImportRow.name, so the stored name matches today's import.
        return f"{self.firstname} {self.lastname}".strip()


@dataclass(frozen=True)
class Preview:
    id: uuid.UUID
    file_name: str
    delimiter: str
    class_ids: list[int]
    rows: list[PreviewRow]
    expires_at: datetime.datetime


def _row_to_json(row: PreviewRow) -> dict[str, Any]:
    return {
        "line": row.line,
        "username": row.username,
        "firstname": row.firstname,
        "lastname": row.lastname,
        "action": row.action,
        "password_hash": row.password_hash,
    }


def _row_from_json(data: dict[str, Any]) -> PreviewRow:
    return PreviewRow(
        line=int(data["line"]),
        username=str(data["username"]),
        firstname=str(data["firstname"]),
        lastname=str(data["lastname"]),
        action="create" if data["action"] == "create" else "exists",
        password_hash=data["password_hash"],
    )


def delete_expired_previews(conn: psycopg.Connection) -> int:
    """Delete every record past its expiry, whoever owns it. Returns how many."""
    cursor = conn.execute(
        "DELETE FROM roster_import_previews WHERE expires_at <= now()"
    )
    return cursor.rowcount


class ExpiredPreviewSweeper:
    """Deletes expired previews from the worker's main loop, at most once per interval.

    Each sweep is one DELETE in its own short connection and transaction. A failure is
    logged and the next sweep tries again: cleaning up must never stop the worker.
    """

    def __init__(
        self,
        interval_s: float,
        connect: Callable[[], psycopg.Connection],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval_s = interval_s
        self.connect = connect
        self.clock = clock
        self.last_sweep: float | None = None

    def tick(self) -> None:
        now = self.clock()
        if self.last_sweep is not None and now - self.last_sweep < self.interval_s:
            return
        self.last_sweep = now
        try:
            with self.connect() as conn:  # commits on leaving, closes the connection
                removed = delete_expired_previews(conn)
        except Exception as e:  # noqa: BLE001 - logged; the worker must keep running
            log_event(
                logger,
                "roster_preview_sweep_failed",
                level=logging.WARNING,
                reason=type(e).__name__,
            )
            return
        if removed:
            log_event(logger, "roster_previews_expired", removed=removed)


def store_preview(
    conn: psycopg.Connection,
    staff_id: int,
    file_name: str,
    delimiter: str,
    class_ids: list[int],
    rows: list[PreviewRow],
    minutes: int,
) -> uuid.UUID:
    """Store one checked file and return its id. Expired records go first (no cron)."""
    delete_expired_previews(conn)
    row = conn.execute(
        """
        INSERT INTO roster_import_previews
            (staff_id, expires_at, file_name, delimiter, class_ids, rows)
        VALUES (%s, now() + make_interval(mins => %s), %s, %s, %s, %s)
        RETURNING id
        """,
        (
            staff_id,
            minutes,
            file_name,
            delimiter,
            class_ids,
            Jsonb([_row_to_json(r) for r in rows]),
        ),
    ).fetchone()
    if row is None:  # INSERT ... RETURNING always returns the row
        raise RuntimeError("the preview was not stored")
    return uuid.UUID(str(row[0]))


def load_preview(
    conn: psycopg.Connection,
    preview_id: uuid.UUID,
    staff_id: int,
    for_update: bool = False,
) -> Preview | None:
    """The record if it exists, belongs to this staff member and has not expired.

    Ownership is checked for admins too: a preview is its creator's alone. With
    `for_update` the row stays locked until the caller's transaction ends, so two
    clicks on "Uvezi" cannot import the same record twice: the second waits, then
    finds it deleted.
    """
    query = """
        SELECT id, file_name, delimiter, class_ids, rows, expires_at
        FROM roster_import_previews
        WHERE id = %s AND staff_id = %s AND expires_at > now()
    """
    if for_update:
        query += " FOR UPDATE"
    row = conn.execute(query, (preview_id, staff_id)).fetchone()
    if row is None:
        return None
    return Preview(
        id=uuid.UUID(str(row[0])),
        file_name=row[1],
        delimiter=row[2],
        class_ids=[int(i) for i in row[3]],
        rows=[_row_from_json(r) for r in row[4]],
        expires_at=row[5],
    )


def delete_preview(conn: psycopg.Connection, preview_id: uuid.UUID) -> None:
    conn.execute("DELETE FROM roster_import_previews WHERE id = %s", (preview_id,))
