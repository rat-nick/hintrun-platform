"""Build the sandbox image of every configured language (`make sandbox-image`).

One image per image name in config.toml (D55), built once even when several profiles
share it (c and cpp), from sandbox/<language>.Dockerfile of the first profile naming it,
at the repository root, because each image copies src/hintrun/runner.py (and the flask
image src/hintrun/flask_harness.py). Each image is labelled with the sha256 of both,
which the worker compares with its own (D53, sandbox.runner_sha256). Cheap to run
every time: Docker's cache rebuilds nothing when nothing changed.
"""

import subprocess
import sys
from pathlib import Path

from hintrun.config import LanguageProfile, load_settings
from hintrun.sandbox import RUNNER_HASH_LABEL, runner_sha256

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE_DIR = REPO_ROOT / "sandbox"
# What the images copy, hashed from this tree, not from wherever `hintrun` was imported.
PACKAGE_DIR = REPO_ROOT / "src" / "hintrun"


def dockerfile_for(language: str) -> Path:
    return DOCKERFILE_DIR / f"{language}.Dockerfile"


def images_to_build(languages: dict[str, LanguageProfile]) -> dict[str, str]:
    """Each image the profiles name, once, with the language whose Dockerfile builds
    it: the first profile that names it (in config order)."""
    built_by: dict[str, str] = {}
    for language, profile in languages.items():
        built_by.setdefault(profile.image, language)
    return built_by


def build_command(language: str, image: str, sandbox_sha256: str) -> list[str]:
    return [
        "docker",
        "build",
        "--file",
        str(dockerfile_for(language)),
        "--tag",
        image,
        "--label",
        f"{RUNNER_HASH_LABEL}={sandbox_sha256}",
        str(REPO_ROOT),
    ]


def main() -> int:
    # As the worker does: HINTRUN_CONFIG, else config.toml in the current directory
    # (make runs at the repository root). Environment overrides apply too.
    settings = load_settings()
    sandbox_sha256 = runner_sha256(PACKAGE_DIR)
    images = images_to_build(settings.languages)
    missing = [
        language
        for language in images.values()
        if not dockerfile_for(language).is_file()
    ]
    if missing:
        for language in missing:
            print(
                f"No Dockerfile for language {language!r}: "
                f"expected {dockerfile_for(language)}",
                file=sys.stderr,
            )
        return 1
    for image, language in images.items():
        print(f"Building {image} ({dockerfile_for(language).name})", flush=True)
        # S603/S607: fixed arguments plus names from our own config.toml.
        built = subprocess.run(  # noqa: S603
            build_command(language, image, sandbox_sha256),
            check=False,
        )
        if built.returncode != 0:
            return built.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
