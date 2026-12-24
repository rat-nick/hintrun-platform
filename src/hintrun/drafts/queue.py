"""The draft queue (FR-90, D67): a teacher's request waits in `assignment_drafts` until a
job thread with nothing better to do claims it.

It works as the reference check queue does (claim with SKIP LOCKED, a lease, at most
`drafts.max_attempts` claims, D25's ownership check on every write); a job thread
claims a draft only when it claimed no submission and no reference check.

Ownership is the claim's `attempts` and its lease end (`locked_until`) together, held
in a `DraftLease`. A draft handed back on a stop goes back to its old `attempts`, so
the next claim has the same number again, but never the same `locked_until`.
"""

import datetime
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import psycopg
import psycopg.rows
from psycopg.types.json import Jsonb

from hintrun.drafts.contract import DraftOutcome
from hintrun.results import NUL, stored_text
from hintrun.wakeup import notify_worker

# Why a draft whose last allowed run lost its lease is failed.
ABANDONED_REASON = "abandoned"
# A Python str can hold half of a UTF-16 surrogate pair (an LLM's JSON "\ud800" decodes
# to one); neither UTF-8 text nor jsonb can store it.
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")
REPLACEMENT_CHARACTER = "�"


def storable_text(text: str) -> str:
    """Generated text as the database can store it: a NUL becomes the NUL symbol, as in
    a program's output, and a lone surrogate the replacement character."""
    return _LONE_SURROGATE.sub(REPLACEMENT_CHARACTER, stored_text(text))


def topic_problem(topic: str, topic_max_chars: int) -> str | None:
    """Why a topic cannot be queued ("blank", "too_long", "nul": PostgreSQL text
    cannot hold one), or None when it can."""
    if not topic.strip():
        return "blank"
    if len(topic) > topic_max_chars:
        return "too_long"
    if NUL in topic:
        return "nul"
    return None


# FR-98: a banned name is a Python-style identifier or dotted name. This limits the
# shape, not the content: no punctuation, quotes or non-ASCII letters, so no sentence
# or instruction to the model as written, but plain ASCII words (a student's first
# name) still pass one by one. The help text asks for no student names, as for the
# topic. The 64 characters are part of the format, like the language name's pattern.
_FORBIDDEN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
FORBIDDEN_NAME_MAX_CHARS = 64
_FORBIDDEN_SEPARATORS = re.compile(r"[,;\s]+")


def forbidden_names(text: str) -> list[str]:
    """The names in the form's field: split on commas, semicolons, spaces and new lines, without
    duplicates, in the teacher's order. Not yet checked (`forbidden_problem`)."""
    parts = (part for part in _FORBIDDEN_SEPARATORS.split(text) if part)
    return list(dict.fromkeys(parts))


def bad_forbidden_name(names: Sequence[str]) -> str | None:
    """The first name that is not an identifier or dotted name of at most
    FORBIDDEN_NAME_MAX_CHARS, or None when all are."""
    for name in names:
        if len(name) > FORBIDDEN_NAME_MAX_CHARS or not _FORBIDDEN_NAME.fullmatch(name):
            return name
    return None


@dataclass(frozen=True)
class ForbiddenProblem:
    """Why the banned names cannot be queued: "name" (`name` is not an identifier or
    dotted name) or "too_many" (more than `drafts.forbidden_max_names`)."""

    kind: str
    name: str = ""


def forbidden_problem(names: Sequence[str], max_names: int) -> ForbiddenProblem | None:
    bad = bad_forbidden_name(names)
    if bad is not None:
        return ForbiddenProblem("name", bad)
    if len(names) > max_names:
        return ForbiddenProblem("too_many")
    return None


def queue_draft(
    conn: psycopg.Connection,
    teacher_id: int,
    topic: str,
    *,
    language: str,
    ui_language: str,
    topic_max_chars: int,
    story: bool,
    forbidden: list[str] | tuple[str, ...],
) -> int:
    """Queue a draft for the teacher and return its id.

    Raises ValueError for a topic `topic_problem` refuses or a banned name that is not
    an identifier (`bad_forbidden_name`): either would reach the draft prompts. The
    number of names is the caller's to check (`forbidden_problem`). The caller owns
    the transaction; its commit wakes the worker (NFR-17).
    """
    problem = topic_problem(topic, topic_max_chars)
    if problem is not None:
        raise ValueError(f"topic is {problem}")
    if bad_forbidden_name(forbidden) is not None:
        raise ValueError("a banned name is not an identifier")
    row = conn.execute(
        """
        INSERT INTO assignment_drafts
            (teacher_id, topic, language, ui_language, story, forbidden)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (teacher_id, topic, language, ui_language, story, list(forbidden)),
    ).fetchone()
    if row is None:  # INSERT ... RETURNING always returns the row
        raise RuntimeError("the draft was not inserted")
    notify_worker(conn, "draft")
    return int(row[0])


@dataclass(frozen=True)
class ClaimedDraft:
    """A draft the worker owns until its lease runs out, with what the agent is given."""

    id: int
    teacher_id: int
    topic: str
    language: str
    ui_language: str
    # FR-98: the teacher's choices, as stored (drafts from before them: False, []).
    story: bool
    forbidden: list[str]
    attempts: int
    locked_until: datetime.datetime
    queue_wait_ms: int


@dataclass
class DraftLease:
    """What makes a run the owner of its draft: the claim's attempts and the lease's
    current end (`token`), which every step renews.

    `lock` serialises the run's writes with a stop that hands the draft back
    (`drafts.job.release_running_drafts`), so neither compares a stale token.
    """

    draft_id: int
    attempts: int
    token: datetime.datetime
    lock: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def of(cls, draft: ClaimedDraft) -> "DraftLease":
        return cls(draft.id, draft.attempts, draft.locked_until)

    def params(self) -> dict[str, Any]:
        return {"id": self.draft_id, "attempts": self.attempts, "token": self.token}

    def owns(self, attempts: int, status: str, locked_until: object) -> bool:
        """Whether a row read as (attempts, status, locked_until) is still this run's."""
        return (
            attempts == self.attempts
            and status == "running"
            and locked_until == self.token
        )


_CLAIM = """
    UPDATE assignment_drafts
    SET status = 'running',
        locked_until = NOW() + make_interval(secs => %s),
        attempts = attempts + 1,
        started_at = coalesce(started_at, NOW())
    WHERE id = (
        SELECT id FROM assignment_drafts
        WHERE status = 'queued'
           OR (status = 'running' AND locked_until < NOW() AND attempts < %s)
        ORDER BY created_at ASC
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, teacher_id, topic, language, ui_language, story, forbidden,
        attempts, locked_until,
        -- From queueing to the first claim, as for submissions.
        (EXTRACT(EPOCH FROM (started_at - created_at)) * 1000)::bigint AS queue_wait_ms
"""


def claim_draft(
    conn: psycopg.Connection, lease_s: int, max_attempts: int
) -> ClaimedDraft | None:
    """Claim the oldest waiting draft, or a running one whose lease ran out.

    The caller commits the claim so other job threads skip it.
    """
    with conn.cursor(row_factory=psycopg.rows.class_row(ClaimedDraft)) as cur:
        cur.execute(_CLAIM, (lease_s, max_attempts))
        return cur.fetchone()


@dataclass(frozen=True)
class AbandonedDraft:
    id: int
    teacher_id: int
    attempts: int


_ABANDON = """
    UPDATE assignment_drafts
    SET status = 'failed', error_reason = %s, finished_at = NOW()
    WHERE status = 'running' AND locked_until < NOW() AND attempts >= %s
    RETURNING id, teacher_id, attempts
"""


def abandon_exhausted_drafts(
    conn: psycopg.Connection, max_attempts: int
) -> list[AbandonedDraft]:
    """Fail the drafts whose last allowed run lost its lease (reason `abandoned`)."""
    with conn.cursor(row_factory=psycopg.rows.class_row(AbandonedDraft)) as cur:
        cur.execute(_ABANDON, (ABANDONED_REASON, max_attempts))
        return cur.fetchall()


@dataclass(frozen=True)
class EndedDraft:
    """A draft as its run left it: what the log line reports."""

    steps: int
    total_cost: Decimal


# D25: only the run that still owns the row writes: same attempts, still running, and
# the lease end it last set. Written out in each statement, so no SQL is built.
_FINISH = """
    UPDATE assignment_drafts
    SET status = 'done', outcome = %(outcome)s, verified = %(verified)s,
        finished_at = NOW()
    WHERE id = %(id)s AND attempts = %(attempts)s AND status = 'running'
        AND locked_until = %(token)s
    RETURNING (SELECT count(*) FROM draft_steps WHERE draft_id = %(id)s), total_cost
"""
_FAIL = """
    UPDATE assignment_drafts
    SET status = 'failed', error_reason = %(reason)s, finished_at = NOW()
    WHERE id = %(id)s AND attempts = %(attempts)s AND status = 'running'
        AND locked_until = %(token)s
    RETURNING (SELECT count(*) FROM draft_steps WHERE draft_id = %(id)s), total_cost
"""
# Hands the draft back unclaimed, as release_job does for a submission (NFR-13). The
# next claim sets a new locked_until, so this run's lease never matches again.
_RELEASE = """
    UPDATE assignment_drafts
    SET status = 'queued', attempts = attempts - 1, locked_until = NULL
    WHERE id = %(id)s AND attempts = %(attempts)s AND status = 'running'
        AND locked_until = %(token)s
"""


def finish_draft(
    conn: psycopg.Connection,
    lease: DraftLease,
    outcome: dict[str, Any],
    *,
    verified: bool,
) -> EndedDraft | None:
    """Store the agent's outcome (as `outcome_as_json` made it) and mark the draft done.

    Returns None, and stores nothing, if the run no longer owns the row. The caller
    owns the transaction and holds `lease.lock`.
    """
    params = {**lease.params(), "outcome": Jsonb(outcome), "verified": verified}
    return _ended(conn.execute(_FINISH, params).fetchone())


def fail_draft(
    conn: psycopg.Connection, lease: DraftLease, reason: str
) -> EndedDraft | None:
    """End the draft as failed with a fixed reason or an exception's class name (never
    its message: it may quote generated text). Otherwise as finish_draft."""
    params = {**lease.params(), "reason": reason}
    return _ended(conn.execute(_FAIL, params).fetchone())


def release_draft(conn: psycopg.Connection, lease: DraftLease) -> bool:
    """Give a running draft back to the queue without charging the attempt. False when
    the run no longer owned it. The caller owns the transaction and holds the lock."""
    return conn.execute(_RELEASE, lease.params()).rowcount == 1


def _ended(row: tuple[Any, ...] | None) -> EndedDraft | None:
    if row is None:
        return None
    return EndedDraft(steps=int(row[0]), total_cost=row[1])


def outcome_as_json(outcome: DraftOutcome) -> dict[str, Any]:
    """The outcome as stored, its texts made storable (`storable_text`).

    Raises (AttributeError, TypeError) when the outcome's fields are not of the
    contract's types: a typed agent cannot return such an outcome, but an untyped one
    can, and the job then fails the draft at once.
    """
    draft = None
    if outcome.draft is not None:
        draft = {
            name: storable_text(value) if isinstance(value, str) else value
            for name, value in outcome.draft.model_dump().items()
        }
    return {
        "draft": draft,
        "note": storable_text(outcome.note),
        "prompt_version": storable_text(outcome.prompt_version),
    }


@dataclass(frozen=True)
class StoredDraft:
    """A draft as stored, for the teacher's pages (ticket 099) and tests."""

    id: int
    teacher_id: int
    topic: str
    language: str
    ui_language: str
    story: bool
    forbidden: list[str]
    status: str
    outcome: dict[str, Any] | None
    verified: bool
    error_reason: str | None
    total_cost: Decimal
    attempts: int
    created_at: datetime.datetime
    started_at: datetime.datetime | None
    finished_at: datetime.datetime | None


def get_draft(conn: psycopg.Connection, draft_id: int) -> StoredDraft | None:
    """The draft by id, whoever asked for it: the caller checks ownership."""
    with conn.cursor(row_factory=psycopg.rows.class_row(StoredDraft)) as cur:
        cur.execute(
            """
            SELECT id, teacher_id, topic, language, ui_language, story, forbidden,
                   status, outcome, verified, error_reason, total_cost, attempts,
                   created_at,
                   started_at, finished_at
            FROM assignment_drafts
            WHERE id = %s
            """,
            (draft_id,),
        )
        return cur.fetchone()
