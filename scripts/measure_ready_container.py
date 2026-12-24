"""How much a ready container saves, and what it costs while it waits (NFR-18, 086).

    uv run python scripts/measure_ready_container.py run_ms --language python
    uv run python scripts/measure_ready_container.py memory

`run_ms` times run_submission for a tiny program with three cases, the way the worker's
`run_ms` counts it: first with a container started per run (as before NFR-18), then
with the container a job thread keeps ready, started a moment before the run.

`memory` starts one ready container of each profile and reports, while they wait, the
container's own memory (`docker stats`) and the host processes behind it: the `docker
run` client and the containerd shim. Resident sizes, so shared pages count in each.

Needs Docker and the sandbox images (`make sandbox-image`). Takes its configuration
like the worker does (config.toml, HINTRUN_* variables); no database.
"""

import argparse
import statistics
import subprocess
import sys
import time
from pathlib import Path

from hintrun.config import Settings, load_settings
from hintrun.runner import CaseInput, RunRequest
from hintrun.sandbox import (
    ContainerKind,
    ReadyContainers,
    StartedContainer,
    run_submission,
    start_container,
)

# Programs that print their input doubled, per profile kind. Enough for a run that is
# almost all container overhead, as the production log shows for 2-4 tiny cases.
PROGRAMS = {
    "python": "print(int(input()) * 2)\n",
    "c": '#include <stdio.h>\nint main(void){int n;scanf("%d",&n);'
    'printf("%d\\n",n*2);return 0;}\n',
}
CASES = 3
# A ready container is started after the previous job; the next job comes later.
GAP_BETWEEN_JOBS_S = 2.0
KB_PER_MB = 1024


def tiny_request(settings: Settings, language: str) -> RunRequest:
    profile = settings.languages[language]
    return RunRequest(
        code=PROGRAMS[language],
        time_limit_ms=1000,
        memory_limit_mb=64,
        output_limit_kb=settings.sandbox.output_limit_kb,
        cases=[CaseInput(name=f"case{i}", input=f"{i}\n") for i in range(CASES)],
        program=profile.program(),
    )


def timed_ms(
    settings: Settings,
    image: str,
    request: RunRequest,
    ready: ReadyContainers | None = None,
) -> int:
    started = time.monotonic()
    run_submission(settings.sandbox, image, request, ready=ready)
    return round((time.monotonic() - started) * 1000)


def measure_run_ms(settings: Settings, language: str, runs: int) -> None:
    image = settings.languages[language].image
    request = tiny_request(settings, language)
    cold = [timed_ms(settings, image, request) for _ in range(runs)]

    ready = ReadyContainers(settings.sandbox)
    warm: list[int] = []
    try:
        timed_ms(settings, image, request, ready=ready)  # the thread's first job
        for _ in range(runs):
            ready.prepare()
            time.sleep(GAP_BETWEEN_JOBS_S)
            warm.append(timed_ms(settings, image, request, ready=ready))
    finally:
        ready.close()

    print(f"{language}, {CASES} tiny cases, {runs} runs each")
    print(f"  started per run: median {statistics.median(cold)} ms {cold}")
    print(f"  ready container: median {statistics.median(warm)} ms {warm}")


def rss_mb(pid: int) -> int | None:
    try:
        status = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return None
    for line in status.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) // KB_PER_MB
    return None


def docker_output(*args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()


def shim_pid(container_id: str) -> int | None:
    found = subprocess.run(  # noqa: S603
        ["pgrep", "-f", f"containerd-shim.*{container_id}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    return int(found[0]) if found else None


def measure_memory(settings: Settings) -> None:
    # The containers a job thread keeps ready: the same `docker run`, waiting.
    started: dict[str, StartedContainer] = {}
    try:
        for language, profile in settings.languages.items():
            kind = ContainerKind.for_program(profile.image, profile.program())
            started[language] = start_container(settings.sandbox, kind)
        time.sleep(GAP_BETWEEN_JOBS_S * 2)
        for language, container in started.items():
            used = docker_output(
                "stats", "--no-stream", "--format", "{{.MemUsage}}", container.name
            )
            container_id = docker_output(
                "inspect", "--format", "{{.Id}}", container.name
            )
            shim = shim_pid(container_id)
            print(
                f"{language}: container {used.split(' / ')[0]}, "
                f"docker client {rss_mb(container.process.pid)} MB, "
                f"shim {rss_mb(shim) if shim else '?'} MB"
            )
    finally:
        for container in started.values():
            docker_output("rm", "--force", container.name)
            container.process.communicate()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="what", required=True)
    run_ms = sub.add_parser("run_ms")
    run_ms.add_argument("--language", default="python", choices=sorted(PROGRAMS))
    run_ms.add_argument("--runs", type=int, default=10)
    sub.add_parser("memory")
    args = parser.parse_args()

    settings = load_settings()
    if args.what == "run_ms":
        measure_run_ms(settings, args.language, args.runs)
    else:
        measure_memory(settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
