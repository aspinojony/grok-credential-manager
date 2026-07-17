# Grok Credential Manager (GCM)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)

**SuperGrok / xAI multi-account OAuth pool** — local-first control plane for:

- account import → browser OAuth mint → multi-relay sync  
- automatic access-token refresh  
- official **weekly quota** monitoring  
- smart **account recommendation**  
- Telegram / desktop / webhook alerts  

Designed to be **reusable**: swap the relay URL, plug CLIProxy / local files / custom HTTP / webhook — configure in the panel, no code changes.

> Chinese UI · English docs · runs on your machine (loopback by default).

---

## Table of contents

- [Features](#features)
- [Architecture (short)](#architecture-short)
- [Quick start](#quick-start)
- [Docker](#docker)
- [Configuration](#configuration)
- [Panel tour](#panel-tour)
- [Recommended workflow](#recommended-workflow)
- [Alerts](#alerts)
- [API overview](#api-overview)
- [Project layout](#project-layout)
- [Documentation](#documentation)
- [Security](#security)
- [Contributing](#contributing)
- [License](#license)

---

## Features

| Area | What you get |
|------|----------------|
| **Account pool** | Import CSV / `email----password`, SQLite local store |
| **Multi-site relays** | Adapters: `cliproxy_management`, `local_files`, `generic_http`, `webhook_push` |
| **Write modes** | `WRITE_SITES_MODE=default` or `all_enabled` (multi-write) |
| **Sync / upload** | Pull credentials from active site; push after refresh |
| **One-click refresh** | `refresh_token` → xAI new access → write back |
| **Batch mint** | Browser OAuth via `CPA_XAI_PATH` + DrissionPage |
| **Weekly quota** | `GetGrokCreditsConfig` (same weekly pool as grok.com usage) |
| **Alerts / recommend** | Warn ≥80% / critical ≥95% (configurable); rank by remaining % |
| **Remint fuse** | 6h cooldown · 3 fails → 12h circuit · quiet hours 00–08 |
| **Remote notify** | Telegram (HTML) · Webhook · macOS desktop |
| **Backup** | Daily zip of DB + `auth_cache` under `data/backups/` |
| **Panel auth** | Optional `PANEL_TOKEN`; site secrets Fernet-encrypted (`MASTER_KEY`) |
| **Export / import** | `gcm-export-v1` JSON (redacted or full) |
| **Docker** | Compose stack for UI/sync (mint stays on host with Chrome) |

---

## Architecture (short)

```text
Browser panel  →  FastAPI  →  SQLite + workers
                    │
        ┌───────────┼───────────┐
        ▼           ▼           ▼
   xAI OAuth    weekly quota   adapters → relay / files / webhook
   refresh      GetGrokCredits
        │
        └── notify → Desktop / Telegram / Webhook
```

Deep dive: **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**

---

## Quick start

**Requirements**

- Python **3.10+** (3.12 recommended)
- macOS / Linux (desktop notifications are macOS-only)
- Optional: Google Chrome + [AaronL725-grok-register](https://github.com/AaronL725/grok-register)-style tree for browser mint (`CPA_XAI_PATH`)

```bash
git clone https://github.com/aspinojony/grok-credential-manager.git
cd grok-credential-manager

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# Optional bootstrap: CPA_BASE_URL + CPA_MANAGEMENT_KEY
# Or add sites later in the panel

python run.py
```

Open **http://127.0.0.1:8787**

First launch can show a **setup wizard** for the default relay; you can skip and use local-only mode.

### Portable start script

```bash
chmod +x scripts/start.sh
./scripts/start.sh
```

---

## Docker

```bash
cp .env.example .env
# Set PANEL_TOKEN if the port is reachable beyond localhost
docker compose up -d --build
```

| Item | Detail |
|------|--------|
| Port | `8787` |
| Volume | `gcm-data` → `/data` |
| Mint | **Not** in slim image — use host install + Chrome for OAuth |

---

## Configuration

Full template: **[`.env.example`](.env.example)**

### Essentials

```env
HOST=127.0.0.1
PORT=8787
DATA_DIR=./data

PANEL_TOKEN=              # strong token if exposed
MASTER_KEY=               # encrypt site secrets in SQLite

# Optional first-run default site
CPA_BASE_URL=
CPA_MANAGEMENT_KEY=

WRITE_SITES_MODE=default  # or all_enabled
CPA_XAI_PATH=             # path to browser mint toolkit
```

### Workers & quota

```env
ENABLE_WORKERS=true
HEALTH_INTERVAL_SEC=300
REFRESH_INTERVAL_SEC=900
REFRESH_BEFORE_EXPIRY_SEC=3600

ENABLE_QUOTA_WORKER=true
QUOTA_INTERVAL_SEC=1800      # 30 min poll (not second-level realtime)
QUOTA_PARALLEL_WORKERS=4
ALERT_WARN_PCT=80
ALERT_CRITICAL_PCT=95
```

### Auto remint (host + Chrome)

```env
AUTO_REMINT=false            # true only if you accept browser popups
MINT_HEADLESS=false
REMINT_COOLDOWN_SEC=21600
REMINT_MAX_FAILURES=3
REMINT_CIRCUIT_OPEN_SEC=43200
REMINT_QUIET_HOURS_ENABLED=true
REMINT_QUIET_START_HOUR=0
REMINT_QUIET_END_HOUR=8
```

### Notifications

```env
ENABLE_DESKTOP_NOTIFY=false
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
ALERT_WEBHOOK_URL=
```

Also configurable in **面板 → 设置 → 远程告警** (values stored in DB can override env for notify channels).

### Backup

```env
ENABLE_BACKUP_WORKER=true
BACKUP_INTERVAL_SEC=86400
BACKUP_KEEP=14
```

---

## Panel tour

| Tab | Purpose |
|-----|---------|
| **总览** | Health cards, recommend, active site, recent events |
| **账号池** | Import, mint, refresh, upload, weekly %, site bindings |
| **用量 / 推荐** | Official weekly table + pick-best account |
| **中转站点** | CRUD, test connection, sync, push-all, set default |
| **设置** | Write mode, thresholds, Telegram, backup, export/import |

---

## Recommended workflow

1. **Add a relay site** (or bootstrap via `.env`) → **测试连接** → set default  
2. **Import** SuperGrok email/password pairs  
3. **Batch mint** (host) → OAuth JSON uploaded to the default site  
4. Leave **workers** on → access auto-refresh; quota polled on interval  
5. Wire **Telegram / desktop** → **测试通知**  
6. Use **推荐** to route traffic to accounts with the most remaining weekly quota  
7. New relay? Add site → set default → **推送全部** (or enable `all_enabled`)

---

## Alerts

| Event | Timing |
|-------|--------|
| Weekly **warn / critical** | After each quota sync (**default every 30 min**); only when level **rises** |
| Remint **success / circuit** | **Immediate** (event-driven) |
| Test notify | On demand (`POST /api/notify/test`) |

Quota is **near-real-time**, not second-level. Details and HTML samples: **[docs/ALERTS.md](docs/ALERTS.md)**

```bash
curl -s -X POST http://127.0.0.1:8787/api/notify/test
```

---

## API overview

When `PANEL_TOKEN` is set, send:

```http
X-Panel-Token: <token>
# or
Authorization: Bearer <token>
```

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/health` | Health (public) |
| GET | `/api/auth/check` | Token check (public) |
| GET | `/api/overview` | Dashboard payload |
| GET | `/api/accounts` | Accounts + site bindings |
| GET | `/api/usage` | Usage; `?refresh` `?weekly` `?sort=` |
| POST | `/api/usage/weekly` | Parallel weekly pull |
| GET | `/api/recommend` | Account recommendation |
| GET/POST/PATCH/DELETE | `/api/sites`… | Sites CRUD / default / test / sync / push-all |
| GET | `/api/adapters` | Adapter catalog + JSON schema |
| GET/PUT | `/api/settings` | Runtime settings |
| POST | `/api/export` | Export bundle |
| POST | `/api/import/bundle` | Import bundle |
| POST | `/api/sync` | Sync active site (`?site_id=`) |
| POST | `/api/accounts/{email}/upload` | Upload credential |
| POST | `/api/notify/test` | Test all notify channels |
| GET/POST | `/api/backups` | List / run backup |
| GET/POST | `/api/remint/circuits` · `/api/remint/reset` | Circuit status / clear |

---

## Project layout

```text
grok-credential-manager/
├── app/
│   ├── main.py              # FastAPI entry routes
│   ├── services.py          # Business logic
│   ├── workers.py           # Background jobs
│   ├── notify.py            # Desktop / Telegram / webhook
│   ├── weekly_quota.py      # Official weekly pool
│   ├── remint_guard.py      # Remint fuse
│   ├── backup.py
│   ├── adapters/            # Relay adapters
│   └── static/              # Web UI
├── docs/
│   ├── ARCHITECTURE.md
│   ├── ADAPTERS.md
│   ├── ALERTS.md
│   └── OPERATIONS.md
├── scripts/
│   ├── start.sh
│   └── smoke_test.py
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── requirements.txt
├── run.py
├── LICENSE
├── SECURITY.md
└── CONTRIBUTING.md
```

Runtime state lives in **`data/`** (gitignored): SQLite, auth cache, backups, logs.

---

## Documentation

| Doc | Topic |
|-----|--------|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Modules, workers, data flow |
| [docs/ADAPTERS.md](docs/ADAPTERS.md) | Relay adapters & extension |
| [docs/ALERTS.md](docs/ALERTS.md) | Thresholds, Telegram, styles |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Install, launchd, backup, ops |
| [SECURITY.md](SECURITY.md) | Hardening & vulnerability reports |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Dev setup & PR guide |
| [CHANGELOG.md](CHANGELOG.md) | Version history |

---

## Security

- Default bind: **localhost only**
- Do **not** commit `.env`, `data/`, tokens, or real account exports
- Use `PANEL_TOKEN` + TLS reverse proxy if exposed beyond loopback
- Rotate any bot token that ever appeared in chat or screenshots

See **[SECURITY.md](SECURITY.md)**.

---

## Contributing

PRs welcome — see **[CONTRIBUTING.md](CONTRIBUTING.md)**.

Please keep secrets out of patches and prefer small, reviewable changes.

---

## License

[MIT](LICENSE) © 2026 [aspinojony](https://github.com/aspinojony)

---

## Disclaimer

This tool manages **your own** SuperGrok / xAI credentials and optional third-party relays.  
Respect xAI and relay providers’ terms of service. The authors are not responsible for account bans, API changes, or misuse.
