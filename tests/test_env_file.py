import os
from pathlib import Path

import pytest
from env_file import load_env_file, parse_env


def test_values_comments_quotes_and_equals_signs() -> None:
    text = "# A=1\n\nB=two\nexport C='a b'\nD=\"x=y\"\nE=\nF=g  # why\nnot a setting\n"

    assert parse_env(text) == {"B": "two", "C": "a b", "D": "x=y", "E": "", "F": "g"}


def test_the_file_wins_over_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A stale TEST_DATABASE_URL from another worktree must not be the one dropped.
    monkeypatch.setenv("ENV_FILE_TEST", "stale")
    env_file = tmp_path / ".env"
    env_file.write_text("ENV_FILE_TEST=current\n")

    load_env_file(env_file)

    assert os.environ["ENV_FILE_TEST"] == "current"


def test_a_missing_file_is_not_an_error(tmp_path: Path) -> None:
    load_env_file(tmp_path / ".env")
