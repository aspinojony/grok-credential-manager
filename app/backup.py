"""Periodic backup of SQLite DB + auth_cache."""

from __future__ import annotations

import shutil
import time
import zipfile
from pathlib import Path
from typing import Any

from .config import get_settings
from .db import db_path, get_kv, log_event, set_kv


def backup_dir() -> Path:
    settings = get_settings()
    path = settings.data_dir / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.localtime())


def create_backup(*, label: str = "auto") -> dict[str, Any]:
    """Create a zip with DB snapshot + auth_cache JSON files."""
    settings = get_settings()
    root = backup_dir()
    name = f"gcm-backup-{label}-{_stamp()}.zip"
    dest = root / name

    # SQLite online backup via file copy after checkpoint
    db = db_path()
    tmp_db = root / f".tmp-{_stamp()}.db"
    try:
        import sqlite3

        src = sqlite3.connect(str(db), timeout=30)
        try:
            src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            dst = sqlite3.connect(str(tmp_db))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()

        with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(tmp_db, arcname="cpa_manager.db")
            cache = settings.auth_cache_dir
            if cache.is_dir():
                for p in sorted(cache.glob("*.json")):
                    zf.write(p, arcname=f"auth_cache/{p.name}")
            zf.writestr(
                "manifest.txt",
                f"app={settings.app_name}\nversion={settings.app_version}\n"
                f"created={_stamp()}\nlabel={label}\n",
            )
        size = dest.stat().st_size
        set_kv("backup:last_ok_at", str(int(time.time())))
        set_kv("backup:last_path", str(dest))
        log_event(f"backup ok {dest.name} size={size}", source="backup")
        pruned = prune_backups()
        return {
            "ok": True,
            "path": str(dest),
            "name": dest.name,
            "size": size,
            "pruned": pruned,
        }
    except Exception as exc:
        log_event(f"backup failed: {exc}", level="error", source="backup")
        if dest.exists():
            try:
                dest.unlink()
            except Exception:
                pass
        raise
    finally:
        if tmp_db.exists():
            try:
                tmp_db.unlink()
            except Exception:
                pass


def prune_backups() -> int:
    settings = get_settings()
    keep = max(1, int(settings.backup_keep or 14))
    files = sorted(
        backup_dir().glob("gcm-backup-*.zip"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = 0
    for p in files[keep:]:
        try:
            p.unlink()
            removed += 1
        except Exception:
            pass
    if removed:
        log_event(f"backup pruned {removed} old archives", source="backup")
    return removed


def list_backups(limit: int = 20) -> list[dict[str, Any]]:
    items = []
    for p in sorted(backup_dir().glob("gcm-backup-*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)[
        : max(1, limit)
    ]:
        st = p.stat()
        items.append(
            {
                "name": p.name,
                "path": str(p),
                "size": st.st_size,
                "mtime": int(st.st_mtime),
            }
        )
    return items


def maybe_auto_backup() -> dict[str, Any] | None:
    """Run backup if interval elapsed. Returns result or None if skipped."""
    settings = get_settings()
    if not settings.enable_backup_worker:
        return None
    interval = max(3600, int(settings.backup_interval_sec or 86400))
    last = int(get_kv("backup:last_ok_at", "0") or "0")
    now = int(time.time())
    if last and (now - last) < interval:
        return None
    return create_backup(label="auto")
