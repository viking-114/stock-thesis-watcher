#!/usr/bin/env bash
#
# External health probe. Works with either deployment mode.
#
#   */10 * * * * /home/ubuntu/thesis-watcher/scripts/healthcheck.sh >> /tmp/tw-health.log 2>&1
#
# Exit 0 = healthy, 1 = unhealthy. Checks that the process is running and that
# the application itself believes its scans are current.
#
set -uo pipefail

cd "$(dirname "$0")/.."
SERVICE="thesis-watcher"
UNIT="/etc/systemd/system/${SERVICE}.service"
FAILED=0

say() { printf '%s %s\n' "$(date -Iseconds)" "$*"; }

if [ -f "$UNIT" ]; then
  MODE="native"
elif docker compose version >/dev/null 2>&1; then
  MODE="docker"; DC="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  MODE="docker"; DC="docker-compose"
else
  say "CRITICAL: no deployment found (neither systemd unit nor docker compose)"
  exit 1
fi

# --- 1. is it running? ------------------------------------------------------
if [ "$MODE" = "native" ]; then
  if systemctl is-active --quiet "$SERVICE"; then
    say "OK: $SERVICE is active"
  else
    say "CRITICAL: $SERVICE is $(systemctl is-active "$SERVICE" 2>&1)"
    FAILED=1
  fi
  RESTARTS="$(systemctl show "$SERVICE" -p NRestarts --value 2>/dev/null || echo 0)"
else
  STATE="$($DC ps --format '{{.State}}' "$SERVICE" 2>/dev/null | head -1)"
  if [ -z "$STATE" ]; then
    say "CRITICAL: container '$SERVICE' does not exist"
    exit 1
  elif [ "$STATE" != "running" ]; then
    say "CRITICAL: container state is '$STATE'"
    FAILED=1
  else
    say "OK: container is running"
  fi
  CID="$($DC ps -q "$SERVICE" 2>/dev/null | head -1)"
  if [ -n "$CID" ]; then
    HEALTH="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CID" 2>/dev/null)"
    case "$HEALTH" in
      healthy)  say "OK: docker healthcheck healthy" ;;
      starting) say "INFO: docker healthcheck still starting" ;;
      none)     say "INFO: no docker healthcheck configured" ;;
      *)        say "CRITICAL: docker healthcheck is '$HEALTH'"; FAILED=1 ;;
    esac
    RESTARTS="$(docker inspect --format '{{.RestartCount}}' "$CID" 2>/dev/null || echo 0)"
  fi
fi

# --- 2. the application's own view -----------------------------------------
if [ "$MODE" = "native" ]; then
  OUTPUT="$(./.venv/bin/python -m app.main --healthcheck 2>&1)"; RC=$?
else
  OUTPUT="$($DC exec -T "$SERVICE" python -m app.main --healthcheck 2>&1)"; RC=$?
fi
if [ "$RC" -eq 0 ]; then
  say "OK: application healthcheck — $OUTPUT"
else
  say "CRITICAL: application healthcheck — $OUTPUT"
  FAILED=1
fi

# --- 3. restart-loop detection ---------------------------------------------
if [ "${RESTARTS:-0}" -gt 5 ]; then
  say "WARNING: the service has restarted ${RESTARTS} times"
fi

if [ "$FAILED" -ne 0 ]; then
  say "RESULT: unhealthy"
  exit 1
fi
say "RESULT: healthy"
exit 0
