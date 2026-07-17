# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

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
