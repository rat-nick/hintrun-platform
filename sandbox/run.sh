#!/usr/bin/env bash
set -euo pipefail
SCRIPT="${1:?usage: run.sh <path-to-script> <container-name>}"
FULL="$(realpath "$SCRIPT")"
NAME="${2:?usage: run.sh <path-to-script> <container-name>}"
docker run --rm \
  --network none \
  --memory 256m \
  --memory-swap 256m \
  --cpus 1 \
  --pids-limit 64 \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  -v "$FULL":/sandbox/student.py:ro \
  --name "$NAME" \
  hintrun-sandbox-python /sandbox/student.py
