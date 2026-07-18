# Alerts & Notifications

GCM can notify you when weekly SuperGrok quota crosses thresholds, when auto-remint succeeds, when the remint circuit opens, and when **panel health / account status** changes (sync fail, dead accounts, worker crashes).

## Channels

| Channel | Config | Notes |
|---------|--------|-------|
| macOS desktop | `ENABLE_DESKTOP_NOTIFY=true` | Requires `osascript` (Darwin) |
| Telegram | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` | HTML-styled messages |
| Webhook | `ALERT_WEBHOOK_URL` | JSON POST `{source,title,body,level,extra,ts}` |

Panel **设置 → 远程告警** can override token / chat / webhook without editing `.env`.

## Quota thresholds

| Level | Default | Meaning |
|-------|---------|---------|
| warn | `ALERT_WARN_PCT=80` | Weekly pool usage ≥ 80% |
| critical | `ALERT_CRITICAL_PCT=95` | Weekly pool usage ≥ 95% |

### Timing (not second-level realtime)

- Quota is polled every `QUOTA_INTERVAL_SEC` (**default 1800 = 30 minutes**).
- Background polls use `force=false` and skip accounts fresher than `QUOTA_MIN_AGE_SEC` (**default 300s**).
- Manual panel **刷新周额度** uses `POST /api/usage/weekly?force=true` (full re-fetch, no CPA auth-file sync).
- Parallel pulls: `QUOTA_PARALLEL_WORKERS` (default 8) + shared HTTP keep-alive client.
- Notifications fire only when the stored level **rises** (dedupe key `alert_level:{email}`).
- Same level is **not** re-sent every poll.
- When usage recovers below thresholds, level resets to `ok` so a future spike can notify again.

For nearer-real-time:

```env
QUOTA_INTERVAL_SEC=300   # 5 minutes
QUOTA_PARALLEL_WORKERS=8
QUOTA_MIN_AGE_SEC=120
```

## Panel status alerts (health worker)

Polled every `HEALTH_INTERVAL_SEC` (**default 300 = 5 minutes**). Edge-triggered via `settings_kv` keys `status_alert:*` (only on ok→bad or bad→ok).

| Event | When | Level |
|-------|------|-------|
| 中转同步告警 | Health `sync_from_cpa` throws / fails | critical |
| 中转同步恢复 | Sync succeeds again after a failure | info |
| 账号状态告警 | Enabled account becomes `error` / `dead` / `unavailable` | critical / warn |
| 账号状态恢复 | Account returns to `active` / `unknown` | info |
| 后台任务告警 | Any worker tick raises uncaught exception | error |
| 后台任务恢复 | That worker succeeds on a later tick | info |
| 免费额度耗尽 | Relay `subscription:free-usage-exhausted` | warn — **auto-disable**, skip remint, Telegram once |
| 免费号恢复启用 | ~24h hold expired (`quota_hold`) | info — auto re-enable if we disabled it |

### Free quota automation

When CPA reports free-tier model limit (`free-usage-exhausted`):

1. Status → `exhausted` (not treated as auth failure)
2. Auto **disable** the account (scheduling stops picking it)
3. Soft hold **24h** (`FREE_QUOTA_HOLD_SEC`) — no auto-remint
4. Telegram / desktop notify once per exhaust cycle
5. Health worker re-enables after hold expires (only if auto-disabled; manual disable is respected)

Same status is **not** re-sent every poll. Recovery messages are sent once when the condition clears.

## Message styles

Templates live in `app/notify.py`:

| Function | When |
|----------|------|
| `format_quota_alert` | Weekly usage warn / critical |
| `format_remint_success` | Auto remint OK |
| `format_remint_circuit` | Consecutive failures → circuit open |
| `format_status_alert` / `format_status_recovered` | Sync / account / worker status edges |
| `format_test_notify` | `POST /api/notify/test` |
| `format_backup_done` | Optional backup notice |

Telegram uses `parse_mode=HTML` with emoji headers, progress bar, and Asia/Shanghai timestamps.

Example (critical):

```text
🔴 GCM · 额度严重
━━━━━━━━━━━━
📧 account@example.com
📊 已用 97.1% · 剩余 2.9%
██████████
🔄 周期重置: 07-20 20:00
💡 额度即将耗尽，建议切换账号或 remint。
🕐 2026-07-18 01:55
```

## Telegram setup

1. Talk to [@BotFather](https://t.me/BotFather), create a bot, copy the token.
2. Start a chat with your bot (`/start`).
3. Get your `chat_id` (e.g. via `getUpdates` after messaging the bot).
4. Put token + chat id in `.env` or the panel.
5. Click **测试通知** or:

```bash
curl -s -X POST http://127.0.0.1:8787/api/notify/test
```

Expected:

```json
{
  "desktop": true,
  "telegram": true,
  "webhook": false,
  "telegram_configured": true,
  "style": "v2-html"
}
```

## Remint safety (related)

| Setting | Default | Effect |
|---------|---------|--------|
| `REMINT_COOLDOWN_SEC` | 21600 (6h) | Min gap between auto remints per account |
| `REMINT_MAX_FAILURES` | 3 | Failures before circuit opens |
| `REMINT_CIRCUIT_OPEN_SEC` | 43200 (12h) | Pause duration |
| Quiet hours | 00:00–08:00 local | No auto remint during night |

Circuit open **always notifies** (critical style).
