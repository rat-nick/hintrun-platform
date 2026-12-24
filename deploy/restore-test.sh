#!/usr/bin/env bash
# Proves a backup can be restored (NFR-5): loads it into a scratch database next to the
# real one, counts rows, and drops the scratch database. Never touches the live data.
#   deploy/restore-test.sh                 newest backup
#   deploy/restore-test.sh path/to/x.dump  a specific one
# Run it after the first backup, and again after any change to the backup script.
set -euo pipefail
cd "$(dirname "$0")/.."

env_value() {
  # `|| true`: an absent key is an empty value, not a failure of the script.
  { grep -E "^$1=" .env || true; } | head -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'
}
DB_USER="$(env_value POSTGRES_USER)"; DB_USER="${DB_USER:-hintrun}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/hintrun}"
SCRATCH="hintrun_restore_check"

dump="${1:-$(ls -1t "$BACKUP_DIR"/hintrun-*.dump 2>/dev/null | head -n1)}"
: "${dump:?no backup found in $BACKUP_DIR}"
echo "restoring $dump into $SCRATCH"

psql_scratch() { docker compose exec -T postgres psql -U "$DB_USER" -d "$SCRATCH" -v ON_ERROR_STOP=1 -tA "$@"; }
psql_admin() { docker compose exec -T postgres psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 "$@"; }

# Dropped on every exit, so a failed check does not leave a copy of student data behind.
trap 'psql_admin -c "DROP DATABASE IF EXISTS $SCRATCH" >/dev/null' EXIT
psql_admin -c "DROP DATABASE IF EXISTS $SCRATCH" >/dev/null
psql_admin -c "CREATE DATABASE $SCRATCH" >/dev/null

docker compose exec -T postgres pg_restore -U "$DB_USER" -d "$SCRATCH" --no-owner --exit-on-error <"$dump"

for table in teachers classes students assignments submissions test_results hints; do
  echo "$table: $(psql_scratch -c "SELECT count(*) FROM $table")"
done
# A restore that produced empty tables is not a restore. Every deployment has an admin.
if [ "$(psql_scratch -c 'SELECT count(*) FROM teachers')" -lt 1 ]; then
  echo "FAILED: the restored database has no teachers" >&2
  exit 1
fi
echo "restore test ok"
