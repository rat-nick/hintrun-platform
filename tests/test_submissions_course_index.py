"""FR-106 (ticket 137): an index on submissions for the course's Predaje tab, which lists
the submissions to the course's assignments newest first, paged by (created_at, id)."""

import psycopg
from fresh_db import DOWN_MARKER, MIGRATIONS_DIR, read_up_sql

MIGRATION = (
    MIGRATIONS_DIR / "20261219120000_add_submissions_assignment_created_index.sql"
)
INDEX = "idx_submissions_assignment_created_id"


def index_definition(conn: psycopg.Connection) -> str | None:
    row = conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'submissions' "
        "AND indexname = %s",
        (INDEX,),
    ).fetchone()
    return None if row is None else str(row[0])


def test_the_index_orders_by_assignment_then_newest_first(
    conn: psycopg.Connection,
) -> None:
    definition = index_definition(conn)
    assert definition is not None
    assert definition.endswith("USING btree (assignment_id, created_at DESC, id DESC)")


def test_rolling_back_drops_only_the_index_and_reapplying_restores_it(
    conn: psycopg.Connection,
) -> None:
    # Inside the test's transaction, which is rolled back: DDL is transactional.
    conn.execute(MIGRATION.read_text().split(DOWN_MARKER, 1)[1])
    assert index_definition(conn) is None
    assert conn.execute(
        "SELECT 1 FROM pg_indexes WHERE indexname = 'idx_submissions_assignment_id'"
    ).fetchone()
    conn.execute(read_up_sql(MIGRATION))
    assert index_definition(conn) is not None
