#!/usr/bin/env bash
# One-command deploy: the "Update" steps of docs/deployment.md, one line per run in the deploy log.
# Run on the server as: cd /opt/hintrun && sudo deploy/update.sh
# Overrides must go through sudo: sudo DEPLOY_LOG=/x WORKER_WAIT=20 deploy/update.sh
# Go-live dates for the evaluation come from the log (default /var/lib/hintrun/deploy.log).
set -euo pipefail
# Absolute before the cd: the exec below must find this file from any starting directory.
SCRIPT="$(realpath "$0")"
cd "$(dirname "$SCRIPT")/.."

if [ "$(id -u)" -ne 0 ]; then
  echo "update.sh must run as root: sudo deploy/update.sh" >&2
  exit 1
fi

DEPLOY_LOG="${DEPLOY_LOG:-/var/lib/hintrun/deploy.log}"
# Must be longer than RestartSec=5 of the worker unit, or a crash loop can look healthy.
WORKER_WAIT="${WORKER_WAIT:-12}"

# Phase 1: pull, then start the pulled copy of this script. After `git pull` the running
# bash would still follow the OLD file, so a commit that changes update.sh would be
# deployed with the old procedure. Nothing is deployed yet, so a failed pull logs nothing.
if [ "${1:-}" != "--skip-pull" ]; then
  sudo -u hintrun git pull
  exec "$SCRIPT" --skip-pull
fi

# Phase 2: the steps. The trap writes the log line on success and on failure, because after
# `compose up` the new web app and migrations are live even if a later step fails.
STEP="start"

write_log_line() {
  local result="$1" commit subject
  commit="$(sudo -u hintrun git rev-parse HEAD 2>/dev/null || echo unknown)"
  subject="$(sudo -u hintrun git log -1 --format=%s 2>/dev/null || echo unknown)"
  mkdir -p "$(dirname "$DEPLOY_LOG")"
  printf '%s %s %s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$commit" "$subject" "$result" >>"$DEPLOY_LOG"
}

on_exit() {
  local status=$?
  trap - EXIT
  if [ "$status" -eq 0 ]; then
    write_log_line ok
    echo "deploy ok"
  else
    write_log_line "FAILED:$STEP"
    echo "deploy FAILED at step: $STEP" >&2
  fi
  exit "$status"
}
trap on_exit EXIT

STEP="uv-sync"
sudo -u hintrun uv sync --locked --no-dev

STEP="compose-up"
sudo -u hintrun docker compose --profile prod up -d --build   # migrations run first

# The images come last on purpose (D53): a new image makes the running worker exit,
# and systemd must restart it from a finished update. Builds one image per language
# profile in config.toml (D55). Quick when nothing changed.
STEP="sandbox-image"
sudo -u hintrun make sandbox-image

STEP="worker-restart"
sudo systemctl restart hintrun-worker
restarts_before="$(sudo systemctl show -p NRestarts --value hintrun-worker)"

STEP="worker-check"
sleep "$WORKER_WAIT"
sudo systemctl is-active --quiet hintrun-worker
restarts_after="$(sudo systemctl show -p NRestarts --value hintrun-worker)"
if [ "$restarts_after" != "$restarts_before" ]; then
  echo "hintrun-worker restarted again by itself (NRestarts $restarts_before -> $restarts_after)" >&2
  false
fi
