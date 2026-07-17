# Architecture

## Overview

GCM is a local-first **credential pool manager** for SuperGrok / xAI OAuth accounts:

```text
┌─────────────────────────────────────────────────────────────┐
│                     Web Panel (static/)                      │
│           Overview · Accounts · Usage · Sites · Settings     │
└────────────────────────────┬────────────────────────────────┘
                             │ HTTP JSON
┌────────────────────────────▼────────────────────────────────┐
│                      FastAPI (main.py)                       │
│         Auth gate · CRUD · ops endpoints · export            │
└──────────┬──────────────┬──────────────────┬────────────────┘
           │              │                  │
   ┌───────▼──────┐ ┌─────▼──────┐  ┌────────▼────────┐
   │  services.py │ │ workers.py │  │   notify.py     │
   │  business    │ │ background │  │ desktop/TG/hook │
   └───────┬──────┘ └─────┬──────┘  └─────────────────┘
           │              │
   ┌───────▼──────────────▼───────────────────────────────────┐
   │ SQLite (data/cpa_manager.db) + optional auth_cache/       │
   └───────┬──────────────────────────────────────────────────┘
           │ adapters
   ┌───────▼──────────────────────────────────────────────────┐
   │ cliproxy · local_files · generic_http · webhook_push      │
   └───────┬──────────────────────────────────────────────────┘
           │
   ┌───────▼──────────┐     ┌─────────────────┐
   │  Relay / CPA     │     │ xAI OAuth +     │
   │  management API  │     │ GetGrokCredits  │
   └──────────────────┘     └─────────────────┘
```

## Core modules

| Module | Responsibility |
|--------|----------------|
| `accounts.py` | Account CRUD, password storage helpers |
| `token_ops.py` / mint path | OAuth mint via browser automation (`CPA_XAI_PATH`) |
| `weekly_quota.py` | Parse SuperGrok weekly credit config (gRPC-Web) |
| `remint_guard.py` | Cooldown, failure circuit, quiet hours |
| `backup.py` | Zip DB + auth_cache, retention |
| `sites.py` | Multi-site registry |
| `crypto.py` | Fernet encrypt for site secrets |
| `db.py` | SQLite schema, events, jobs, KV settings |

## Background workers

Enabled with `ENABLE_WORKERS=true` (default):

| Worker | Default interval | Job |
|--------|------------------|-----|
| Health | 5 min | Soft health / status |
| Refresh | 15 min | Refresh access tokens nearing expiry |
| Quota | 30 min | Pull weekly usage → evaluate alerts |
| Remint | with refresh loop | Auto remint bad accounts (if `AUTO_REMINT`) |
| Backup | 24 h | Snapshot DB + cache |

## Alert flow

```text
quota worker → sync_weekly_quota_all(notify=True)
            → usage_overview() builds alerts (warn/critical)
            → maybe_notify_alerts()
                 only if level rises (ok→warn, warn→critical)
            → send_formatted() → desktop + Telegram + webhook
```

Remint success / circuit open fires **immediately** (event-driven), not on the quota timer.

## Data on disk

```text
data/
  cpa_manager.db          # primary store
  auth_cache/             # optional minted JSON snapshots
  backups/                # zip archives
  export/                 # manual exports
  *.log                   # launchd / process logs
```

All of `data/` is gitignored.

## Security model

- Loopback by default (`HOST=127.0.0.1`)
- Optional `PANEL_TOKEN` for API / UI
- Site management keys encrypted when `MASTER_KEY` is set
- Runtime overrides for Telegram / thresholds can live in SQLite `settings_kv` (panel UI)
