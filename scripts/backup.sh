#!/usr/bin/env bash
#
# Timestamped local backup of the database and the two config files.
#
#   ./scripts/backup.sh              -> backups/thesis-watcher-YYYYmmdd-HHMMSS.tar.gz
#   ./scripts/backup.sh /mnt/backup  -> writes there instead
#
# .env is deliberately NOT included: backups get copied around, and secrets
# should not travel with them.
#
set -euo pipefail

cd "$(dirname "$0")/.."

BACKUP_DIR="${1:-backups}"
KEEP="${BACKUP_KEEP:-30}"
STAMP="$(date +%Y%m%d-%H%M%S)"
NAME="thesis-watcher-${STAMP}"
STAGING="$(mktemp -d)"
trap 'rm -rf "$STAGING"' EXIT

mkdir -p "$BACKUP_DIR" "$STAGING/$NAME"

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }

# --- database ---------------------------------------------------------------
# sqlite3's .backup takes a consistent snapshot of a live database. Without the
# CLI, fall back to copying the file plus its WAL sidecars.
if [ -f data/thesis_watcher.db ]; then
  if command -v sqlite3 >/dev/null 2>&1; then
    log "Snapshotting the database with sqlite3 .backup"
    sqlite3 data/thesis_watcher.db ".backup '$STAGING/$NAME/thesis_watcher.db'"
  else
    log "sqlite3 not found — copying database files directly"
    cp data/thesis_watcher.db "$STAGING/$NAME/"
    for sidecar in data/thesis_watcher.db-wal data/thesis_watcher.db-shm; do
      [ -f "$sidecar" ] && cp "$sidecar" "$STAGING/$NAME/"
    done
  fi
else
  log "No database yet — backing up configuration only"
fi

# --- configuration ----------------------------------------------------------
mkdir -p "$STAGING/$NAME/config"
cp config/thesis.yaml config/config.yaml "$STAGING/$NAME/config/"

cat > "$STAGING/$NAME/MANIFEST.txt" <<EOF
thesis-watcher backup
created : $(date -Iseconds)
host    : $(hostname)
git     : $(git rev-parse --short HEAD 2>/dev/null || echo "not a git checkout")
contents: thesis_watcher.db, config/thesis.yaml, config/config.yaml
note    : .env is intentionally excluded (contains secrets)
EOF

ARCHIVE="$BACKUP_DIR/$NAME.tar.gz"
tar -czf "$ARCHIVE" -C "$STAGING" "$NAME"
log "Wrote $ARCHIVE ($(du -h "$ARCHIVE" | cut -f1))"

# --- retention --------------------------------------------------------------
COUNT="$(find "$BACKUP_DIR" -maxdepth 1 -name 'thesis-watcher-*.tar.gz' | wc -l)"
if [ "$COUNT" -gt "$KEEP" ]; then
  log "Pruning old backups (keeping $KEEP of $COUNT)"
  find "$BACKUP_DIR" -maxdepth 1 -name 'thesis-watcher-*.tar.gz' -print0 \
    | sort -z | head -z -n "$((COUNT - KEEP))" | xargs -0 rm -f
fi

echo "$ARCHIVE"
