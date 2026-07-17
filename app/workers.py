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
    format_remint_circuit,
    format_remint_success,
    send_formatted,
)
from .remint_guard import (
    can_auto_remint,
    record_remint_attempt,
    record_remint_failure,
    record_remint_success,
)
from .services import mint_account, refresh_account, sync_from_cpa, sync_weekly_quota_all

_stop = threading.Event()
_threads: list[threading.Thread] = []


def _loop(name: str, interval_getter: Callable[[], int], fn: Callable[[], None]) -> None:
    while not _stop.is_set():
        try:
            fn()
        except Exception as exc:
            log_event(f"worker {name} error: {exc}", level="error", source="worker")
        # sleep in small chunks for fast shutdown
        total = max(int(interval_getter()), 30)
        for _ in range(total):
            if _stop.is_set():
                break
            time.sleep(1)


def _health_once() -> None:
    result = sync_from_cpa()
    log_event(
        f"health sync remote={result.get('remote_files')}",
        source="worker-health",
    )
    settings = get_settings()
    if not settings.auto_remint:
        return
    # remint dead accounts that still have passwords (guarded)
    for row in acct.list_accounts(enabled=True):
        if row.get("status") not in ("error", "dead", "unavailable"):
            continue
        if not row.get("password"):
            continue
        email = row["email"]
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
    result = sync_weekly_quota_all(only_enabled=True)
    log_event(
        f"quota sync ok={result.get('ok')} fail={result.get('fail')} skipped={result.get('skipped')}",
        source="worker-quota",
    )


def _backup_once() -> None:
    result = maybe_auto_backup()
    if result:
        log_event(
            f"auto backup {result.get('name')} size={result.get('size')}",
            source="worker-backup",
        )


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
    log_event("workers started", source="worker")


def stop_workers() -> None:
    _stop.set()
    _threads.clear()
