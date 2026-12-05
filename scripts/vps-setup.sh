#!/usr/bin/env bash
#
# One-time VPS preparation. Idempotent — safe to re-run.
#
#   ./scripts/vps-setup.sh
#
# Does everything that is the same on every machine:
#   - installs Docker and the compose plugin (Debian/Ubuntu)
#   - enables Docker at boot, so the watcher survives a reboot
#   - adds you to the docker group
#   - creates .env from the template if missing
#   - creates the deploy SSH key pair that GitHub Actions will use
#   - installs cron entries for nightly backup and 10-minute health probes
#   - prints exactly which values to paste into GitHub
#
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m !!\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[1;32m  ✓\033[0m %s\n' "$*"; }

# --- 1. Docker --------------------------------------------------------------
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  ok "Docker and the compose plugin are already installed"
else
  log "Installing Docker"
  if ! command -v apt-get >/dev/null 2>&1; then
    warn "This installer only handles Debian/Ubuntu. Install Docker manually, then re-run."
    exit 1
  fi
  sudo apt-get update -qq
  sudo apt-get install -y -qq ca-certificates curl git
  sudo install -m 0755 -d /etc/apt/keyrings
  if [ ! -f /etc/apt/keyrings/docker.asc ]; then
    sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    sudo chmod a+r /etc/apt/keyrings/docker.asc
  fi
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}") stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
  sudo apt-get update -qq
  sudo apt-get install -y -qq docker-ce docker-ce-cli containerd.io \
                              docker-buildx-plugin docker-compose-plugin
  ok "Docker installed"
fi

# --- 2. Start at boot -------------------------------------------------------
# This, together with `restart: unless-stopped`, is what survives a reboot.
sudo systemctl enable docker >/dev/null 2>&1 || true
sudo systemctl start docker  >/dev/null 2>&1 || true
ok "Docker enabled at boot"

if ! id -nG "$USER" | tr ' ' '\n' | grep -qx docker; then
  sudo usermod -aG docker "$USER"
  warn "Added $USER to the docker group — log out and back in (or run: newgrp docker)"
fi

# --- 3. Scripts and directories --------------------------------------------
chmod +x scripts/*.sh
mkdir -p data logs
ok "Scripts executable, data/ and logs/ present"

# --- 4. .env ----------------------------------------------------------------
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  warn ".env created from the template — you MUST fill it in before starting"
else
  chmod 600 .env
  ok ".env already exists (permissions tightened to 600)"
fi

# --- 5. Deploy key for GitHub Actions --------------------------------------
KEY="$HOME/.ssh/thesis_watcher_deploy"
mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
if [ ! -f "$KEY" ]; then
  log "Generating the SSH key GitHub Actions will use to reach this machine"
  ssh-keygen -t ed25519 -N "" -C "github-actions@thesis-watcher" -f "$KEY" >/dev/null
fi
if ! grep -qsF "$(cat "$KEY.pub")" "$HOME/.ssh/authorized_keys" 2>/dev/null; then
  cat "$KEY.pub" >> "$HOME/.ssh/authorized_keys"
fi
chmod 600 "$HOME/.ssh/authorized_keys"
ok "Deploy key ready and authorised"

# --- 5b. Can this machine pull from GitHub? --------------------------------
# deploy.sh runs `git pull` on this machine, so the VPS needs its own read
# access to the repository. Catch a missing deploy key now rather than on the
# first automatic deployment.
if [ -d .git ]; then
  REMOTE="$(git remote get-url origin 2>/dev/null || echo "")"
  if [ -z "$REMOTE" ]; then
    warn "No git remote configured — ./scripts/deploy.sh will not be able to pull"
  elif GIT_TERMINAL_PROMPT=0 git ls-remote --exit-code origin HEAD >/dev/null 2>&1; then
    ok "This machine can pull from $REMOTE"
  else
    warn "This machine CANNOT pull from $REMOTE"
    REPO_KEY="$HOME/.ssh/github_repo"
    if [ ! -f "$REPO_KEY" ]; then
      ssh-keygen -t ed25519 -N "" -C "thesis-watcher-vps" -f "$REPO_KEY" >/dev/null
      printf 'Host github.com\n  IdentityFile %s\n  IdentitiesOnly yes\n' "$REPO_KEY" \
        >> "$HOME/.ssh/config"
      chmod 600 "$HOME/.ssh/config"
    fi
    cat <<EOF

  Add this as a READ-ONLY deploy key on the repository
  (GitHub -> your repo -> Settings -> Deploy keys -> Add deploy key,
   leave "Allow write access" UNCHECKED):

$(cat "$REPO_KEY.pub")

  Then make sure the remote uses SSH:
    git remote set-url origin git@github.com:viking-114/stock-thesis-watcher.git

EOF
  fi
fi

# --- 6. cron ----------------------------------------------------------------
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

# --- 7. What to paste into GitHub ------------------------------------------
PUBLIC_IP="$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || echo "<this server's IP>")"
SSH_PORT="$(sudo sshd -T 2>/dev/null | awk '/^port /{print $2; exit}' || echo 22)"

cat <<BANNER

$(printf '\033[1;36m')────────────────────────────────────────────────────────────────────
 GitHub → Settings → Secrets and variables → Actions → New secret
────────────────────────────────────────────────────────────────────$(printf '\033[0m')

  VPS_HOST         $PUBLIC_IP
  VPS_USER         $USER
  VPS_PATH         $ROOT
  VPS_PORT         $SSH_PORT        (only needed if not 22)

  VPS_SSH_KEY      the PRIVATE key printed below, including both ----- lines

  VPS_KNOWN_HOSTS  the host key line printed below (recommended: it stops
                   the runner from trusting an impostor server)

$(printf '\033[1;36m')──────────────────────────── VPS_SSH_KEY ───────────────────────────$(printf '\033[0m')
BANNER

cat "$KEY"

printf '\033[1;36m%s\033[0m\n' "────────────────────────── VPS_KNOWN_HOSTS ─────────────────────────"
ssh-keyscan -p "$SSH_PORT" -H "$PUBLIC_IP" 2>/dev/null | grep -E 'ssh-ed25519|ecdsa' || \
  warn "Could not read the host key automatically — run: ssh-keyscan -H $PUBLIC_IP"

cat <<'NEXT'

────────────────────────────────────────────────────────────────────
Next:
  1. Paste the secrets above into GitHub.
  2. Fill in .env          ->  nano .env
  3. Verify configuration  ->  docker compose run --rm thesis-watcher python -m app.main --check-config
  4. First start           ->  docker compose up -d --build
  5. Test Telegram         ->  docker compose run --rm thesis-watcher python -m app.main --test-telegram

From then on: every push to main deploys itself.
────────────────────────────────────────────────────────────────────
NEXT
