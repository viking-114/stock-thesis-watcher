# stock-thesis-watcher

English | [简体中文](README.zh-CN.md)

A 24/7 investment **thesis** monitoring service for a personal stock portfolio.

It is not a news bot and not a trading bot. For every piece of information it
ingests, it asks one narrow question:

> Does this materially **weaken**, **invalidate** or **strengthen** the original
> investment thesis for this position?

Most news does not. Those items are recorded and never touch Telegram. The rare
items that do are pushed immediately, with the evidence, the specific assumption
they threaten, and an assessment of whether the damage looks *temporary* or
*structural*.

---

## Table of contents

- [What it does](#what-it-does)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Configuration](#configuration)
  - [thesis.yaml](#configthesisyaml--the-investment-theses)
  - [config.yaml](#configconfigyaml--runtime-behaviour)
- [API keys and .env](#api-keys-and-env)
- [Telegram setup](#telegram-setup)
- [Local development](#local-development)
- [Deployment modes](#deployment-modes)
- [Docker deployment](#docker-deployment)
- [GitHub workflow](#github-workflow)
- [VPS deployment (Ubuntu)](#vps-deployment-ubuntu)
- [Continuous deployment](#continuous-deployment-push--live)
- [Updating](#updating)
- [Backup and restore](#backup-and-restore)
- [Health checks](#health-checks)
- [Adding a new ticker](#adding-a-new-ticker)
- [Changing thesis logic](#changing-thesis-logic)
- [Troubleshooting](#troubleshooting)
- [Security notes](#security-notes)
- [Testing](#testing)
- [What this system will never do](#what-this-system-will-never-do)

---

## What it does

**Sample portfolio** (purely configuration-driven in `config/thesis.yaml` — add or replace any ticker with zero code changes):
`PG` `PM` `NVDA` `AVGO` `ANET` `MRVL` `VRT` `CEG` `FCX` `CRWD` `LLY` `RKLB`

**The pipeline**

```
fetch → normalize → deduplicate → identify ticker(s) → extract event
     → classify source reliability → compare against thesis → decide materiality
     → score confidence → update thesis history → alert if required
```

**Four classifications**

| Level | Meaning | Telegram |
|---|---|---|
| `INFO` | Normal news, no thesis impact | Never |
| `WATCH` | Possible impact, evidence insufficient | Daily summary |
| `CRITICAL` | Material evidence a core assumption may be breaking | **Immediately** |
| `POSITIVE` | Material strengthening of the thesis | Daily summary, or immediately if unusually important |

**Source tiers** — reliability is central, not cosmetic:

| Tier | Examples | Power |
|---|---|---|
| 1 | SEC EDGAR, company IR, regulators (FDA, NRC, FERC) | Can trigger `CRITICAL` alone |
| 2 | Reuters, Bloomberg, FT, WSJ, CNBC | Two independents can trigger `CRITICAL` |
| 3 | Seeking Alpha, DigiTimes, trade press | Evidence only, never triggers alone |
| 4 | Reddit, X, forums | **Discovery only. Never escalates. Ever.** |

**A `CRITICAL` alert requires at least one of:**

- **Rule A** — primary-source confirmation (filing, official release, regulator).
- **Rule B** — two *independent* Tier-2 sources (two Reuters URLs count as one).
- **Rule C** — one very high reliability source **plus** an objectively material
  event type (guidance cut, contract cancellation, regulatory ban, trial
  failure, major customer loss, …) at high severity.

If none holds, an analyzer's `CRITICAL` is **downgraded to `WATCH`** and the
reason is stored on the event. When a second independent source later confirms
the same story, the stored event is re-gated and can escalate — without
producing a duplicate alert for the same story.

**Thesis scores** (0–100) move slowly and only on evidence:

| Range | Meaning |
|---|---|
| 80–100 | Thesis strong |
| 70–79 | Normal monitoring |
| 55–69 | Watch |
| 40–54 | Strong review required |
| 0–39 | Possible thesis failure |

Price movement is never an input. Every change is capped per event and per day,
and every change is stored with timestamp, old score, new score, reason and
source.

---

## Architecture

```
                     ┌──────────── APScheduler ────────────┐
                     │  SEC 5m · IR 5m · news 10m          │
                     │  industry 15m · health 5m           │
                     │  daily summary 08:00 · prune 04:17  │
                     └──────────────────┬──────────────────┘
                                        │
   ┌───────────┬───────────┬────────────┴────────┬──────────────┐
   │ sec.py    │ ir.py     │ rss.py              │ news_api.py  │   sources/
   │ EDGAR API │ IR pages  │ RSS/Atom + Google   │ optional     │
   └─────┬─────┴─────┬─────┴──────────┬──────────┴──────┬───────┘
         └───────────┴────────────────┴─────────────────┘
                                │  RawItem
                                ▼
                    ┌───────────────────────┐
                    │ dedup.py              │  URL → title → similarity
                    │ reliability.py        │  domain → tier + score
                    │ thesis_engine.py      │  ticker attribution
                    └───────────┬───────────┘
                                ▼
                    ┌───────────────────────┐
                    │ llm/analyzer.py       │  LLM, or deterministic
                    │ llm/prompts.py        │  heuristic fallback
                    └───────────┬───────────┘
                                ▼
                    ┌───────────────────────┐
                    │ EVIDENCE GATE         │  rules A / B / C
                    │ scoring.py            │  capped score change
                    └───────────┬───────────┘
                                ▼
              ┌─────────────────┴──────────────────┐
              ▼                                    ▼
     ┌─────────────────┐                  ┌──────────────────┐
     │ database.py     │                  │ telegram_bot.py  │
     │ SQLite (WAL)    │◀────commands─────│ alerts + /status │
     └─────────────────┘                  └──────────────────┘
```

| Module | Responsibility |
|---|---|
| `app/main.py` | Entry point, CLI modes, signal handling |
| `app/config.py` | Loads + validates both YAML files and the environment |
| `app/database.py` | SQLite schema, queries, retention |
| `app/models.py` | ORM tables and the pipeline DTOs |
| `app/scheduler.py` | Builds sources, runs scans, daily summary, health job |
| `app/dedup.py` | Story grouping across publishers |
| `app/reliability.py` | Domain → tier → reliability score |
| `app/thesis_engine.py` | Ticker attribution, **evidence gate**, pipeline |
| `app/scoring.py` | Thesis score changes with caps and history |
| `app/llm/` | Prompts, LLM client, deterministic fallback analyzer |
| `app/telegram_bot.py` | Outbound alerts, inbound read-only commands |
| `app/formatting.py` | Message templates (pure functions, fully tested) |
| `app/health.py` | Uptime, scan freshness, watchdog with cooldown |
| `app/sources/` | Pluggable providers |

**Design decisions worth knowing**

- **No provider is load-bearing.** Every source is polled independently; a
  failure is recorded, backed off, and the cycle continues with the rest.
- **The LLM is an input, not the authority.** Its output is clamped, its
  trading vocabulary is scrubbed, and the evidence rules are applied afterwards
  regardless of what it said. Without an API key the system still runs on a
  deterministic keyword analyzer — shallower reasoning, same guardrails.
- **Synchronous SQLite inside async jobs.** The pipeline is I/O bound on HTTP
  and the LLM; local SQLite writes take microseconds. WAL mode keeps the
  Telegram command handlers reading while a scan writes.

---

## Quick start

```bash
git clone https://github.com/viking-114/stock-thesis-watcher.git
cd thesis-watcher
cp .env.example .env
nano .env                      # fill in TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, OPENAI_API_KEY
docker compose up -d --build
docker compose logs -f
```

Then message your bot `/status` in Telegram.

---

## Configuration

Two files. Neither contains a secret.

### `config/thesis.yaml` — the investment theses

The heart of the system. One block per ticker:

```yaml
- ticker: NVDA
  company_name: "NVIDIA Corporation"
  cik: "0001045810"              # optional; resolved from SEC's map if omitted
  portfolio_role: "Core AI compute platform holding."
  investment_thesis: >
    NVIDIA is the platform on which accelerated computing is built...
  key_growth_drivers: [...]      # what has to keep working
  critical_assumptions: [...]    # falsifiable statements — what events are judged against
  positive_signals: [...]        # evidence that strengthens the thesis
  warning_signals: [...]         # early deterioration → usually WATCH
  thesis_breaking_conditions:    # structural failures → candidates for CRITICAL
    - "One or more hyperscalers materially cutting planned AI infrastructure spending"
  primary_sources:
    - {name: "SEC EDGAR", type: sec}
    - {name: "NVIDIA Newsroom", type: rss, url: "https://nvidianews.nvidia.com/releases.xml"}
  trusted_industry_sources: [Reuters, Bloomberg, SemiAnalysis]
  keywords:
    strong: ["NVIDIA"]           # alone sufficient to attribute an article
    weak:   ["CUDA", "Blackwell"]# needs a second signal
    exclude: []                  # vetoes the match outright
  thesis_score_initial: 88
  # next_earnings_date: "2026-08-27"   # optional, shown in the daily summary
```

**`keywords` is what keeps attribution honest.** `strong` terms attribute an
article on their own; `weak` terms need a second signal (another weak term, the
ticker symbol, or a strong term); `exclude` vetoes the match — that is why
"Marvel Studios" never becomes `MRVL` and "Constellation Brands" never becomes
`CEG`. Short symbols like `PM` require exchange context (`NYSE: PM`, `$PM`) so
ordinary prose ("closed at 4 PM") does not match.

`primary_sources` entries accept `attribution: keyword` for sector-wide
regulator feeds (FDA, NASA, CISA), meaning items are only attributed if the
ticker's keywords actually match. Company feeds default to `attribution: direct`.

### `config/config.yaml` — runtime behaviour

| Section | What you would change |
|---|---|
| `app` | timezone, **output language**, log level, log rotation |
| `scheduling` | scan intervals, daily summary time |
| `sources` | **tier scores and the domain → tier table** |
| `feeds` | add/remove/disable RSS feeds |
| `sec` | filing forms watched, which count as material evidence |
| `dedup` | similarity threshold, lookback window |
| `alerts` | evidence requirements, thresholds, cooldowns, hourly ceiling |
| `scoring` | per-event and per-day score caps |
| `llm` | model, temperature, per-cycle budget |
| `health` | staleness thresholds, alert cooldown |
| `http` | timeouts, retries, backoff |

Changes take effect on restart: `docker compose restart`.

### Output language

```yaml
app:
  language: "zh-CN"     # en | zh-CN | zh-TW | ja  — or set APP_LANGUAGE
```

This is one setting with two effects, which is what makes the output read as a
single voice rather than a translated frame around foreign prose:

1. Every static label in a Telegram message comes from the catalogue in
   `app/i18n.py`.
2. The analyzer is instructed to write `event_summary`, `affected_assumption`
   and `reasoning_summary` in the same language.

The daily summary and alerts show the analyzer's summary in preference to the
raw headline (which is whatever the wire published, usually English), with the
original one tap away behind the source link.

Deliberately **not** translated: `classification`, `recommended_action`,
`event_type` and `temporary_or_structural`. Those are machine-parsed
identifiers stored in the database and queried by the Telegram commands —
translating them would break every downstream query. `CRITICAL` therefore
renders as `严重 (CRITICAL)`, so what you read matches what you can search for.

Adding a language means adding a column to `CATALOGUE` in `app/i18n.py` and a
name to `LANGUAGE_NAMES`. No other code changes. A test asserts that no
catalogue key is left untranslated.

**Typography.** CJK typefaces have no italic cut, so a client asked for italics
obliques the glyphs mechanically and the result looks broken. Latin output uses
real italics for secondary text; CJK output uses a hanging `↳` marker instead.

**The backstop** (`app/localiser.py`). Two strings can still arrive in the
wrong language: a wire headline, and output from the offline analyzer after an
LLM failure. Those — and only those — are passed to the same model for
translation at *write* time, so the database already holds localised text and
rendering costs nothing. Three rules keep it safe:

- It runs only on text that is genuinely prose in the wrong script.
  `NVIDIA GB200 NVL72` is names and part numbers, and is left alone.
- Every result is cached in the database, so a given string costs one call,
  once, ever — and the cache survives restarts.
- Any failure, an untranslated echo, or an absurdly long reply returns the
  original text. A translation problem must never cost you the alert.

It never touches scores, classifications, source links or the disclaimer; those
are rendered from structured data, not from prose. A test suite asserts that a
rendered Chinese alert, daily summary and health alert contain no English prose
lines at all.

---

## API keys and .env

Copy `.env.example` to `.env`. **These are the only values you must fill in:**

| Variable | Required? | What happens without it |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | **Yes** for alerts | Alerts are logged only, never sent |
| `TELEGRAM_CHAT_ID` | **Yes** for alerts | Same |
| `OPENAI_API_KEY` | Strongly recommended | Falls back to the deterministic keyword analyzer — still monitors, dedups, scores and alerts, but reasoning is much shallower |
| `CONTACT_EMAIL` | Recommended | SEC may throttle or block EDGAR requests from unidentified clients |
| `NEWS_API_KEY` | Optional | The NewsAPI provider is simply not constructed |
| `LLM_BASE_URL` | Optional | Defaults to `api.openai.com`; supports any OpenAI-compatible endpoint (e.g. xAI Grok API `https://api.x.ai/v1`, OpenRouter, Azure, or local gateways) |
| `APP_TIMEZONE` | Optional | Defaults to `Asia/Shanghai` |
| `LOG_LEVEL` | Optional | Defaults to `INFO` |
| `DATABASE_PATH` | Optional | Defaults to `/app/data/thesis_watcher.db` |

Verify what the system sees:

```bash
docker compose run --rm thesis-watcher python -m app.main --check-config
```

---

## Telegram setup

1. In Telegram, message **@BotFather** → `/newbot` → follow the prompts → copy
   the token into `TELEGRAM_BOT_TOKEN`.
2. Send any message to your new bot (a bot cannot start a conversation).
3. Open this URL in a browser, substituting your token:
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`
4. Copy `result[0].message.chat.id` into `TELEGRAM_CHAT_ID`. For a group chat
   the id is negative — include the minus sign.
5. Test it:

```bash
docker compose run --rm thesis-watcher python -m app.main --test-telegram
```

**Commands** (all read-only — none of them can trade):

| Command | Shows |
|---|---|
| `/status` | Uptime, last scans, database/Telegram/LLM status, 24h counts |
| `/portfolio` | Monitored tickers and their portfolio roles |
| `/scores` | Current thesis scores with band labels |
| `/watch` | WATCH events from the last 7 days |
| `/critical` | CRITICAL events from the last 30 days |
| `/ticker NVDA` | Thesis, score, score history, recent events |
| `/health` | Uptime, per-scan freshness, per-source status, recent errors |

---

## Local development

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env               # optional locally; the app runs without keys

python -m app.main --check-config  # validate configuration
python -m app.main --once          # one scan of every category, then exit
python -m app.main --summary       # build and send the daily summary now
python -m app.main                 # run continuously
pytest                             # run the test suite
```

`--once` is the fastest way to see whether your feed and keyword configuration
actually attributes articles correctly. Inspect the result:

```bash
sqlite3 data/thesis_watcher.db \
  "select ticker, classification, severity_score, evidence_rule, headline
   from thesis_events order by created_at desc limit 20;"

sqlite3 data/thesis_watcher.db \
  "select name, status, total_items, last_error from source_status order by status desc;"
```

---

## Deployment modes

Two supported ways to run it. Both survive a reboot, both restart on crash, and
both are updated by the same `./scripts/deploy.sh` — the script detects which
one the machine uses.

| | **Native** (systemd + venv) | **Docker** |
|---|---|---|
| Disk | **~200 MB** | ~750 MB – 1 GB |
| Resident memory | ~150–200 MB | the same, plus the daemon |
| Build step | none | image build, needs transient space |
| Install | `./scripts/install-native.sh` | `./scripts/vps-setup.sh` |
| Boot survival | `systemctl enable` | `restart: unless-stopped` + enabled daemon |
| Logs | `journalctl -u thesis-watcher -f` | `docker compose logs -f` |
| Best for | small VPS (1 GB RAM, tight disk) | machines with room, or several services |

**Native is the better default for a single small VPS.** Docker's real advantage
is identical behaviour across machines, which does not pay for itself when
there is only one machine. The virtualenv already isolates the Python
dependencies from the system.

### Native install

```bash
./scripts/install-native.sh
```

It checks free disk first, finds a Python 3.10+ interpreter, creates `.venv`,
installs the dependencies, creates `.env` from the template, **validates the
configuration before installing the unit**, installs and enables the systemd
service, and adds the backup and health-probe cron entries.

```bash
sudo systemctl status thesis-watcher
```

```bash
journalctl -u thesis-watcher -f
```

The unit sets `Restart=always` with a 15-second delay and a start-limit, so a
crash loop cannot spin the CPU. `MemoryHigh=320M` throttles rather than kills;
`MemoryMax=512M` is a backstop well above the ~200 MB it actually uses.

---

## Docker deployment

```bash
docker compose up -d --build     # build and start
docker compose ps                # status (includes health)
docker compose logs -f           # follow logs
docker compose restart           # apply a config change
docker compose down              # stop (data and logs survive)
```

The compose file:

- `restart: unless-stopped` — comes back after a crash **and after a host reboot**
- loads `.env`
- bind-mounts `./data` (database) and `./logs` persistently
- mounts `./config` read-only — edit on the host, restart to apply
- sets `TZ=Asia/Shanghai`
- runs a healthcheck every 120s that fails the container if no scan has
  succeeded recently
- runs as a non-root user (uid 10001)
- caps Docker's own log files at 10 MB × 5

---

## GitHub workflow

From the project directory, first time only:

```bash
git init
git add .
git commit -m "Initial thesis watcher"
git branch -M main
git remote add origin https://github.com/viking-114/stock-thesis-watcher.git
git push -u origin main
```

Confirm no secrets were staged **before** the first push:

```bash
git status --short
git ls-files | grep -E '^\.env$|\.db$' || echo "clean: no .env or database tracked"
```

Subsequent changes:

```bash
git add -A
git commit -m "Adjust NVDA thesis-breaking conditions"
git push
```

---

## VPS deployment (Ubuntu)

```bash
# 1. Install Docker
sudo apt update
sudo apt install -y git ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# 2. Start Docker and enable it at boot (this is what survives a reboot)
sudo systemctl enable docker
sudo systemctl start docker

# 3. Run docker without sudo (log out and back in afterwards)
sudo usermod -aG docker $USER
newgrp docker

# 4. Clone and configure
git clone https://github.com/viking-114/stock-thesis-watcher.git
cd thesis-watcher
cp .env.example .env
nano .env                       # fill in the values, then Ctrl+O, Enter, Ctrl+X

# 5. Make the scripts executable
chmod +x scripts/*.sh

# 6. Verify the configuration before starting
docker compose run --rm thesis-watcher python -m app.main --check-config

# 7. Start
docker compose up -d --build

# 8. Check
docker compose ps
docker compose logs -f
```

If your distribution ships the older packages, this also works:

```bash
sudo apt update
sudo apt install -y git docker.io docker-compose-plugin
sudo systemctl enable docker
sudo systemctl start docker
```

**Reboot survival** is provided by two things together: `systemctl enable
docker` (the daemon starts at boot) and `restart: unless-stopped` (the daemon
restarts the container). Verify with `sudo reboot`, then after reconnecting:

```bash
docker compose ps               # should show "running"
```

Optional external monitoring via cron:

```bash
crontab -e
# add:
*/10 * * * * /home/$USER/thesis-watcher/scripts/healthcheck.sh >> /var/log/thesis-watcher-health.log 2>&1
0 3 * * * /home/$USER/thesis-watcher/scripts/backup.sh >> /var/log/thesis-watcher-backup.log 2>&1
```

---

## Continuous deployment (push → live)

`.github/workflows/ci-cd.yml` runs on every push and pull request:

| Job | What it does | When |
|---|---|---|
| `test` | Full pytest suite, `--check-config`, and a guard that fails the build if a `.env`, a database file, or anything resembling a bot token or API key is tracked in git | Always |
| `docker` | Builds the image and smoke-tests it by running `--check-config` inside it | Always |
| `deploy` | SSHes to the VPS and runs `scripts/deploy.sh`, then verifies the container is running and healthy | Only on a push to `main`, only after both jobs above pass |

Deployment is **skipped, not failed**, when the VPS secrets are absent — so the
repository is usable before you have a server.

### One-time setup

**On the VPS**, before cloning (this is what gives the machine read access to a
private repository):

```bash
ssh-keygen -t ed25519 -N "" -C "thesis-watcher-vps" -f ~/.ssh/github_repo && printf 'Host github.com\n  IdentityFile ~/.ssh/github_repo\n  IdentitiesOnly yes\n' >> ~/.ssh/config && cat ~/.ssh/github_repo.pub
```

Add that public key at **repo → Settings → Deploy keys → Add deploy key**, and
leave *Allow write access* **unchecked**. Then clone and run the setup script:

```bash
git clone git@github.com:viking-114/stock-thesis-watcher.git
```

```bash
cd thesis-watcher && ./scripts/vps-setup.sh
```

`vps-setup.sh` is idempotent. It installs Docker, enables it at boot, creates
`.env` from the template, generates the SSH key GitHub Actions will use,
installs cron entries for nightly backups and 10-minute health probes, verifies
the machine can pull from GitHub, and finally prints the exact values to paste
into GitHub.

**On GitHub**, at *Settings → Secrets and variables → Actions*:

| Secret | Value | Required |
|---|---|---|
| `VPS_HOST` | Server IP or hostname | **Yes** |
| `VPS_USER` | SSH username | **Yes** |
| `VPS_SSH_KEY` | The **private** key printed by `vps-setup.sh`, including both `-----` lines | **Yes** |
| `VPS_PATH` | Absolute path to the checkout, e.g. `/home/ubuntu/thesis-watcher` | No (defaults to `thesis-watcher`) |
| `VPS_PORT` | SSH port | No (defaults to 22) |
| `VPS_KNOWN_HOSTS` | The host key line printed by `vps-setup.sh` | Recommended — without it the runner trusts the host on first sight |

Finally, back on the VPS, fill in `.env` and start it once by hand:

```bash
nano .env
```

```bash
docker compose up -d --build
```

From then on, `git push` to `main` deploys itself. You can also trigger a
deployment without a push from the **Actions** tab → *CI / Deploy* → *Run
workflow*.

### What happens on a bad push

The deploy job only starts after tests and the image build pass. On the VPS,
`deploy.sh` backs up the database, pulls, builds, and validates the config
*inside the new image* — and exits without touching the running container if any
of that fails. A broken commit therefore leaves the previous version running and
turns the GitHub check red; it does not take your monitoring offline.

---

## Updating

Deployment is automatic on push to `main`. To update manually on the server:

```bash
cd thesis-watcher
./scripts/deploy.sh
```

`deploy.sh` backs up the database, pulls with `--ff-only`, builds the new image,
validates the configuration *inside* the new image, and only then swaps the
container. **If the build or the config check fails it exits without touching
the running container** — a bad deploy cannot take the monitoring offline.

---

## Backup and restore

```bash
./scripts/backup.sh                 # → backups/thesis-watcher-YYYYmmdd-HHMMSS.tar.gz
./scripts/backup.sh /mnt/backups    # or somewhere else
BACKUP_KEEP=60 ./scripts/backup.sh  # retention (default 30 archives)
```

Backs up `data/thesis_watcher.db` (via `sqlite3 .backup` for a consistent live
snapshot), `config/thesis.yaml` and `config/config.yaml`. **`.env` is
deliberately excluded** — backups get copied around, secrets should not travel
with them.

Restore:

```bash
docker compose down
tar -xzf backups/thesis-watcher-20260807-030000.tar.gz
cp thesis-watcher-20260807-030000/thesis_watcher.db data/
cp thesis-watcher-20260807-030000/config/*.yaml config/
docker compose up -d
```

---

## Health checks

Three independent layers:

1. **Docker** — `HEALTHCHECK` runs `python -m app.main --healthcheck` every
   120s; the container is marked unhealthy if no scan has succeeded within
   twice the staleness threshold. Visible in `docker compose ps`.
2. **In-process watchdog** — every 5 minutes the service checks its own scan
   freshness, database and source health. On failure it sends:

   ```
   ⚠️ WATCHER HEALTH ALERT
   The monitoring system may not be functioning correctly.
   ```

   Cooldown state lives in the database (default 180 minutes), so a crash loop
   cannot become an alert storm. A one-line recovery notice follows when
   scanning resumes.
3. **External** — `scripts/healthcheck.sh` from cron or an uptime monitor.

Degraded sources are a *warning*, not a system failure: the multi-source design
exists precisely so some sources can be down. A source that fails
`health.source_failure_threshold` times in a row is skipped for
`health.source_backoff_minutes` instead of being polled every cycle.

---

## Adding a new ticker

1. Add a block to `config/thesis.yaml`. Copy the closest existing ticker and
   rewrite every field — especially `critical_assumptions`,
   `thesis_breaking_conditions` and `keywords`.
2. Optionally add ticker-scoped industry feeds in `config/config.yaml` using
   `tickers: [NEWTICKER]`.
3. Validate and smoke-test:

```bash
python -m app.main --check-config
python -m app.main --once
sqlite3 data/thesis_watcher.db \
  "select tickers, count(*) from source_articles group by 1;"
```

4. Restart: `docker compose restart`.

The initial score row is created automatically on first start. No code changes
are needed anywhere — SEC coverage, IR polling, attribution, scoring, alerting
and the Telegram commands all pick the ticker up from configuration.

**If attribution looks wrong:** too few matches usually means the `strong`
keywords are too narrow; false matches usually mean a `weak` term is too generic
(move it out, or add an `exclude` term).

---

## Changing thesis logic

| To change… | Edit |
|---|---|
| What counts as thesis-breaking for a ticker | `thesis_breaking_conditions` in `thesis.yaml` |
| How aggressively scores move | `scoring.max_change_per_event`, `max_daily_decrease` |
| How much evidence a `CRITICAL` needs | `alerts.independent_tier2_sources_required`, `rule_c_*`, `critical_min_*` |
| Which event types can trigger Rule C | `alerts.material_event_types` |
| How trusted a publisher is | `sources.domains` and `sources.tier_scores` |
| How chatty Telegram is | `alerts.per_ticker_cooldown_minutes`, `max_alerts_per_hour`, `positive_immediate_min_severity` |
| How aggressively stories merge | `dedup.title_similarity_threshold` |
| What the model is asked | `app/llm/prompts.py` |

Setting `alerts.enforce_critical_evidence: false` disables the evidence gate.
Don't — it is the difference between this system and a news bot.

---

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| No Telegram messages at all | `--check-config` shows `Telegram enabled: False`. The token or chat id is missing or wrong. Run `--test-telegram`. |
| `Forbidden` in the logs | You never messaged the bot, or the chat id is wrong. Message the bot, then re-read `getUpdates`. |
| Commands ignored | `telegram.commands_enabled: false`, or you are messaging from a chat id that is not `TELEGRAM_CHAT_ID`. Add it to `telegram.allowed_chat_ids`. |
| A source shows `degraded` | Normal — publishers block bots or change URLs. Check `last_error` in `/health`. Other sources keep working. |
| `HTTP 403` from an IR page | That publisher blocks automated clients. Find its RSS feed and change `type: ir` to `type: rss` with the feed URL. |
| SEC returns 403 | Set `CONTACT_EMAIL` in `.env` — SEC requires automated clients to identify themselves. |
| Nothing classified above INFO | Working as intended most days. Confirm ingestion is live: `select count(*) from source_articles;` |
| Everything is INFO and `analyzer` says `heuristic` | No `OPENAI_API_KEY`. The keyword analyzer is deliberately conservative. |
| Too many alerts | Raise `alerts.critical_min_confidence` / `critical_min_severity`, or lengthen `per_ticker_cooldown_minutes`. |
| Container restart loop | `docker compose logs --tail 100`. Almost always malformed YAML — `python -m app.main --check-config` names the field. |
| Database is locked | Only one writer is supported. Do not run `--once` while the container is running. |
| Daily summary at the wrong hour | `APP_TIMEZONE` in `.env` **and** `TZ` in compose must agree. |

Useful queries:

```bash
# Which sources are actually producing?
sqlite3 data/thesis_watcher.db \
  "select name, status, total_items, consecutive_failures from source_status order by total_items desc;"

# What got downgraded, and why?
sqlite3 data/thesis_watcher.db \
  "select ticker, raw_classification, classification, evidence_note
   from thesis_events where downgraded = 1 order by created_at desc limit 10;"

# Score trail for one ticker
sqlite3 data/thesis_watcher.db \
  "select timestamp, old_score, new_score, reason from thesis_score_history
   where ticker = 'NVDA' order by timestamp desc;"
```

---

## Security notes

- **`.env` is never committed.** `.gitignore` excludes it, plus `*.db`, `data/`,
  `logs/` and every common key/credential filename.
- **Secrets never reach the logs.** The logger redacts anything resembling a
  Telegram token or an API key even if it leaks into an exception string.
- **Config files carry no secrets** — a test asserts this on every run.
- **Backups exclude `.env` by design.**
- **The container runs as a non-root user** (uid 10001); `config/` is mounted
  read-only.
- **Telegram commands are authorised** against `TELEGRAM_CHAT_ID` (or
  `telegram.allowed_chat_ids`); unauthorised attempts are logged and refused.
- **No brokerage credentials exist anywhere in this project** because there is
  no trading code to use them.

If a token is ever exposed: revoke it with @BotFather (`/revoke`), rotate the
OpenAI key, update `.env`, and `docker compose restart`. Rewriting git history
after an accidental commit is not enough — assume anything pushed is public.

---

## Testing

```bash
pytest                    # full suite
pytest -v                 # verbose
pytest tests/test_evidence.py   # the CRITICAL evidence rules alone
```

The suite runs against the **real** `config/` files — a broken `thesis.yaml`
fails the tests, not just production. No test touches the network.

Coverage by area: YAML loading and validation · ticker attribution (including
the Marvel/Marvell and Constellation Brands/Energy traps) · deduplication
across publishers · thesis score caps and history · CRITICAL evidence rules
A/B/C and the Tier-4 prohibition · Telegram message formatting and the
no-trading-language guarantee · source reliability tiering · database
persistence across reopen · source failure isolation · health and cooldown
logic · end-to-end pipeline behaviour.

---

## What this system will never do

It does **not** trade, connect to a brokerage, place orders, suggest leverage,
react to price alone, forward every article to Telegram, or treat a social-media
rumour as a confirmed fact. The LLM has no field in its output schema for a
trading opinion, and explicit trading directives are stripped from stored text
and from every alert.

It **does** monitor continuously, focus on thesis change, prioritise reliable
sources, minimise false positives, preserve history, explain why an event
matters, distinguish temporary from structural, provide evidence with source
links, and recover automatically from failures.

**Not investment advice.** See [LICENSE](LICENSE).
