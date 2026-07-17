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
