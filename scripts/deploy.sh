#!/usr/bin/env bash
#
# Safe update. Works with either deployment mode and picks the right one
# automatically, so the GitHub Actions deploy job is identical for both.
#
#   ./scripts/deploy.sh
#
# Whatever the mode, a failed build or a bad configuration leaves the running
# service untouched — a broken commit must never take the monitoring offline.
#
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
SERVICE="thesis-watcher"
UNIT="/etc/systemd/system/${SERVICE}.service"

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m !!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m xx\033[0m %s\n' "$*" >&2; exit 1; }

# --- which mode is this machine running? -----------------------------------
if [ -f "$UNIT" ]; then
  MODE="native"
elif docker compose version >/dev/null 2>&1; then
  MODE="docker"; DC="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  MODE="docker"; DC="docker-compose"
else
  die "Neither the systemd unit nor docker compose was found. Run
     ./scripts/install-native.sh   (light: systemd + venv, ~200 MB)
   or
     ./scripts/vps-setup.sh        (Docker, ~1 GB)"
fi
log "Deployment mode: $MODE"

[ -f .env ] || die ".env is missing. Run: cp .env.example .env && nano .env"

# --- 1. back up before changing anything -----------------------------------
if [ -f data/thesis_watcher.db ]; then
  log "Backing up the database"
  ./scripts/backup.sh >/dev/null || warn "backup failed, continuing anyway"
fi

# --- 2. update the source ---------------------------------------------------
if [ -d .git ]; then
  log "Pulling latest changes (fast-forward only)"
  BEFORE="$(git rev-parse HEAD)"
  git pull --ff-only || die "git pull failed. Resolve local changes first (git status)."
  AFTER="$(git rev-parse HEAD)"
  if [ "$BEFORE" = "$AFTER" ]; then
    log "Already up to date (continuing, so config changes still take effect)"
  else
    log "Updated ${BEFORE:0:8} -> ${AFTER:0:8}"
  fi
else
  warn "Not a git repository — skipping pull"
fi

# --- 3. rebuild / reinstall, validate, then swap ---------------------------
if [ "$MODE" = "docker" ]; then
  log "Building image"
  $DC build || die "Build failed. The running container was NOT touched."

  log "Validating configuration inside the new image"
  $DC run --rm --no-deps thesis-watcher python -m app.main --check-config \
    || die "Config check failed in the new image. Running container untouched."

  log "Starting the updated container"
  $DC up -d
  $DC ps
  $DC logs --tail 30
  log "Deploy complete. Follow logs with: $DC logs -f"

else
  # Dependencies may have changed; installing into the existing venv is
  # incremental and cheap when they have not.
  log "Syncing dependencies"
  ./.venv/bin/python -m pip install --quiet --no-cache-dir -r requirements.txt \
    || die "Dependency install failed. The running service was NOT touched."

  log "Validating configuration"
  ./.venv/bin/python -m app.main --check-config \
    || die "Config check failed. The running service was NOT touched."

  # Only now is it safe to interrupt the service.
  if [ -f deploy/thesis-watcher.service ]; then
    sed -e "s|__USER__|$(id -un)|g" -e "s|__GROUP__|$(id -gn)|g" \
        -e "s|__ROOT__|${ROOT}|g" deploy/thesis-watcher.service > /tmp/tw.service
    if ! sudo cmp -s /tmp/tw.service "$UNIT"; then
      log "Unit file changed — reinstalling"
      sudo cp /tmp/tw.service "$UNIT"
      sudo systemctl daemon-reload
    fi
    rm -f /tmp/tw.service
  fi

  log "Restarting the service"
  sudo systemctl restart "$SERVICE"
  sleep 5
  sudo systemctl --no-pager --lines=15 status "$SERVICE" \
    || die "Service did not come back up. Check: journalctl -u $SERVICE -n 50"
  log "Deploy complete. Follow logs with: journalctl -u $SERVICE -f"
fi
