# Operations Guide

## Install (host)

```bash
git clone https://github.com/aspinojony/grok-credential-manager.git
cd grok-credential-manager
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# edit .env — at least PANEL_TOKEN if non-loopback; CPA_* optional
python run.py
```

Panel: http://127.0.0.1:8787

## Install (Docker)

```bash
cp .env.example .env
# set PANEL_TOKEN for any non-local exposure
docker compose up -d --build
```

Notes:

- Container image is for **sync / refresh / UI / quota**. Browser OAuth mint needs a **host** install with Chrome + `CPA_XAI_PATH`.
- Data volume: `gcm-data` → `/data`.

## First-time workflow

1. **中转站点** — add CLIProxy / local_files / HTTP / webhook, **测试连接**, set default  
2. **账号池** — import `email----password` or CSV  
3. **批量 Mint** (host + Chrome) — produce OAuth, upload to default site  
4. Enable workers (default) — auto refresh + weekly quota  
5. Configure **Telegram / desktop** under Settings; run **测试通知**  
6. Use **用量 / 推荐** to pick the healthiest account by remaining weekly quota  

## macOS launchd (example)

A production host may install a LaunchAgent that runs `scripts/start.sh`.

`scripts/start.sh` resolves the project root from its own location:

```bash
chmod +x scripts/start.sh
# then point launchd ProgramArguments to that script
```

Logs typically go under `data/*.log` if redirected by launchd.

Reload example:

```bash
launchctl kickstart -k "gui/$(id -u)/ai.jony.cpa-manager"
```

(Label name is local to your machine; adjust as needed.)

## Backup & restore

- Automatic: `ENABLE_BACKUP_WORKER=true`, daily zip in `data/backups/`, keep `BACKUP_KEEP`.
- Manual: panel button or `POST /api/backups`.
- Restore: stop process → extract zip over `data/` carefully → restart.

## Export / migrate

- Settings → export `gcm-export-v1` JSON.
- Default export **redacts** site secrets and passwords.
- Full migration: include secrets, then import on the new host and set `MASTER_KEY` consistently if you rely on encryption.

## Common issues

| Symptom | Check |
|---------|--------|
| Panel asks for token | `PANEL_TOKEN` set; send `X-Panel-Token` header |
| Telegram false on test | Bot token, chat id, user must `/start` the bot |
| Quota always fail | Access token expired → refresh; network to xAI |
| Remint never runs | `AUTO_REMINT=true`, not in quiet hours, circuit not open |
| Mint browser fails | Chrome path, `CPA_XAI_PATH`, headless/proxy settings |
| Dual-site token thrash | Same email on two relays with refresh — keep one owner |

## Updating

```bash
git pull
source .venv/bin/activate
pip install -r requirements.txt
# restart process / launchd / docker compose
```
