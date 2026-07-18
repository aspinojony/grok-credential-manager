# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Telegram / desktop **panel status alerts**: mid-relay sync failure, account `error`/`dead`/`unavailable`, worker tick crashes, plus recovery notices (edge-triggered, deduped)
- Panel **导入 Auth JSON**: paste or multi-file upload of register-machine `xai-*.json` into account pool + auth_cache, optional push to active relay (`POST /api/import/auth-json`, `/api/import/auth-json/files`)
- **Faster weekly quota refresh**: shared HTTP keep-alive client, higher default parallelism (8), skip fresh accounts in background worker, panel button no longer re-syncs entire CPA relay
- **Account type column**: classify SuperGrok / Free / Team from JWT `tier` + scopes; shown in account pool; `POST /api/accounts/classify-types` to re-detect
- **Free quota exhaust handling**: detect `subscription:free-usage-exhausted`, set status=`exhausted`, skip auto-remint (re-login cannot refill free tokens), soft 24h hold, deprioritize Free in recommend
- **Free quota automation**: auto-disable on exhaust + Telegram notify; after ~24h auto re-enable (only accounts we disabled); manual disable is not overridden
- **Auto free replenish**: when usable Free &lt; min, run local grok-register CLI batch, import auth JSON, optional upload; cooldown + daily cap + quiet hours (`ENABLE_AUTO_REGISTER`)

## [2.0.0] - 2026-07-18

### Added

- Multi-site relay adapters: CLIProxy management, local files, generic HTTP, webhook push
- Web panel: overview, account pool, weekly usage & recommend, sites, settings
- Official SuperGrok weekly quota via `GetGrokCreditsConfig`
- Alert fan-out: macOS desktop, Telegram (HTML templates), generic webhook
- Remint fuse: cooldown, max failures → circuit, quiet hours
- Automatic daily backup of SQLite + auth_cache
- Docker image + compose (UI / sync / refresh; mint on host)
- Export / import `gcm-export-v1` bundles
- Optional panel token + Fernet encryption for site secrets
- Docs: architecture, adapters, alerts, operations, security

### Changed

- Project positioned as reusable **Grok Credential Manager (GCM)** beyond a single CPA host

## [1.x] - prior

Internal single-site CPA manager iterations (not formally tagged).

[2.0.0]: https://github.com/aspinojony/grok-credential-manager/releases/tag/v2.0.0
