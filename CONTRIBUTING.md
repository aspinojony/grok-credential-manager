# Contributing

Thanks for helping improve **Grok Credential Manager (GCM)**.

## Development setup

```bash
git clone https://github.com/aspinojony/grok-credential-manager.git
cd grok-credential-manager
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
python run.py
```

Open http://127.0.0.1:8787

## Project layout

| Path | Role |
|------|------|
| `app/main.py` | FastAPI routes |
| `app/services.py` | Business logic |
| `app/adapters/` | Relay / storage adapters |
| `app/workers.py` | Background jobs |
| `app/notify.py` | Desktop / Telegram / Webhook |
| `app/static/` | Web panel |
| `docs/` | Deep-dive docs |

## Coding guidelines

1. **No secrets in commits** — never commit `.env`, `data/`, tokens, or real account dumps.
2. Prefer small, focused PRs with a clear problem statement.
3. Match existing style: type hints where practical, Chinese UI copy is fine, English is fine for code comments.
4. New relay types: implement `AuthSiteAdapter` and register in `app/adapters/registry.py`. See [docs/ADAPTERS.md](docs/ADAPTERS.md).
5. Notifications: add templates in `app/notify.py` (`format_*`) and fan-out via `send_formatted`.

## Smoke test

```bash
python scripts/smoke_test.py
# or
curl -s http://127.0.0.1:8787/api/health
```

## Pull requests

- Describe **what** changed and **why**
- Link related issues
- Note any config / migration steps for operators
- Do not include personal paths, keys, or production DB files

## Issues

When filing bugs, include:

- OS / Python version
- GCM version (`APP_VERSION` or README badge)
- Steps to reproduce
- Relevant **redacted** logs from `data/*.log` (strip tokens)
