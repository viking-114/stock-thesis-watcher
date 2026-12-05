#!/usr/bin/env bash
#
# Native install — systemd + venv, no Docker.
#
#   ./scripts/install-native.sh
#
# Use this instead of vps-setup.sh on a small VPS. It needs roughly 200 MB of
# disk against the ~1 GB the Docker path wants, and there is no build step, so
# no transient space or memory spike either.
#
# Idempotent: safe to re-run after a pull, which is exactly what deploy.sh does.
#
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
SERVICE="thesis-watcher"
UNIT="/etc/systemd/system/${SERVICE}.service"
MIN_PY_MINOR=10

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m !!\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[1;32m  ✓\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m xx\033[0m %s\n' "$*" >&2; exit 1; }

# --- 0. Enough disk? -------------------------------------------------------
AVAIL_MB="$(df -Pm "$ROOT" | awk 'NR==2 {print $4}')"
if [ "${AVAIL_MB:-0}" -lt 400 ]; then
  warn "Only ${AVAIL_MB} MB free. The virtualenv needs about 200 MB and pip"
  warn "needs room to unpack on top of that. Free some space first:"
  warn "  sudo apt-get clean && sudo apt-get autoremove --purge -y"
  warn "  sudo journalctl --vacuum-size=50M"
  [ "${FORCE:-0}" = "1" ] || die "aborting (set FORCE=1 to continue anyway)"
fi
ok "${AVAIL_MB} MB free on $(df -Ph "$ROOT" | awk 'NR==2 {print $6}')"

# --- 1. Python -------------------------------------------------------------
PY=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  command -v "$candidate" >/dev/null 2>&1 || continue
  minor="$("$candidate" -c 'import sys; print(sys.version_info.minor)' 2>/dev/null || echo 0)"
  major="$("$candidate" -c 'import sys; print(sys.version_info.major)' 2>/dev/null || echo 0)"
  if [ "$major" = "3" ] && [ "$minor" -ge "$MIN_PY_MINOR" ]; then
    PY="$candidate"
    break
  fi
done
[ -n "$PY" ] || die "Python 3.${MIN_PY_MINOR}+ not found. Install it, then re-run."
ok "Using $("$PY" --version) at $(command -v "$PY")"

# --- 2. System packages ----------------------------------------------------
NEEDED=""
"$PY" -c 'import venv' 2>/dev/null || NEEDED="$NEEDED ${PY}-venv"
command -v git >/dev/null 2>&1 || NEEDED="$NEEDED git"
command -v sqlite3 >/dev/null 2>&1 || NEEDED="$NEEDED sqlite3"
if [ -n "$NEEDED" ]; then
  log "Installing:$NEEDED"
  sudo apt-get update -qq
  # shellcheck disable=SC2086
  sudo apt-get install -y -qq --no-install-recommends $NEEDED
fi
ok "System packages present"

# --- 3. Virtualenv ---------------------------------------------------------
if [ ! -x .venv/bin/python ]; then
  log "Creating the virtualenv"
  "$PY" -m venv .venv
fi
log "Installing dependencies (no build step, wheels only where possible)"
./.venv/bin/python -m pip install --quiet --upgrade pip
./.venv/bin/python -m pip install --quiet --no-cache-dir -r requirements.txt
ok "Dependencies installed ($(du -sh .venv | cut -f1) in .venv)"

# --- 4. Directories, .env, permissions -------------------------------------
mkdir -p data logs
chmod +x scripts/*.sh
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  warn ".env created from the template — fill it in before starting the service"
  NEEDS_ENV=1
else
  chmod 600 .env
  ok ".env present (permissions 600)"
  NEEDS_ENV=0
fi

# The container path in the template is wrong for a native install; an empty
# value makes config.py fall back to data/thesis_watcher.db under the checkout.
if grep -q '^DATABASE_PATH=/app/data' .env 2>/dev/null; then
  sed -i 's|^DATABASE_PATH=/app/data.*|DATABASE_PATH=|' .env
  ok "DATABASE_PATH reset for a native install (uses ./data/)"
fi

# --- 5. Validate before installing the unit --------------------------------
log "Validating configuration"
if ! ./.venv/bin/python -m app.main --check-config; then
  die "Configuration is invalid — fix it before installing the service"
fi

# --- 6. systemd unit -------------------------------------------------------
log "Installing the systemd unit"
sed -e "s|__USER__|$(id -un)|g" \
    -e "s|__GROUP__|$(id -gn)|g" \
    -e "s|__ROOT__|${ROOT}|g" \
    deploy/thesis-watcher.service | sudo tee "$UNIT" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE" >/dev/null
ok "Service installed and enabled at boot"

# --- 7. cron: backup and health probe --------------------------------------
CRON_BACKUP="0 3 * * * cd $ROOT && ./scripts/backup.sh >> /tmp/tw-backup.log 2>&1"
CRON_HEALTH="*/10 * * * * cd $ROOT && ./scripts/healthcheck.sh >> /tmp/tw-health.log 2>&1"
CURRENT="$(crontab -l 2>/dev/null || true)"
NEW="$CURRENT"
echo "$CURRENT" | grep -qF "scripts/backup.sh"      || NEW="$NEW"$'\n'"$CRON_BACKUP"
echo "$CURRENT" | grep -qF "scripts/healthcheck.sh" || NEW="$NEW"$'\n'"$CRON_HEALTH"
if [ "$NEW" != "$CURRENT" ]; then
  printf '%s\n' "$NEW" | sed '/^$/d' | crontab -
  ok "cron installed: nightly backup 03:00, health probe every 10 minutes"
else
  ok "cron entries already present"
fi

# --- 8. Start, unless .env still needs filling in --------------------------
if [ "$NEEDS_ENV" = "1" ]; then
  cat <<EOF

$(printf '\033[1;33m')Not starting yet — .env has no credentials in it.$(printf '\033[0m')

  1. nano .env                       fill TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, OPENAI_API_KEY, CONTACT_EMAIL
  2. sudo systemctl start ${SERVICE}
  3. ./scripts/healthcheck.sh

EOF
else
  log "Restarting the service"
  sudo systemctl restart "$SERVICE"
  sleep 3
  sudo systemctl --no-pager --lines=0 status "$SERVICE" || true
fi

cat <<EOF

$(printf '\033[1;36m')────────────────────────────────────────────────────────────────────$(printf '\033[0m')
 Native install complete. Docker is not involved.

   status   sudo systemctl status ${SERVICE}
   logs     journalctl -u ${SERVICE} -f
   restart  sudo systemctl restart ${SERVICE}
   stop     sudo systemctl stop ${SERVICE}
   update   ./scripts/deploy.sh          (auto-detects this mode)

 Disk used by the virtualenv: $(du -sh .venv | cut -f1)
$(printf '\033[1;36m')────────────────────────────────────────────────────────────────────$(printf '\033[0m')
EOF
