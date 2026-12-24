"""Reads .env for the tests, the way the Makefile's other targets do with the shell."""

import os
from pathlib import Path


def parse_env(text: str) -> dict[str, str]:
    """NAME=value lines, as the shell reads them, without $VAR and backslashes.

    Comments, also after an unquoted value, and blank lines are skipped; outer quotes
    are removed.
    """
    values = {}
    for raw_line in text.splitlines():
        line = raw_line.strip().removeprefix("export ")
        name, separator, value = line.partition("=")
        if not separator or name.startswith("#"):
            continue
        values[name.strip()] = _unquote(value.strip())
    return values


def _unquote(value: str) -> str:
    for quote in ("'", '"'):
        if len(value) >= 2 and value.startswith(quote) and value.endswith(quote):
            return value[1:-1]
    return value.split(" #", 1)[0].rstrip()


def load_env_file(path: Path) -> None:
    """Put the file's values into os.environ. No file: nothing to load (CI).

    The file wins over the environment, as it did when the Makefile sourced it: a
    variable left over from another worktree's shell must not pick the database a run
    drops.
    """
    if path.is_file():
        os.environ.update(parse_env(path.read_text()))
