"""The guards of scripts/record_demo.py (ticket 071): it drops and recreates its database,
so it must refuse any database that is not its own local demo database."""

import importlib.util
from types import ModuleType

import pytest
from conftest import REPO_CONFIG


def load_script() -> ModuleType:
    path = REPO_CONFIG.parent / "scripts" / "record_demo.py"
    spec = importlib.util.spec_from_file_location("record_demo", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DEV_URL = "postgresql://u:p@localhost:5432/hintrun_ticket_071_demo_video_dev"


def test_the_demo_database_is_the_dev_name_with_demo_instead_of_dev() -> None:
    script = load_script()

    assert script.demo_database_name(DEV_URL) == "hintrun_ticket_071_demo_video_demo"


def test_a_local_database_ending_in_demo_is_accepted() -> None:
    script = load_script()

    assert (
        script.require_demo_database("postgresql://u:p@127.0.0.1/hintrun_x_demo")
        == "hintrun_x_demo"
    )


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@db.example.com/hintrun_x_demo",  # not this machine
        "postgresql:///hintrun_x_demo",  # no host: libpq would read PGHOST
        "postgresql://u:p@localhost/hintrun",  # a production-like name
        "postgresql://u:p@localhost/hintrun_x_dev",  # the dev database
        "postgresql://u:p@localhost/hintrun_x_test",  # the test database
        "postgresql://u:p@localhost/_demo",  # nothing before the suffix
    ],
)
def test_any_other_database_is_refused(url: str) -> None:
    script = load_script()

    with pytest.raises(script.DemoError):
        script.require_demo_database(url)


def test_a_database_that_dev_or_test_points_at_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = load_script()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/hintrun_odd_demo")

    with pytest.raises(script.DemoError):
        script.require_demo_database("postgresql://u:p@localhost/hintrun_odd_demo")


def test_a_demo_database_url_with_a_remote_dev_host_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = load_script()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.example.com/hintrun_dev")

    with pytest.raises(script.DemoError):
        script.demo_database_url()
