"""Auto-replenish Free accounts via local grok-register CLI.

Register machine (CPA_XAI_PATH) only produces free-tier accounts. Trigger is based
on **usable Free** count (enabled + active/unknown), not SuperGrok.

Recommended defaults (see config / .env):
  - min free usable < 2  → top up toward target 3
  - batch ≤ 2 per run, cooldown 1h, max 10/day
  - quiet hours 00:00–08:00 (same idea as remint)
  - never remint to "fix" free quota; register is for *new* free slots only
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import accounts as acct
from .config import get_settings
from .db import get_kv, log_event, set_kv
from .notify import format_auto_register_result, send_formatted

_lock = __import__("threading").Lock()


def _now() -> int:
    return int(time.time())


def _day_key() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def count_usable_free() -> dict[str, int]:
    """Usable Free = enabled + status in active/unknown (not exhausted/error)."""
    free_usable = 0
    free_total = 0
    free_exhausted = 0
    free_disabled = 0
    supergrok_active = 0
    for r in acct.list_accounts() or []:
        at = str(r.get("account_type") or "").lower()
        st = str(r.get("status") or "")
        en = bool(r.get("enabled"))
        if at == "supergrok" and en and st in ("active", "unknown"):
            supergrok_active += 1
        if at != "free":
            # treat unclassified oyzh / new imports after register before classify
            # as free if label/source hints — otherwise only explicit free
            continue
        free_total += 1
        if st == "exhausted":
            free_exhausted += 1
        if not en:
            free_disabled += 1
            continue
        if st in ("active", "unknown"):
            free_usable += 1
    return {
        "free_usable": free_usable,
        "free_total": free_total,
        "free_exhausted": free_exhausted,
        "free_disabled": free_disabled,
        "supergrok_active": supergrok_active,
    }


def _in_quiet_hours(settings) -> tuple[bool, str]:
    if not settings.auto_register_quiet_hours_enabled:
        return False, ""
    start = int(settings.auto_register_quiet_start_hour) % 24
    end = int(settings.auto_register_quiet_end_hour) % 24
    hour = time.localtime(_now()).tm_hour
    in_quiet = start <= hour < end if start < end else hour >= start or hour < end
    if in_quiet:
        return True, f"quiet hours {start:02d}:00–{end:02d}:00"
    return False, ""


def _register_root() -> Path | None:
    settings = get_settings()
    raw = settings.cpa_xai_path
    if raw is None:
        return None
    if isinstance(raw, Path):
        p = raw.expanduser()
    else:
        text = str(raw).strip()
        if not text:
            return None
        p = Path(text).expanduser()
    if not p.is_absolute():
        p = (Path.cwd() / p).resolve()
    else:
        p = p.resolve()
    if not p.is_dir():
        return None
    if not (p / "grok_register_ttk.py").is_file():
        return None
    return p


def register_hub_status() -> dict[str, Any]:
    """Unified status payload for the panel「注册 / 补号」page."""
    settings = get_settings()
    counts = count_usable_free()
    root = _register_root()
    now = _now()
    last = int(get_kv("auto_register:last_run", "0") or "0")
    cooldown = max(0, int(settings.auto_register_cooldown_sec or 0))
    cooldown_left = max(0, cooldown - (now - last)) if last and cooldown else 0
    day = _day_key()
    daily = int(get_kv(f"auto_register:daily:{day}", "0") or "0")
    running = get_kv("auto_register:running", "") == "1"
    quiet, quiet_reason = _in_quiet_hours(settings)
    plan = evaluate_auto_register(force=False)

    # recent free accounts for UI table
    free_rows: list[dict[str, Any]] = []
    for r in acct.list_accounts() or []:
        at = str(r.get("account_type") or "").lower()
        st = str(r.get("status") or "")
        if at != "free" and st != "exhausted":
            continue
        hold = int(get_kv(f"quota_hold:{r.get('email')}", "0") or "0")
        free_rows.append(
            {
                "email": r.get("email"),
                "status": st,
                "enabled": bool(r.get("enabled")),
                "account_type": at or "free",
                "last_error": str(r.get("last_error") or "")[:160],
                "hold_left_sec": max(0, hold - now) if hold else 0,
                "auto_disabled": get_kv(f"quota_auto_disabled:{r.get('email')}", "") == "1",
            }
        )
    free_rows.sort(key=lambda x: (0 if x.get("enabled") else 1, x.get("email") or ""))

    log_path = Path(settings.data_dir) / "auto_register.log"
    return {
        "enabled": bool(settings.enable_auto_register),
        "running": running,
        "quiet": quiet,
        "quiet_reason": quiet_reason,
        "register_root": str(root) if root else "",
        "register_ready": bool(root),
        "cpa_xai_path": str(settings.cpa_xai_path or ""),
        "counts": counts,
        "plan": plan,
        "last_run": last,
        "last_run_ago_sec": (now - last) if last else None,
        "cooldown_sec": cooldown,
        "cooldown_left_sec": cooldown_left,
        "daily": daily,
        "max_daily": int(settings.auto_register_max_daily or 0),
        "config": {
            "min_free": int(settings.auto_register_min_free or 0),
            "target_free": int(settings.auto_register_target_free or 0),
            "batch": int(settings.auto_register_batch or 1),
            "interval_sec": int(settings.auto_register_interval_sec or 900),
            "timeout_sec": int(settings.auto_register_timeout_sec or 1800),
            "import": bool(settings.auto_register_import),
            "upload": bool(settings.auto_register_upload),
            "quiet_hours_enabled": bool(settings.auto_register_quiet_hours_enabled),
            "quiet_start": int(settings.auto_register_quiet_start_hour or 0),
            "quiet_end": int(settings.auto_register_quiet_end_hour or 8),
        },
        "free_accounts": free_rows,
        "log_path": str(log_path) if log_path else "",
        "log_exists": log_path.is_file() if log_path else False,
        "log_tail": _tail_log(log_path, 40) if log_path.is_file() else "",
    }


def _tail_log(path: Path, lines: int = 40) -> str:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(raw[-lines:])
    except Exception:
        return ""


def evaluate_auto_register(*, force: bool = False) -> dict[str, Any]:
    """Decide whether to run a register batch. Does not start the browser unless needed."""
    settings = get_settings()
    counts = count_usable_free()
    out: dict[str, Any] = {
        "enabled": bool(settings.enable_auto_register),
        "force": force,
        "should_run": False,
        "reason": "",
        "batch": 0,
        **counts,
        "min_free": int(settings.auto_register_min_free or 0),
        "target_free": int(settings.auto_register_target_free or 0),
    }
    if not settings.enable_auto_register and not force:
        out["reason"] = "auto_register disabled"
        return out

    root = _register_root()
    if not root:
        out["reason"] = "CPA_XAI_PATH missing or invalid (need grok-register tree)"
        return out
    out["register_root"] = str(root)

    quiet, qreason = _in_quiet_hours(settings)
    if quiet and not force:
        out["reason"] = qreason
        return out

    if get_kv("auto_register:running", "") == "1" and not force:
        out["reason"] = "already running"
        return out

    cooldown = max(0, int(settings.auto_register_cooldown_sec or 0))
    last = int(get_kv("auto_register:last_run", "0") or "0")
    if cooldown and last and (_now() - last) < cooldown and not force:
        left = cooldown - (_now() - last)
        out["reason"] = f"cooldown {left}s left"
        return out

    day = _day_key()
    daily = int(get_kv(f"auto_register:daily:{day}", "0") or "0")
    max_daily = max(0, int(settings.auto_register_max_daily or 0))
    if max_daily and daily >= max_daily and not force:
        out["reason"] = f"daily cap {daily}/{max_daily}"
        out["daily"] = daily
        return out

    min_free = max(0, int(settings.auto_register_min_free or 0))
    target = max(min_free, int(settings.auto_register_target_free or min_free))
    usable = int(counts["free_usable"])
    if usable >= min_free and not force:
        out["reason"] = f"free usable {usable} ≥ min {min_free}"
        return out

    need = max(0, target - usable)
    if force and need <= 0:
        need = max(1, int(settings.auto_register_batch or 1))
    batch_cap = max(1, int(settings.auto_register_batch or 1))
    batch = min(need, batch_cap)
    if max_daily:
        batch = min(batch, max(0, max_daily - daily))
    if batch <= 0:
        out["reason"] = "batch=0 after caps"
        return out

    out["should_run"] = True
    out["batch"] = batch
    out["need"] = need
    out["daily"] = daily
    out["reason"] = f"free usable {usable} < min {min_free}; register {batch} toward target {target}"
    return out


def _set_register_count(root: Path, count: int) -> int:
    cfg_path = root / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    prev = int(cfg.get("register_count") or 1)
    cfg["register_count"] = int(count)
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")
    return prev


def _pick_python(root: Path) -> str:
    for rel in (".venv/bin/python", ".venv/bin/python3"):
        p = root / rel
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return "python3"


def _run_register_cli(root: Path, count: int, timeout: int) -> dict[str, Any]:
    """Non-interactive: pipe `start` into grok_register_ttk.py cli."""
    py = _pick_python(root)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    # certifi often needed on macOS
    try:
        import certifi

        env.setdefault("SSL_CERT_FILE", certifi.where())
        env.setdefault("REQUESTS_CA_BUNDLE", env["SSL_CERT_FILE"])
        env.setdefault("CURL_CA_BUNDLE", env["SSL_CERT_FILE"])
    except Exception:
        pass

    prev = _set_register_count(root, count)
    log_path = Path(get_settings().data_dir) / "auto_register.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [py, str(root / "grok_register_ttk.py"), "cli"]
    started = _now()
    try:
        with open(log_path, "a", encoding="utf-8") as logf:
            logf.write(f"\n===== {_now()} batch={count} =====\n")
            proc = subprocess.run(
                cmd,
                cwd=str(root),
                input="start\n",
                text=True,
                capture_output=True,
                timeout=timeout,
                env=env,
            )
            logf.write(proc.stdout or "")
            logf.write(proc.stderr or "")
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout_tail": (proc.stdout or "")[-2000:],
            "stderr_tail": (proc.stderr or "")[-1000:],
            "elapsed_sec": _now() - started,
            "log": str(log_path),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "error": f"timeout after {timeout}s",
            "elapsed_sec": _now() - started,
            "stdout_tail": (exc.stdout or "")[-2000:] if isinstance(exc.stdout, str) else "",
            "log": str(log_path),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc), "elapsed_sec": _now() - started}
    finally:
        try:
            _set_register_count(root, prev)
        except Exception:
            pass


def _import_latest_batch(root: Path, *, upload: bool) -> dict[str, Any]:
    """Import newest accounts_*.txt lines + matching cpa_auths JSON into GCM."""
    # Lazy import to avoid circular deps at module load
    from .services import apply_account_type_from_payload, import_accounts_text, import_auth_json_items

    acc_files = sorted(root.glob("accounts_*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not acc_files:
        return {"imported": 0, "error": "no accounts_*.txt"}
    latest = acc_files[0]
    # only import if file is recent (last 2h) — avoid re-importing ancient history
    age = _now() - int(latest.stat().st_mtime)
    if age > 7200:
        return {
            "imported": 0,
            "skipped": True,
            "error": f"latest accounts file too old ({age}s)",
            "file": str(latest),
        }

    lines: list[str] = []
    emails: list[str] = []
    for line in latest.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("----")
        email = (parts[0] or "").strip().lower()
        password = (parts[1] or "").strip() if len(parts) > 1 else ""
        if not email or "@" not in email:
            continue
        # only email----password (ignore SSO token field)
        lines.append(f"{email}----{password}" if password else email)
        emails.append(email)

    imp = import_accounts_text("\n".join(lines), default_proxy="")
    auth_dir = root / "cpa_auths"
    items: list[dict[str, Any]] = []
    for email in emails:
        src = auth_dir / f"xai-{email}.json"
        if not src.is_file():
            continue
        try:
            payload = json.loads(src.read_text(encoding="utf-8"))
            items.append({"payload": payload, "filename": src.name})
        except Exception:
            continue
    auth_result: dict[str, Any] = {}
    if items:
        auth_result = import_auth_json_items(
            items,
            password="",
            proxy="",
            label="auto-register",
            upload=upload,
        )
        for email in emails:
            try:
                apply_account_type_from_payload(email)
            except Exception:
                pass

    return {
        "file": str(latest),
        "emails": emails,
        "import_accounts": imp,
        "import_auth": auth_result,
    }


def run_auto_register(*, force: bool = False) -> dict[str, Any]:
    """Evaluate + optionally run one register batch and import results."""
    if not _lock.acquire(blocking=False):
        return {"ok": False, "reason": "lock busy"}
    try:
        plan = evaluate_auto_register(force=force)
        if not plan.get("should_run"):
            return {"ok": True, "ran": False, **plan}

        settings = get_settings()
        root = Path(plan["register_root"])
        batch = int(plan["batch"])
        set_kv("auto_register:running", "1")
        log_event(
            f"auto register start batch={batch} free_usable={plan.get('free_usable')} "
            f"min={plan.get('min_free')}",
            source="auto-register",
        )
        try:
            run = _run_register_cli(
                root,
                batch,
                timeout=max(120, int(settings.auto_register_timeout_sec or 1800)),
            )
            imp: dict[str, Any] = {}
            if settings.auto_register_import:
                try:
                    imp = _import_latest_batch(
                        root, upload=bool(settings.auto_register_upload)
                    )
                except Exception as exc:
                    imp = {"error": str(exc)}

            set_kv("auto_register:last_run", str(_now()))
            day = _day_key()
            daily = int(get_kv(f"auto_register:daily:{day}", "0") or "0")
            # count attempted batch size toward daily (not only successes)
            set_kv(f"auto_register:daily:{day}", str(daily + batch))

            result = {
                "ok": bool(run.get("ok")),
                "ran": True,
                "batch": batch,
                "run": run,
                "import": imp,
                **plan,
            }
            log_event(
                f"auto register done ok={result['ok']} batch={batch} "
                f"import={imp.get('import_accounts') or imp.get('error')}",
                level="info" if result["ok"] else "warn",
                source="auto-register",
            )
            try:
                detail = ""
                if imp:
                    detail = json.dumps(
                        {
                            "accounts": (imp.get("import_accounts") or {}),
                            "auth_uploaded": (imp.get("import_auth") or {}).get("uploaded"),
                            "emails": (imp.get("emails") or [])[:5],
                        },
                        ensure_ascii=False,
                    )[:220]
                if run.get("error"):
                    detail = (detail + " " + str(run.get("error")))[:220]
                send_formatted(
                    format_auto_register_result(
                        ok=bool(result.get("ok")),
                        reason=str(plan.get("reason") or ""),
                        batch=batch,
                        free_usable=plan.get("free_usable"),
                        target_free=plan.get("target_free"),
                        detail=detail,
                    ),
                    email="",
                )
            except Exception:
                pass
            return result
        finally:
            set_kv("auto_register:running", "0")
    finally:
        _lock.release()
