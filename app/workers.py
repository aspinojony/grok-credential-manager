"""Background health / refresh / remint / quota / backup workers."""

from __future__ import annotations

import threading
import time
from typing import Callable

from . import accounts as acct
from .backup import maybe_auto_backup
from .config import get_settings
from .db import log_event
from .notify import (
    evaluate_account_recoveries,
    evaluate_health_status_alerts,
    format_remint_circuit,
    format_remint_success,
    notify_worker_status,
    send_formatted,
)
from .remint_guard import (
    can_auto_remint,
    record_remint_attempt,
    record_remint_failure,
    record_remint_success,
)
from .auto_register import run_auto_register
from .services import (
    mint_account,
    process_free_quota_reenables,
    refresh_account,
    sync_from_cpa,
    sync_weekly_quota_all,
)

_stop = threading.Event()
_threads: list[threading.Thread] = []


def _loop(name: str, interval_getter: Callable[[], int], fn: Callable[[], None]) -> None:
    while not _stop.is_set():
        try:
            fn()
            try:
                notify_worker_status(name=name, error="")
            except Exception:
                pass
        except Exception as exc:
            log_event(f"worker {name} error: {exc}", level="error", source="worker")
            try:
                notify_worker_status(name=name, error=str(exc)[:400])
            except Exception:
                pass
        # sleep in small chunks for fast shutdown
        total = max(int(interval_getter()), 30)
        for _ in range(total):
            if _stop.is_set():
                break
            time.sleep(1)


def _health_once() -> None:
    sync_ok = True
    sync_error = ""
    remote_files = None
    try:
        result = sync_from_cpa()
        remote_files = result.get("remote_files")
        log_event(
            f"health sync remote={remote_files}",
            source="worker-health",
        )
    except Exception as exc:
        sync_ok = False
        sync_error = str(exc)[:400]
        log_event(
            f"health sync failed: {exc}",
            level="error",
            source="worker-health",
        )

    # Status Telegram: sync fail / account dead / recoveries (deduped)
    try:
        enabled = list(acct.list_accounts(enabled=True) or [])
        bad = [
            r
            for r in enabled
            if str(r.get("status") or "") in ("error", "dead", "unavailable")
            # exhausted = free quota, not auth failure — skip noisy "账号状态异常" spam
        ]
        healthy = [
            str(r.get("email") or "")
            for r in enabled
            if str(r.get("status") or "") in ("active", "unknown")
        ]
        evaluate_health_status_alerts(
            sync_ok=sync_ok,
            sync_error=sync_error,
            remote_files=remote_files,
            bad_accounts=bad,
        )
        evaluate_account_recoveries(healthy)
    except Exception as exc:
        log_event(f"status alert pass failed: {exc}", level="warn", source="worker-health")

    # Re-enable free accounts whose 24h exhaust hold has expired
    try:
        re = process_free_quota_reenables()
        if re.get("count"):
            log_event(
                f"free quota auto re-enabled {re.get('count')}: {', '.join(re.get('reenabled') or [])}",
                source="worker-health",
            )
    except Exception as exc:
        log_event(f"free quota re-enable pass failed: {exc}", level="warn", source="worker-health")

    settings = get_settings()
    if not settings.auto_remint:
        return
    # remint dead accounts that still have passwords (guarded)
    # NOTE: free-usage-exhausted is status=exhausted — remint will NOT help; skip.
    from .db import get_kv
    from .quota_errors import is_free_usage_exhausted

    import time as _t

    for row in acct.list_accounts(enabled=True):
        status = str(row.get("status") or "")
        if status == "exhausted":
            continue
        if status not in ("error", "dead", "unavailable"):
            continue
        email = row["email"]
        last_err = str(row.get("last_error") or "")
        if is_free_usage_exhausted(last_err):
            log_event(
                "auto remint skipped: free quota exhausted (not an auth failure)",
                level="info",
                source="worker-remint",
                email=email,
            )
            continue
        # Soft hold set by sync when free quota hits
        hold_until = int(get_kv(f"quota_hold:{email}", "0") or "0")
        if hold_until > int(_t.time()):
            left_h = max(1, int((hold_until - int(_t.time())) / 3600))
            log_event(
                f"auto remint skipped: free-quota hold (~{left_h}h left)",
                level="info",
                source="worker-remint",
                email=email,
            )
            continue
        if not row.get("password"):
            continue
        # Prefer not reminting free accounts for generic unavailable unless clearly auth
        acct_type = str(row.get("account_type") or "").lower()
        if acct_type == "free" and status == "unavailable" and not is_free_usage_exhausted(last_err):
            # still allow if looks like auth; otherwise skip free thrash
            from .quota_errors import is_auth_failure_message

            if not is_auth_failure_message(last_err):
                log_event(
                    "auto remint skipped: free account unavailable (non-auth)",
                    level="info",
                    source="worker-remint",
                    email=email,
                )
                continue
        ok, reason = can_auto_remint(email)
        if not ok:
            log_event(
                f"auto remint skipped: {reason}",
                level="info",
                source="worker-remint",
                email=email,
            )
            continue
        record_remint_attempt(email)
        try:
            mint_account(email)
            record_remint_success(email)
            send_formatted(
                format_remint_success(
                    email=email,
                    detail=f"{email} 已重新 mint 并上传",
                ),
                email=email,
            )
        except Exception as exc:
            fail_info = record_remint_failure(email, str(exc))
            log_event(
                f"auto remint failed: {exc}",
                level="warn",
                source="worker-remint",
                email=email,
            )
            if fail_info.get("circuit_opened"):
                send_formatted(
                    format_remint_circuit(
                        email=email,
                        fail_count=fail_info.get("fail_count"),
                        open_hours=int(settings.remint_circuit_open_sec / 3600),
                        error=str(exc)[:200],
                    ),
                    email=email,
                )


def _refresh_once() -> None:
    settings = get_settings()
    import time as _t

    now = int(_t.time())
    threshold = settings.refresh_before_expiry_sec
    for row in acct.list_accounts(enabled=True):
        if row.get("status") not in ("active", "unknown", "error"):
            if row.get("status") not in ("error",):
                continue
        exp = int(row.get("access_exp") or 0)
        remain = exp - now if exp else -1
        if exp and remain > threshold and row.get("status") == "active":
            continue
        if not row.get("has_refresh") and row.get("status") != "error":
            continue
        try:
            refresh_account(row["email"], write_back=True)
        except Exception as exc:
            log_event(
                f"auto refresh failed: {exc}",
                level="warn",
                source="worker-refresh",
                email=row["email"],
            )


def _quota_once() -> None:
    # force=False: skip accounts refreshed recently (quota_min_age_sec) for speed
    result = sync_weekly_quota_all(only_enabled=True, force=False)
    log_event(
        f"quota sync ok={result.get('ok')} fail={result.get('fail')} "
        f"skipped={result.get('skipped')} elapsed_ms={result.get('elapsed_ms')}",
        source="worker-quota",
    )


def _backup_once() -> None:
    result = maybe_auto_backup()
    if result:
        log_event(
            f"auto backup {result.get('name')} size={result.get('size')}",
            source="worker-backup",
        )


def _auto_register_once() -> None:
    """Top up Free accounts via grok-register when usable Free < min."""
    result = run_auto_register(force=False)
    if result.get("ran"):
        log_event(
            f"auto-register ran ok={result.get('ok')} batch={result.get('batch')} "
            f"reason={result.get('reason')}",
            level="info" if result.get("ok") else "warn",
            source="worker-register",
        )
    elif result.get("reason") and "disabled" not in str(result.get("reason")):
        # low-noise: only log interesting skips occasionally via debug-ish info
        # cooldown / enough free are normal — skip log spam
        reason = str(result.get("reason") or "")
        if reason.startswith("free usable") or reason.startswith("cooldown") or reason.startswith("daily"):
            return
        log_event(f"auto-register skip: {reason}", source="worker-register")


def start_workers() -> None:
    settings = get_settings()
    if not settings.enable_workers:
        log_event("workers disabled", source="worker")
        return
    if _threads:
        return
    _stop.clear()
    t1 = threading.Thread(
        target=_loop,
        args=("health", lambda: get_settings().health_interval_sec, _health_once),
        name="cpa-health",
        daemon=True,
    )
    t2 = threading.Thread(
        target=_loop,
        args=("refresh", lambda: get_settings().refresh_interval_sec, _refresh_once),
        name="cpa-refresh",
        daemon=True,
    )
    t1.start()
    t2.start()
    _threads.extend([t1, t2])
    if settings.enable_quota_worker:
        t3 = threading.Thread(
            target=_loop,
            args=("quota", lambda: get_settings().quota_interval_sec, _quota_once),
            name="cpa-quota",
            daemon=True,
        )
        t3.start()
        _threads.append(t3)
    if settings.enable_backup_worker:
        # check hourly whether daily backup is due
        t4 = threading.Thread(
            target=_loop,
            args=("backup", lambda: 3600, _backup_once),
            name="cpa-backup",
            daemon=True,
        )
        t4.start()
        _threads.append(t4)
    if settings.enable_auto_register:
        t5 = threading.Thread(
            target=_loop,
            args=(
                "auto-register",
                lambda: max(60, int(get_settings().auto_register_interval_sec or 900)),
                _auto_register_once,
            ),
            name="cpa-auto-register",
            daemon=True,
        )
        t5.start()
        _threads.append(t5)
    log_event("workers started", source="worker")


def stop_workers() -> None:
    _stop.set()
    _threads.clear()
