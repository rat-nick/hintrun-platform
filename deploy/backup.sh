#!/usr/bin/env bash
# Nightly database backup (NFR-5), started by hintrun-backup.timer.
# Writes a compressed pg_dump, checks that it can be read back, keeps the last 14.
# The dump holds student names and password hashes: it is readable by its owner only.
set -euo pipefail
cd "$(dirname "$0")/.."

env_value() {
  # `|| true`: an absent key is an empty value, not a failure of the script.
  { grep -E "^$1=" .env || true; } | head -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'
}
DB_USER="$(env_value POSTGRES_USER)"; DB_USER="${DB_USER:-hintrun}"
DB_NAME="$(env_value POSTGRES_DB)"; DB_NAME="${DB_NAME:-hintrun}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/hintrun}"
KEEP_DAYS="${KEEP_DAYS:-14}"

umask 077
mkdir -p "$BACKUP_DIR"
final="$BACKUP_DIR/hintrun-$(date +%Y%m%d-%H%M%S).dump"
partial="$final.partial"

# A half-written file must never look like a backup, so it gets its name only at the end.
docker compose exec -T postgres pg_dump -U "$DB_USER" -d "$DB_NAME" --format=custom >"$partial"
# --list reads the whole table of contents: a truncated or corrupt dump fails here.
docker compose exec -T postgres pg_restore --list <"$partial" >/dev/null
mv "$partial" "$final"

# The deploy log (go-live dates) lives outside the checkout; keep one copy with the dumps.
DEPLOY_LOG="${DEPLOY_LOG:-/var/lib/hintrun/deploy.log}"
if [ -f "$DEPLOY_LOG" ]; then cp "$DEPLOY_LOG" "$BACKUP_DIR/deploy.log"; fi

find "$BACKUP_DIR" -name 'hintrun-*.dump' -mtime "+$KEEP_DAYS" -delete
echo "backup ok: $final ($(stat -c %s "$final") bytes)"
