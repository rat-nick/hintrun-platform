"""A fresh, migrated test database for one test run, and the lock that makes it safe.

The pytest session and `make e2e` both drop and recreate their database. Two runs on the
same database would drop it under each other (the 022 flake), so a run holds a
Postgres advisory lock for as long as it uses the database, and a second run waits.
"""

import hashlib
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import LiteralString

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

MIGRATIONS_DIR = Path(__file__).parent.parent / "db" / "migrations"
UP_MARKER = "-- migrate:up"
DOWN_MARKER = "-- migrate:down"
# Namespaces the advisory lock key, so it cannot collide with another use of one.
LOCK_PREFIX = "hintrun-test-db:"
MAX_IDENTIFIER_BYTES = 63
TEST_SUFFIX = "_test"
# What pytest-xdist calls its workers ("gw0", "gw1", ...).
WORKER_ID = re.compile(r"gw\d+")
HASH_CHARS = 6


def read_up_sql(migration: Path) -> LiteralString:
    # Same split dbmate does, so the tests run the SQL that production runs.
    text = migration.read_text()
    up_sql = text.split(UP_MARKER, 1)[1].split(DOWN_MARKER, 1)[0]
    # psycopg's type stubs want a literal string to catch injection. This is our own
    # migration file, not user input. mypy treats LiteralString as str, so no cast.
    return up_sql


def require_test_db_name(url: str) -> str:
    """The database name of url, refusing anything that is not a test database."""
    db_name = str(conninfo_to_dict(url).get("dbname", ""))
    if not db_name.endswith(TEST_SUFFIX):
        raise RuntimeError(
            f"Refusing to run: database {db_name!r} does not end with '_test'."
        )
    # Postgres would silently cut a longer name, and the cut one may not end in _test.
    if len(db_name.encode()) > MAX_IDENTIFIER_BYTES:
        raise RuntimeError(f"Refusing to run: database name {db_name!r} is too long.")
    return db_name


def worker_database_url(url: str, worker_id: str | None) -> str:
    """The test database one xdist worker uses: url's name with the worker id inside.

    hintrun_x_test becomes hintrun_x_gw0_test, so it still ends in _test and every
    guard that checks for that keeps working. Without a worker (a serial run) url is
    returned as it is. A name that would pass 63 bytes is cut and given a hash, so
    two long names stay different.
    """
    if worker_id is None:
        return url
    if not WORKER_ID.fullmatch(worker_id):
        raise RuntimeError(f"Refusing to run: unexpected worker id {worker_id!r}.")
    db_name = require_test_db_name(url)
    stem = db_name.removesuffix(TEST_SUFFIX)
    derived = f"{stem}_{worker_id}{TEST_SUFFIX}"
    if len(derived.encode()) > MAX_IDENTIFIER_BYTES:
        digest = hashlib.sha256(db_name.encode()).hexdigest()[:HASH_CHARS]
        # The stem is ASCII (a database name we choose), so characters are bytes here.
        room = MAX_IDENTIFIER_BYTES - len(f"_{digest}_{worker_id}{TEST_SUFFIX}")
        derived = f"{stem[:room].rstrip('_')}_{digest}_{worker_id}{TEST_SUFFIX}"
    return make_conninfo(url, dbname=derived)


def refuse_dev_database(db_name: str) -> None:
    """Never drop the database DATABASE_URL points at: that one holds dev data."""
    dev_url = os.environ.get("DATABASE_URL")
    if dev_url and conninfo_to_dict(dev_url).get("dbname") == db_name:
        raise RuntimeError(
            f"Refusing to run: {db_name!r} is the database DATABASE_URL points at."
        )


def lock_database(
    admin: psycopg.Connection, db_name: str, on_wait: Callable[[str], None]
) -> None:
    """Wait until no other run uses db_name, then hold it until admin closes.

    A session-level advisory lock: Postgres releases it when the connection ends, so a
    run that crashes or is killed never leaves the database locked.
    """
    key = LOCK_PREFIX + db_name
    row = admin.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (key,)).fetchone()
    if row is not None and row[0]:
        return
    on_wait(f"Another test run is using {db_name}; waiting for it to finish...")
    admin.execute("SELECT pg_advisory_lock(hashtext(%s))", (key,))


@contextmanager
def fresh_database(url: str, on_wait: Callable[[str], None]) -> Iterator[str]:
    """Drop and recreate url's database, migrate it, yield url, drop it at the end.

    on_wait gets a message when another run holds the database and this one waits.
    """
    db_name = require_test_db_name(url)
    refuse_dev_database(db_name)
    # DROP/CREATE DATABASE cannot run inside the database being dropped
    # or inside a transaction, hence the maintenance db and autocommit.
    admin_url = make_conninfo(url, dbname="postgres")
    name = sql.Identifier(db_name)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        lock_database(admin, db_name, on_wait)
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(name))

        with psycopg.connect(url) as conn:
            for migration in sorted(MIGRATIONS_DIR.glob("*.sql")):
                conn.execute(read_up_sql(migration))

        try:
            yield url
        finally:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name)
            )
