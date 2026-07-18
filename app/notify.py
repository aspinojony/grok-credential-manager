"""Notifications: macOS desktop + Telegram + generic webhook.

Telegram messages use HTML parse_mode for structured, readable alerts.
"""

from __future__ import annotations

import html
import platform
import shutil
import subprocess
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .config import get_settings
from .db import get_kv, log_event, set_kv

_TZ = ZoneInfo("Asia/Shanghai")


# ── helpers ──────────────────────────────────────────────────────────


def _now_str() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M")


def _escape_applescript(text: str) -> str:
    return (
        str(text or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", " ")
        .replace("\r", " ")
    )


def _h(text: Any) -> str:
    """HTML-escape for Telegram."""
    return html.escape(str(text if text is not None else ""), quote=False)


def _bar(pct: float | None, width: int = 10) -> str:
    """Simple text progress bar, e.g. ██████░░░░ 60%."""
    if pct is None:
        return "—"
    try:
        p = max(0.0, min(100.0, float(pct)))
    except (TypeError, ValueError):
        return "—"
    filled = int(round(p / 100.0 * width))
    filled = max(0, min(width, filled))
    return "█" * filled + "░" * (width - filled)


def _fmt_pct(v: Any) -> str:
    if v is None:
        return "—"
    try:
        return f"{float(v):.1f}%"
    except (TypeError, ValueError):
        return str(v)


def _fmt_period_end(period_end: str | None) -> str:
    if not period_end:
        return "—"
    s = str(period_end).strip()
    # already human-readable?
    if len(s) >= 16 and "T" not in s:
        return s[:16]
    try:
        # ISO or similar
        cleaned = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            return dt.strftime("%m-%d %H:%M")
        return dt.astimezone(_TZ).strftime("%m-%d %H:%M")
    except Exception:
        return s[:20]


# ── message templates ───────────────────────────────────────────────


def format_quota_alert(
    *,
    email: str,
    level: str,
    usage_percent: Any = None,
    remaining_percent: Any = None,
    period_end: str = "",
    message: str = "",
) -> dict[str, str]:
    """Structured weekly-quota alert for desktop + Telegram."""
    is_crit = level == "critical"
    emoji = "🔴" if is_crit else "🟠"
    level_cn = "严重" if is_crit else "警告"
    usage = _fmt_pct(usage_percent)
    remain = _fmt_pct(remaining_percent)
    bar = _bar(float(usage_percent) if usage_percent is not None else None)
    period = _fmt_period_end(period_end)
    tip = (
        "额度即将耗尽，建议切换账号或 remint。"
        if is_crit
        else "请关注用量，必要时准备备用账号。"
    )

    title = f"GCM 额度{level_cn}"
    subtitle = email
    # desktop / plain body
    body = (
        f"已用 {usage} · 剩余 {remain}\n"
        f"{bar}\n"
        f"周期重置: {period}\n"
        f"{tip}"
    )
    # Telegram HTML
    tg = (
        f"{emoji} <b>GCM · 额度{level_cn}</b>\n"
        f"━━━━━━━━━━━━\n"
        f"📧 <code>{_h(email)}</code>\n"
        f"📊 已用 <b>{_h(usage)}</b> · 剩余 <b>{_h(remain)}</b>\n"
        f"<code>{_h(bar)}</code>\n"
        f"🔄 周期重置: {_h(period)}\n"
        f"💡 {_h(tip)}\n"
        f"🕐 {_h(_now_str())}"
    )
    if message and message not in body:
        # keep extra detail only in plain if needed
        pass
    return {
        "title": title,
        "subtitle": subtitle,
        "body": body,
        "telegram": tg,
        "level": level if level in ("warn", "critical", "info", "error") else "warn",
    }


def format_remint_success(*, email: str, detail: str = "") -> dict[str, str]:
    title = "GCM Remint 成功"
    body = detail or f"{email} 已重新 mint 并上传"
    tg = (
        f"✅ <b>GCM · 自动 Remint 成功</b>\n"
        f"━━━━━━━━━━━━\n"
        f"📧 <code>{_h(email)}</code>\n"
        f"✨ {_h(body)}\n"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": email,
        "body": body,
        "telegram": tg,
        "level": "info",
    }


def format_remint_circuit(
    *,
    email: str,
    fail_count: Any = 0,
    open_hours: Any = 12,
    error: str = "",
) -> dict[str, str]:
    title = "GCM Remint 熔断"
    body = (
        f"连续失败 {fail_count} 次，已暂停自动 remint ~{open_hours}h。\n"
        f"错误: {(error or '')[:200]}"
    )
    err_line = f"\n⚠️ <code>{_h((error or '')[:180])}</code>" if error else ""
    tg = (
        f"⛔ <b>GCM · Remint 熔断</b>\n"
        f"━━━━━━━━━━━━\n"
        f"📧 <code>{_h(email)}</code>\n"
        f"🔁 连续失败: <b>{_h(fail_count)}</b> 次\n"
        f"⏸ 暂停自动 remint ≈ <b>{_h(open_hours)}h</b>\n"
        f"💡 可在面板「设置」清除熔断后重试"
        f"{err_line}\n"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": email,
        "body": body,
        "telegram": tg,
        "level": "critical",
    }


def format_remint_skipped(*, email: str, reason: str) -> dict[str, str]:
    """Optional soft notice — usually not sent to avoid noise."""
    title = "GCM Remint 跳过"
    body = reason or "跳过自动 remint"
    tg = (
        f"ℹ️ <b>GCM · Remint 跳过</b>\n"
        f"━━━━━━━━━━━━\n"
        f"📧 <code>{_h(email)}</code>\n"
        f"💬 {_h(body)}\n"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": email,
        "body": body,
        "telegram": tg,
        "level": "info",
    }


def format_test_notify() -> dict[str, str]:
    title = "GCM 测试通知"
    body = "告警通道连通性测试 — 可忽略"
    tg = (
        f"🧪 <b>GCM · 测试通知</b>\n"
        f"━━━━━━━━━━━━\n"
        f"通道连通正常，收到此消息即可。\n"
        f"📱 Desktop / ✈️ Telegram / 🔗 Webhook\n"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": "test",
        "body": body,
        "telegram": tg,
        "level": "info",
    }


def format_backup_done(*, name: str = "", size_kb: Any = 0, keep: Any = 0) -> dict[str, str]:
    title = "GCM 备份完成"
    body = f"{name or 'backup'} · {size_kb} KB"
    tg = (
        f"💾 <b>GCM · 自动备份完成</b>\n"
        f"━━━━━━━━━━━━\n"
        f"📦 <code>{_h(name or 'backup')}</code>\n"
        f"📐 大小: {_h(size_kb)} KB\n"
        f"🗂 保留: 最近 {_h(keep)} 份\n"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": "backup",
        "body": body,
        "telegram": tg,
        "level": "info",
    }


def format_status_alert(
    *,
    kind: str,
    summary: str,
    detail: str = "",
    email: str = "",
    level: str = "warn",
) -> dict[str, str]:
    """Panel / health / account status alert (not quota)."""
    is_crit = level in ("critical", "error")
    emoji = "🔴" if is_crit else "🟠"
    kind_cn = {
        "sync_error": "中转同步",
        "account_bad": "账号状态",
        "worker_error": "后台任务",
        "remote_error": "远端异常",
    }.get(kind, "状态")
    title = f"GCM {kind_cn}告警"
    body_lines = [summary or kind_cn]
    if email:
        body_lines.append(email)
    if detail:
        body_lines.append(str(detail)[:300])
    body = "\n".join(body_lines)

    email_line = f"📧 <code>{_h(email)}</code>\n" if email else ""
    detail_line = f"⚠️ <code>{_h(str(detail)[:220])}</code>\n" if detail else ""
    tg = (
        f"{emoji} <b>GCM · {kind_cn}告警</b>\n"
        f"━━━━━━━━━━━━\n"
        f"{email_line}"
        f"💬 {_h(summary or kind_cn)}\n"
        f"{detail_line}"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": email or kind,
        "body": body,
        "telegram": tg,
        "level": "critical" if is_crit else "warn",
    }


def format_status_recovered(
    *,
    kind: str,
    summary: str,
    email: str = "",
) -> dict[str, str]:
    kind_cn = {
        "sync_error": "中转同步",
        "account_bad": "账号状态",
        "worker_error": "后台任务",
        "remote_error": "远端异常",
        "free_quota": "免费额度",
    }.get(kind, "状态")
    title = f"GCM {kind_cn}恢复"
    body = summary or f"{kind_cn}已恢复正常"
    if email:
        body = f"{email}\n{body}"
    email_line = f"📧 <code>{_h(email)}</code>\n" if email else ""
    tg = (
        f"✅ <b>GCM · {kind_cn}恢复</b>\n"
        f"━━━━━━━━━━━━\n"
        f"{email_line}"
        f"💬 {_h(summary or body)}\n"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": email or kind,
        "body": body,
        "telegram": tg,
        "level": "info",
    }


def format_free_quota_exhausted(
    *,
    email: str,
    detail: str = "",
    hold_hours: Any = 24,
    auto_disabled: bool = True,
) -> dict[str, str]:
    """Notify when a free-tier account hits rolling usage limit."""
    title = "GCM 免费额度耗尽"
    body = (
        f"{email}\n"
        f"Free 日限额已用尽，已跳过 remint"
        f"{'，并自动禁用' if auto_disabled else ''}。\n"
        f"约 {hold_hours}h 后可自动恢复启用。\n"
        f"{(detail or '')[:200]}"
    )
    disable_line = "⏸ 已自动禁用该号，请改用 SuperGrok\n" if auto_disabled else ""
    detail_line = ""
    if detail:
        detail_line = "⚠️ <code>" + _h(str(detail)[:200]) + "</code>\n"
    tg = (
        f"🟠 <b>GCM · 免费额度耗尽</b>\n"
        f"━━━━━━━━━━━━\n"
        f"📧 <code>{_h(email)}</code>\n"
        f"💬 Free 模型日限额已用尽（滚动 24h）\n"
        f"⛔ 已跳过自动 remint（重新登录无效）\n"
        f"{disable_line}"
        f"⏳ 约 <b>{_h(hold_hours)}h</b> 后可自动重新启用\n"
        f"{detail_line}"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": email,
        "body": body,
        "telegram": tg,
        "level": "warn",
    }


def format_free_quota_reenabled(
    *,
    email: str,
    reason: str = "冷却结束",
) -> dict[str, str]:
    title = "GCM 免费号已恢复"
    body = f"{email}\n{reason}，已自动重新启用 Free 账号。"
    tg = (
        f"✅ <b>GCM · 免费号已恢复启用</b>\n"
        f"━━━━━━━━━━━━\n"
        f"📧 <code>{_h(email)}</code>\n"
        f"💬 {_h(reason)}\n"
        f"▶️ 已自动重新启用，可再次参与调度\n"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": email,
        "body": body,
        "telegram": tg,
        "level": "info",
    }


def format_auto_register_result(
    *,
    ok: bool,
    reason: str,
    batch: Any = 0,
    free_usable: Any = None,
    target_free: Any = None,
    detail: str = "",
) -> dict[str, str]:
    title = "GCM 自动补号" + ("成功" if ok else "失败/跳过")
    body = f"{reason}\nbatch={batch} free_usable={free_usable} target={target_free}\n{detail}"
    emoji = "✅" if ok else "🟠"
    tg = (
        f"{emoji} <b>GCM · 自动补号</b>\n"
        f"━━━━━━━━━━━━\n"
        f"💬 {_h(reason)}\n"
        f"📦 批次: <b>{_h(batch)}</b>\n"
        f"📊 Free 可用: {_h(free_usable)} / 目标 {_h(target_free)}\n"
        f"{('📝 ' + _h(detail[:200]) + chr(10)) if detail else ''}"
        f"🕐 {_h(_now_str())}"
    )
    return {
        "title": title,
        "subtitle": "auto-register",
        "body": body,
        "telegram": tg,
        "level": "info" if ok else "warn",
    }


# ── channel senders ──────────────────────────────────────────────────


def desktop_notify(title: str, body: str, *, subtitle: str = "") -> bool:
    """Show a macOS notification. Returns True if the command was launched."""
    settings = get_settings()
    enabled = settings.enable_desktop_notify
    kv = get_kv("enable_desktop_notify", "")
    if kv != "":
        enabled = kv in ("1", "true", "yes")
    if not enabled:
        return False
    if platform.system() != "Darwin":
        return False
    if not shutil.which("osascript"):
        return False
    title_s = _escape_applescript(title)
    body_s = _escape_applescript(body)
    sub_s = _escape_applescript(subtitle)
    if sub_s:
        script = (
            f'display notification "{body_s}" with title "{title_s}" subtitle "{sub_s}"'
        )
    else:
        script = f'display notification "{body_s}" with title "{title_s}"'
    try:
        subprocess.run(
            ["osascript", "-e", script],
            check=False,
            capture_output=True,
            timeout=5,
        )
        return True
    except Exception as exc:
        log_event(f"desktop notify failed: {exc}", level="warn", source="notify")
        return False


def _telegram_config() -> tuple[str, str]:
    settings = get_settings()
    token = (get_kv("telegram_bot_token", "") or settings.telegram_bot_token or "").strip()
    chat = (get_kv("telegram_chat_id", "") or settings.telegram_chat_id or "").strip()
    return token, chat


def _webhook_url() -> str:
    settings = get_settings()
    return (get_kv("alert_webhook_url", "") or settings.alert_webhook_url or "").strip()


def telegram_notify(text: str, *, parse_mode: str = "HTML") -> bool:
    token, chat = _telegram_config()
    if not token or not chat:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload: dict[str, Any] = {
        "chat_id": chat,
        "text": (text or "")[:4000],
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(url, json=payload)
        if resp.status_code >= 400:
            # fallback: retry without parse_mode if HTML failed
            if parse_mode:
                log_event(
                    f"telegram HTML failed HTTP {resp.status_code}, retry plain",
                    level="warn",
                    source="notify",
                )
                return telegram_notify(text, parse_mode="")
            log_event(
                f"telegram notify HTTP {resp.status_code}: {resp.text[:200]}",
                level="warn",
                source="notify",
            )
            return False
        return True
    except Exception as exc:
        log_event(f"telegram notify failed: {exc}", level="warn", source="notify")
        return False


def webhook_notify(
    title: str,
    body: str,
    *,
    level: str = "info",
    extra: dict | None = None,
) -> bool:
    url = _webhook_url()
    if not url:
        return False
    payload = {
        "source": "gcm",
        "title": title,
        "body": body,
        "level": level,
        "extra": extra or {},
        "ts": _now_str(),
    }
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(url, json=payload)
        if resp.status_code >= 400:
            log_event(
                f"webhook notify HTTP {resp.status_code}: {resp.text[:200]}",
                level="warn",
                source="notify",
            )
            return False
        return True
    except Exception as exc:
        log_event(f"webhook notify failed: {exc}", level="warn", source="notify")
        return False


def send_alert(
    title: str,
    body: str,
    *,
    level: str = "warn",
    subtitle: str = "",
    email: str = "",
    force_channels: bool = True,
    telegram_text: str | None = None,
) -> dict[str, bool]:
    """Fan-out to all configured channels.

    If telegram_text is provided (HTML), use it for Telegram; otherwise build plain text.
    """
    plain = f"{title}\n{body}"
    if subtitle:
        plain = f"{title}\n{subtitle}\n{body}"
    if email and email not in plain:
        plain = f"{title}\n{email}\n{body}"

    tg_payload = telegram_text if telegram_text else _h(plain)
    # if plain fallback, wrap lightly so it still looks ok in HTML mode
    if not telegram_text:
        tg_payload = (
            f"<b>{_h(title)}</b>\n"
            + (f"<code>{_h(email or subtitle)}</code>\n" if (email or subtitle) else "")
            + _h(body)
        )

    results = {
        "desktop": desktop_notify(title, body, subtitle=subtitle or email),
        "telegram": telegram_notify(tg_payload, parse_mode="HTML"),
        "webhook": webhook_notify(
            title,
            body,
            level=level,
            extra={"email": email, "subtitle": subtitle},
        ),
    }
    if any(results.values()):
        log_event(
            f"alert sent channels={[k for k, v in results.items() if v]} {title}",
            level="warn" if level in ("warn", "error", "critical") else "info",
            source="notify",
            email=email,
        )
    elif force_channels:
        log_event(
            f"alert (no channel): {title} — {body[:200]}",
            level="warn",
            source="notify",
            email=email,
        )
    return results


def send_formatted(msg: dict[str, str], *, email: str = "") -> dict[str, bool]:
    """Send a pre-built template dict from format_* helpers."""
    return send_alert(
        msg.get("title") or "GCM",
        msg.get("body") or "",
        level=msg.get("level") or "info",
        subtitle=msg.get("subtitle") or email,
        email=email or msg.get("subtitle") or "",
        telegram_text=msg.get("telegram"),
    )


def _level_rank(level: str) -> int:
    return {"ok": 0, "warn": 1, "critical": 2}.get(level or "ok", 0)


def maybe_notify_alerts(alerts: list[dict[str, Any]]) -> int:
    """Notify only when alert level rises for an account (deduped via settings_kv)."""
    if not alerts:
        return 0
    settings = get_settings()
    has_desktop = settings.enable_desktop_notify or get_kv("enable_desktop_notify", "") in (
        "1",
        "true",
        "yes",
    )
    token, chat = _telegram_config()
    has_remote = bool(token and chat) or bool(_webhook_url())
    if not has_desktop and not has_remote:
        return 0

    sent = 0
    for a in alerts:
        email = str(a.get("email") or "")
        level = str(a.get("level") or "warn")
        if not email or level not in ("warn", "critical"):
            continue
        key = f"alert_level:{email}"
        prev = get_kv(key, "ok")
        if _level_rank(level) <= _level_rank(prev):
            continue
        msg = format_quota_alert(
            email=email,
            level=level,
            usage_percent=a.get("usage_percent"),
            remaining_percent=a.get("remaining_percent"),
            period_end=str(a.get("period_end") or ""),
            message=str(a.get("message") or ""),
        )
        results = send_formatted(msg, email=email)
        if any(results.values()):
            sent += 1
            set_kv(key, level)
    return sent


def clear_alert_level_if_recovered(email: str, level: str = "ok") -> None:
    set_kv(f"alert_level:{email.strip().lower()}", level or "ok")


def _channels_ready() -> bool:
    settings = get_settings()
    has_desktop = settings.enable_desktop_notify or get_kv("enable_desktop_notify", "") in (
        "1",
        "true",
        "yes",
    )
    token, chat = _telegram_config()
    has_remote = bool(token and chat) or bool(_webhook_url())
    return bool(has_desktop or has_remote)


def notify_status_change(
    *,
    key: str,
    bad: bool,
    kind: str,
    summary: str,
    detail: str = "",
    email: str = "",
    level: str = "warn",
    notify_recover: bool = True,
) -> bool:
    """Dedupe status transitions via settings_kv.

    Stores ``status_alert:{key}`` as ``ok`` or ``bad``. Sends only on edge
    transitions (ok→bad, and optionally bad→ok).
    """
    if not key:
        return False
    if not _channels_ready():
        return False

    kv_key = f"status_alert:{key.strip()}"
    prev = (get_kv(kv_key, "ok") or "ok").strip().lower()
    if prev not in ("ok", "bad"):
        prev = "ok"
    now = "bad" if bad else "ok"

    if now == prev:
        return False

    if now == "bad":
        msg = format_status_alert(
            kind=kind,
            summary=summary,
            detail=detail,
            email=email,
            level=level,
        )
        results = send_formatted(msg, email=email)
        if any(results.values()):
            set_kv(kv_key, "bad")
            return True
        return False

    # recovery
    set_kv(kv_key, "ok")
    if not notify_recover:
        return False
    msg = format_status_recovered(kind=kind, summary=summary, email=email)
    results = send_formatted(msg, email=email)
    return any(results.values())


def evaluate_health_status_alerts(
    *,
    sync_ok: bool | None = None,
    sync_error: str = "",
    remote_files: Any = None,
    bad_accounts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate panel health snapshot and fan-out status notifications.

    Pass ``sync_ok`` only from the health worker. Account recoveries are handled
    separately via ``evaluate_account_recoveries``.
    """
    sent: list[str] = []
    bad_accounts = bad_accounts or []

    # 1) remote / site sync (only when explicitly reported)
    if sync_ok is not None:
        if notify_status_change(
            key="sync",
            bad=not sync_ok,
            kind="sync_error",
            summary=(
                f"中转同步失败 · remote={remote_files}"
                if not sync_ok
                else f"中转同步恢复 · remote={remote_files}"
            ),
            detail=sync_error if not sync_ok else "",
            level="critical",
            notify_recover=True,
        ):
            sent.append("sync")

    # 2) per-account bad status (error / dead / unavailable)
    for row in bad_accounts:
        email = str(row.get("email") or "").strip().lower()
        if not email:
            continue
        status = str(row.get("status") or "error")
        err = str(row.get("last_error") or row.get("cpa_status") or "")[:200]
        if notify_status_change(
            key=f"account:{email}",
            bad=True,
            kind="account_bad",
            summary=f"账号状态异常: {status}",
            detail=err,
            email=email,
            level="critical" if status in ("error", "dead") else "warn",
            notify_recover=True,
        ):
            sent.append(f"account:{email}")

    return {"sent": sent, "count": len(sent)}


def notify_worker_status(*, name: str, error: str = "") -> bool:
    """Edge-triggered worker failure / recovery alerts."""
    if not name:
        return False
    if error:
        return notify_status_change(
            key=f"worker:{name}",
            bad=True,
            kind="worker_error",
            summary=f"worker「{name}」执行失败",
            detail=str(error)[:300],
            level="error",
            notify_recover=True,
        )
    return notify_status_change(
        key=f"worker:{name}",
        bad=False,
        kind="worker_error",
        summary=f"worker「{name}」已恢复",
        notify_recover=True,
    )


def evaluate_account_recoveries(healthy_emails: list[str]) -> int:
    """Mark accounts as recovered when they return to a healthy status."""
    n = 0
    for email in healthy_emails:
        email = str(email or "").strip().lower()
        if not email:
            continue
        kv_key = f"status_alert:account:{email}"
        prev = (get_kv(kv_key, "ok") or "ok").strip().lower()
        if prev != "bad":
            continue
        if notify_status_change(
            key=f"account:{email}",
            bad=False,
            kind="account_bad",
            summary="账号状态已恢复 active",
            email=email,
            notify_recover=True,
        ):
            n += 1
    return n


def test_notify_channels() -> dict[str, Any]:
    """Send a styled test message on each configured channel."""
    msg = format_test_notify()
    results = send_formatted(msg, email="")
    token, chat = _telegram_config()
    return {
        "desktop": results.get("desktop"),
        "telegram": results.get("telegram"),
        "webhook": results.get("webhook"),
        "telegram_configured": bool(token and chat),
        "webhook_configured": bool(_webhook_url()),
        "style": "v2-html",
    }
