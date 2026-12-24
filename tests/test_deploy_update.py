"""deploy/update.sh with every external command stubbed on PATH (it is never run for real)."""

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "update.sh"

# Logs every call. `sudo` logs itself with its full arguments, then runs the rest.
# `exec` of the script itself (the --skip-pull phase) is a real bash run of update.sh.
STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$STUB_CALLS"
name="$(basename "$0")"
if [ "$name" = "sudo" ]; then
  if [ "$1" = "-u" ]; then shift 2; fi
  exec "$@"
fi
if [ "$name" = "id" ]; then echo "${STUB_UID:-0}"; exit 0; fi
key="$name $1"
if [ "$key" = "${STUB_FAIL:-}" ]; then exit 1; fi
if [ "$key" = "git rev-parse" ]; then echo abc123def456; fi
if [ "$key" = "git log" ]; then echo "Fix the thing"; fi
if [ "$key" = "systemctl show" ]; then
  n="$(grep -c '^systemctl show' "$STUB_CALLS")"
  if [ "${STUB_NR_BUMP:-}" = "1" ]; then echo $((n - 1)); else echo 0; fi
fi
exit 0
"""

STEPS = [
    "sudo -u hintrun git pull",
    "sudo -u hintrun uv sync --locked --no-dev",
    "sudo -u hintrun docker compose --profile prod up -d --build",
    "sudo -u hintrun make sandbox-image",
    "sudo systemctl restart hintrun-worker",
    "sudo systemctl show -p NRestarts --value hintrun-worker",
    "sudo systemctl is-active --quiet hintrun-worker",
    "sudo systemctl show -p NRestarts --value hintrun-worker",
]
NOISE = ("sudo -u hintrun git rev-parse", "sudo -u hintrun git log")


def run_update(
    tmp_path: Path,
    fail: str = "",
    cwd: Path | None = None,
    script: str | None = None,
    **extra: str,
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("sudo", "git", "uv", "docker", "make", "systemctl", "sleep", "id"):
        stub = bin_dir / name
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    calls = tmp_path / "calls.txt"
    log = tmp_path / "logs" / "deploy.log"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STUB_CALLS": str(calls),
        "STUB_FAIL": fail,
        "DEPLOY_LOG": str(log),
        "WORKER_WAIT": "0",
        **extra,
    }
    result = subprocess.run(
        ["bash", script or str(SCRIPT)],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = calls.read_text().splitlines() if calls.exists() else []
    return result, lines, log


def sudo_lines(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("sudo ") and not c.startswith(NOISE)]


def test_steps_run_in_order_with_the_runbook_users_and_log_ok(tmp_path: Path) -> None:
    result, calls, log = run_update(tmp_path)
    assert result.returncode == 0, result.stderr
    assert sudo_lines(calls) == STEPS
    (line,) = log.read_text().splitlines()
    timestamp, commit, rest = line.split(" ", 2)
    assert timestamp.endswith("Z") and "T" in timestamp
    assert commit == "abc123def456"
    assert rest == "Fix the thing ok"


def test_each_failing_step_stops_the_script_and_logs_failed_with_the_step(
    tmp_path: Path,
) -> None:
    cases = [
        ("uv sync", "uv-sync", 1),
        ("docker compose", "compose-up", 2),
        ("make sandbox-image", "sandbox-image", 3),
        ("systemctl restart", "worker-restart", 4),
        ("systemctl is-active", "worker-check", 6),
    ]
    for index, (failing, step, position) in enumerate(cases):
        case = tmp_path / str(index)
        case.mkdir()
        result, calls, log = run_update(case, fail=failing)
        assert result.returncode != 0, failing
        (line,) = log.read_text().splitlines()
        assert line.endswith(f"Fix the thing FAILED:{step}"), line
        # Nothing after the failing step ran (the NRestarts read after restart is part of it).
        executed = sudo_lines(calls)
        assert executed == STEPS[: position + 1] or (
            failing == "systemctl restart" and executed == STEPS[:5]
        ), (failing, executed)


def test_failed_pull_deploys_nothing_and_logs_nothing(tmp_path: Path) -> None:
    result, calls, log = run_update(tmp_path, fail="git pull")
    assert result.returncode != 0
    assert not log.exists()
    assert sudo_lines(calls) == STEPS[:1]


def test_restart_counter_change_fails_the_worker_check(tmp_path: Path) -> None:
    result, _, log = run_update(tmp_path, STUB_NR_BUMP="1")
    assert result.returncode != 0
    assert "NRestarts" in result.stderr
    assert log.read_text().rstrip().endswith("FAILED:worker-check")


def test_non_root_is_refused_before_any_step(tmp_path: Path) -> None:
    result, calls, log = run_update(tmp_path, STUB_UID="1000")
    assert result.returncode != 0
    assert "root" in result.stderr
    assert sudo_lines(calls) == []
    assert not log.exists()


def test_script_pulls_then_reruns_itself_with_skip_pull(tmp_path: Path) -> None:
    # Phase 2 (--skip-pull) must not pull again; phase 1 pulls exactly once.
    _, calls, _ = run_update(tmp_path)
    assert [c for c in calls if c.startswith("git pull")] == ["git pull"]
    result, calls2, _ = run_update_skip_pull(tmp_path / "skip")
    assert result.returncode == 0, result.stderr
    assert sudo_lines(calls2) == STEPS[1:]


def run_update_skip_pull(
    tmp_path: Path,
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    tmp_path.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("sudo", "git", "uv", "docker", "make", "systemctl", "sleep", "id"):
        stub = bin_dir / name
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    calls = tmp_path / "calls.txt"
    log = tmp_path / "deploy.log"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STUB_CALLS": str(calls),
        "DEPLOY_LOG": str(log),
        "WORKER_WAIT": "0",
    }
    result = subprocess.run(
        ["bash", str(SCRIPT), "--skip-pull"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, calls.read_text().splitlines(), log


def test_started_from_inside_deploy_it_still_finds_itself_after_the_pull(
    tmp_path: Path,
) -> None:
    # Review fix: the exec after the pull used $0 after a cd, so `./update.sh` started
    # from deploy/ exec'd a path that did not exist.
    result, calls, log = run_update(tmp_path, cwd=SCRIPT.parent, script="./update.sh")

    assert result.returncode == 0, result.stderr
    assert sudo_lines(calls) == STEPS
    assert log.read_text().endswith(" ok\n")
