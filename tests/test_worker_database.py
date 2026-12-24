"""The per-worker test database that `make check` gives each pytest-xdist worker.

A wrong name here could drop a database that matters, so the derivation and the guards
are tested on their own, without creating anything in Postgres.
"""

from pathlib import Path

import pytest
from conftest import TIMING_GROUP, TIMING_SENSITIVE_MODULES
from fresh_db import (
    MAX_IDENTIFIER_BYTES,
    fresh_database,
    require_test_db_name,
    worker_database_url,
)

BASE = "postgresql://u:p@localhost:5432/hintrun_ticket_033_x_test"


def test_a_worker_gets_its_id_inside_the_name_and_keeps_the_suffix() -> None:
    url = worker_database_url(BASE, "gw3")

    assert require_test_db_name(url) == "hintrun_ticket_033_x_gw3_test"


def test_a_serial_run_keeps_the_plain_name() -> None:
    assert worker_database_url(BASE, None) == BASE


def test_workers_get_different_databases() -> None:
    names = {
        require_test_db_name(worker_database_url(BASE, f"gw{n}")) for n in range(12)
    }

    assert len(names) == 12


@pytest.mark.parametrize("stem_length", [20, 40, 46, 50])
@pytest.mark.parametrize("worker", ["gw0", "gw11", "gw123"])
def test_a_long_name_is_cut_to_fit_and_stays_different(
    stem_length: int, worker: str
) -> None:
    url = f"postgresql://u:p@localhost/hintrun_{'x' * stem_length}_test"

    name = require_test_db_name(worker_database_url(url, worker))

    assert len(name.encode()) <= MAX_IDENTIFIER_BYTES
    assert name.endswith(f"{worker}_test")
    assert name != require_test_db_name(url)


def test_two_long_names_that_differ_late_stay_different() -> None:
    first = f"postgresql://u:p@localhost/hintrun_{'x' * 46}a_test"
    second = f"postgresql://u:p@localhost/hintrun_{'x' * 46}b_test"

    assert worker_database_url(first, "gw1") != worker_database_url(second, "gw1")


@pytest.mark.parametrize("worker", ["", "master", "gw", "gw1; DROP", "../gw1", "GW1"])
def test_an_unexpected_worker_id_is_refused(worker: str) -> None:
    with pytest.raises(RuntimeError, match="worker id"):
        worker_database_url(BASE, worker)


def test_a_url_that_is_not_a_test_database_is_refused_for_a_worker() -> None:
    with pytest.raises(RuntimeError, match="_test"):
        worker_database_url("postgresql://u:p@localhost/hintrun_dev", "gw0")


def test_the_dev_database_is_never_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    # Even a name that ends in _test is refused when DATABASE_URL points at it.
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/hintrun_x_gw0_test")
    url = worker_database_url("postgresql://u:p@localhost/hintrun_x_test", "gw0")

    with pytest.raises(RuntimeError, match="DATABASE_URL"), fresh_database(url, print):
        pytest.fail("the database must not be touched")


def test_the_timing_group_names_modules_that_exist() -> None:
    tests = Path(__file__).parent

    assert TIMING_GROUP == "timing"
    for module in TIMING_SENSITIVE_MODULES:
        assert (tests / module).is_file(), module


def test_every_timing_sensitive_test_collected_carries_the_group(
    request: pytest.FixtureRequest,
) -> None:
    # Without the marker `--dist loadgroup` would spread these across workers again and
    # every test would still pass, so the grouping is checked on the collected items.
    items = [
        item
        for item in request.session.items
        if item.path.name in TIMING_SENSITIVE_MODULES
    ]

    for item in items:
        group = item.get_closest_marker("xdist_group")
        assert group is not None, item.nodeid
        assert group.args == (TIMING_GROUP,), item.nodeid
