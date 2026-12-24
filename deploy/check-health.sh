#!/usr/bin/env bash
# Alerts (NFR-6), started every few minutes by hintrun-check.timer.
# Checks: the worker runs, the oldest waiting submission is not too old, the site answers.
# Sends a message only when the state changes (broken, and later recovered), so a long
# outage is one message and not one every five minutes.
#
# Where the message goes: ALERT_WEBHOOK_URL in .env, e.g. an ntfy.sh topic URL. The text
# is fixed wording plus numbers: no names, no code. Without a URL it only prints, which
# shows up in `journalctl -u hintrun-check`.
set -uo pipefail
cd "$(dirname "$0")/.."

env_value() {
  # `|| true`: an absent key is an empty value, not a failure of the script.
  { grep -E "^$1=" .env || true; } | head -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'
}
DB_USER="$(env_value POSTGRES_USER)"; DB_USER="${DB_USER:-hintrun}"
DB_NAME="$(env_value POSTGRES_DB)"; DB_NAME="${DB_NAME:-hintrun}"
DOMAIN="$(env_value DOMAIN)"
WEBHOOK="$(env_value ALERT_WEBHOOK_URL)"
# A submission waiting longer than this means the worker is stuck or too slow (NFR-1: 10 s).
MAX_QUEUE_AGE_S="${MAX_QUEUE_AGE_S:-120}"
STATE_FILE="${STATE_FILE:-/var/lib/hintrun/alert-state}"

problems=()

if ! systemctl is-active --quiet hintrun-worker; then
  problems+=("worker is not running")
fi

oldest_s="$(docker compose exec -T postgres psql -U "$DB_USER" -d "$DB_NAME" -tA -c \
  "SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(created_at)), 0)::int FROM submissions WHERE status = 'queued'" 2>/dev/null)"
if [ -z "$oldest_s" ]; then
  problems+=("database is not answering")
elif [ "$oldest_s" -gt "$MAX_QUEUE_AGE_S" ]; then
  problems+=("oldest queued submission has waited ${oldest_s}s")
fi

if [ -n "$DOMAIN" ] && ! curl -fsS --max-time 10 -o /dev/null "https://$DOMAIN/login"; then
  problems+=("site does not answer")
fi

if [ ${#problems[@]} -eq 0 ]; then
  message="hintrun OK"
else
  message="hintrun PROBLEM: $(IFS=';'; echo "${problems[*]}")"
fi

mkdir -p "$(dirname "$STATE_FILE")"
previous="$(cat "$STATE_FILE" 2>/dev/null || echo "hintrun OK")"
echo "$message"
if [ "$message" != "$previous" ]; then
  echo "$message" >"$STATE_FILE"
  if [ -n "$WEBHOOK" ]; then
    curl -fsS --max-time 10 -d "$message" "$WEBHOOK" >/dev/null || echo "could not send the alert" >&2
  fi
fi

# A failing exit makes the problem visible in `systemctl --failed` as well.
[ ${#problems[@]} -eq 0 ]
