# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 2.x     | ✅ Yes    |
| < 2.0   | ❌ No     |

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security-sensitive bugs.

Prefer one of:

1. GitHub **Security Advisories** on this repository (private report)
2. Contact the maintainer via the GitHub profile linked on the repo

Include:

- Affected version / commit
- Reproduction steps
- Impact (token leak, auth bypass, RCE, etc.)
- Any suggested fix (optional)

We aim to acknowledge reports within a reasonable time and will coordinate disclosure after a fix is available.

## Hardening checklist (operators)

- [ ] Bind to `127.0.0.1` unless you intentionally expose the panel
- [ ] Set a strong `PANEL_TOKEN` if the service is reachable beyond localhost
- [ ] Set `MASTER_KEY` so site secrets are encrypted at rest in SQLite
- [ ] Never commit `.env`, `data/`, backups, or auth JSON exports
- [ ] Rotate Telegram bot tokens if they appear in chat / logs / screenshots
- [ ] Treat account passwords and OAuth tokens as production secrets
- [ ] Prefer reverse-proxy TLS if exposing beyond loopback

## What this project stores

| Data | Where | Notes |
|------|-------|-------|
| Account email / password | SQLite (`data/`) | Local only; protect the host |
| OAuth access / refresh | SQLite + optional `auth_cache/` | Can mint / refresh tokens |
| Site management keys | SQLite (encrypted if `MASTER_KEY` set) | Fernet |
| Telegram bot token | `.env` and/or SQLite settings | Panel masks display |

## Out of scope

- Abuse of third-party SuperGrok / xAI / relay APIs
- Credential theft caused by host compromise
- Browser automation CAPTCHA / anti-bot changes on external sites
