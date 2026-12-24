"""The Python language profile as the runner and sandbox tests need it (D55)."""

import sys
from pathlib import Path

from hintrun.config import load_settings
from hintrun.runner import Program

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"

# The committed profile: what runs in the real image.
PYTHON_PROFILE = load_settings(REPO_CONFIG).languages["python"]
PYTHON_IMAGE = PYTHON_PROFILE.image
PYTHON_PROGRAM = PYTHON_PROFILE.program()

# The same profile for the runner run directly on the host, with this interpreter:
# the image's `python3` is the image's Python, the host's may be another one.
HOST_PYTHON_PROGRAM = Program(
    source_file=PYTHON_PROFILE.source_file,
    run_command=[sys.executable, "{source}"],
    baseline_command=[sys.executable, *PYTHON_PROFILE.baseline_command[1:]],
    build_command=None,
    build_time_limit_ms=None,
)
