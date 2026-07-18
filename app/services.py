"""Core business services: sync, refresh, mint, import."""

from __future__ import annotations

import csv
import io
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from . import accounts as acct
from . import sites as site_repo
from .adapters.base import AdapterError
from .config import get_settings
from .cpa_client import CpaClient, CpaError
from .db import create_job, finish_job, get_kv, log_event, set_kv
from .notify import (
    clear_alert_level_if_recovered,
    format_free_quota_exhausted,
    format_free_quota_reenabled,
    maybe_notify_alerts,
    send_formatted,
)
from .quota_errors import (
    FREE_QUOTA_HOLD_SEC,
    exhausted_summary,
    is_free_usage_exhausted,
)
from .token_ops import access_meta, classify_account_type, credential_name, refresh_xai_tokens
from .weekly_quota import (
    fetch_weekly_credits,
    fetch_weekly_credits_with_client,
    make_quota_http_client,
)

_mint_lock = threading.Lock()


def save_auth_cache(email: str, payload: dict[str, Any]) -> Path:
    settings = get_settings()
    name = credential_name(email)
    path = settings.auth_cache_dir / name
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    # Keep account_type in sync whenever auth cache is written
    try:
        apply_account_type_from_payload(email, payload)
    except Exception:
        pass
    return path


def load_auth_cache(email: str) -> dict[str, Any] | None:
    path = get_settings().auth_cache_dir / credential_name(email)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def apply_account_type_from_payload(
    email: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify and persist account type fields for one email."""
    email = (email or "").strip().lower()
    payload = payload if isinstance(payload, dict) else load_auth_cache(email)
    info = classify_account_type(payload)
    if email and acct.get_account(email):
        acct.update_account_fields(
            email,
            account_type=str(info.get("account_type") or "unknown"),
            account_tier=str(info.get("account_tier") or ""),
            account_scopes=str(info.get("account_scopes") or "")[:500],
            account_type_detail=str(info.get("account_type_detail") or "")[:300],
            account_type_synced_at=_now(),
        )
    return {"email": email, **info}


def classify_all_account_types(*, only_enabled: bool = True) -> dict[str, Any]:
    """Recompute account types for all accounts that have auth_cache."""
    ok = 0
    fail = 0
    skipped = 0
    items: list[dict[str, Any]] = []
    rows = acct.list_accounts(enabled=True if only_enabled else None)
    for row in rows:
        email = str(row.get("email") or "")
        payload = load_auth_cache(email)
        if not payload:
            skipped += 1
            items.append({"email": email, "ok": False, "skipped": True, "error": "no auth cache"})
            continue
        try:
            info = apply_account_type_from_payload(email, payload)
            ok += 1
            items.append({"email": email, "ok": True, **info})
        except Exception as exc:
            fail += 1
            items.append({"email": email, "ok": False, "error": str(exc)})
    log_event(
        f"account type classify ok={ok} fail={fail} skipped={skipped}",
        source="account-type",
    )
    return {"ok": ok, "fail": fail, "skipped": skipped, "items": items}


def _extract_email_from_auth_payload(payload: dict[str, Any], filename: str = "") -> str:
    """Best-effort email from xAI / CLIProxy auth JSON or filename."""
    for key in ("email", "account", "user", "username", "mail"):
        val = payload.get(key)
        if isinstance(val, str) and "@" in val:
            return val.strip().lower()
    # nested
    for nest_key in ("user", "profile", "account", "data"):
        nest = payload.get(nest_key)
        if isinstance(nest, dict):
            for key in ("email", "account", "user"):
                val = nest.get(key)
                if isinstance(val, str) and "@" in val:
                    return val.strip().lower()
    name = Path(filename or "").name
    # xai-user@domain.json or user@domain.json
    if name.lower().endswith(".json"):
        stem = name[:-5]
        if stem.lower().startswith("xai-"):
            stem = stem[4:]
        if "@" in stem:
            return stem.strip().lower()
    return ""


def _normalize_auth_payload(payload: dict[str, Any], *, email: str = "") -> dict[str, Any]:
    """Normalize register / CLIProxy xAI JSON into GCM auth_cache shape."""
    out = dict(payload)
    email = (email or _extract_email_from_auth_payload(out) or "").strip().lower()
    if email:
        out["email"] = email
    # map common alternate keys
    if not out.get("access_token"):
        for k in ("accessToken", "token", "id_token"):
            if out.get(k) and k != "id_token":
                out["access_token"] = out[k]
                break
    if not out.get("refresh_token"):
        for k in ("refreshToken", "refresh"):
            if out.get(k):
                out["refresh_token"] = out[k]
                break
    if not out.get("type"):
        out["type"] = "xai"
    if not out.get("auth_kind"):
        out["auth_kind"] = "oauth"
    return out


def import_auth_json_items(
    items: list[dict[str, Any]],
    *,
    password: str = "",
    proxy: str = "",
    label: str = "",
    upload: bool = True,
    site_id: int | None = None,
) -> dict[str, Any]:
    """Import pre-minted xAI auth JSON (from register machine / cpa_auths).

    Each item: ``{"payload": dict, "filename": str?}`` or a raw payload dict.
    Creates/updates local account row, writes auth_cache, optionally uploads
    to the default (or given) relay site.
    """
    imported = 0
    updated = 0
    uploaded = 0
    skipped = 0
    errors: list[str] = []
    results: list[dict[str, Any]] = []

    for raw in items or []:
        filename = ""
        if isinstance(raw, dict) and "payload" in raw and isinstance(raw.get("payload"), dict):
            payload_in = raw["payload"]
            filename = str(raw.get("filename") or raw.get("name") or "")
        elif isinstance(raw, dict):
            payload_in = raw
            filename = str(raw.get("_filename") or "")
        else:
            errors.append("invalid item (not an object)")
            skipped += 1
            continue

        try:
            payload = _normalize_auth_payload(payload_in, email="")
            email = (payload.get("email") or _extract_email_from_auth_payload(payload, filename) or "").strip().lower()
            if not email or "@" not in email:
                raise ValueError(f"cannot determine email from JSON ({filename or 'paste'})")
            payload["email"] = email
            if not payload.get("access_token") and not payload.get("refresh_token"):
                raise ValueError(f"{email}: missing access_token and refresh_token")

            before = acct.get_account(email)
            # keep existing password if import doesn't provide one
            existing_pwd = (before or {}).get("password") or ""
            acct.upsert_account(
                email,
                password if password else existing_pwd,
                proxy=proxy if proxy else ((before or {}).get("proxy") or ""),
                label=label or ((before or {}).get("label") or "from-auth-json"),
            )
            if before:
                updated += 1
            else:
                imported += 1

            save_auth_cache(email, payload)
            meta = access_meta(payload["access_token"]) if payload.get("access_token") else {}
            acct.update_account_fields(
                email,
                cpa_name=credential_name(email),
                status="active",
                has_refresh=1 if payload.get("refresh_token") else 0,
                access_exp=int(meta.get("exp") or 0),
                last_refresh_at=str(payload.get("last_refresh") or _now()),
                last_error="",
                cpa_unavailable=0,
            )

            upload_info: dict[str, Any] | None = None
            if upload:
                try:
                    upload_info = upload_account_to_cpa(email, payload, site_id=site_id)
                    uploaded += 1
                except Exception as exc:
                    errors.append(f"{email}: upload failed: {exc}")
                    upload_info = {"ok": False, "error": str(exc)}

            results.append(
                {
                    "email": email,
                    "ok": True,
                    "access_exp": meta.get("exp"),
                    "remain": meta.get("remain"),
                    "uploaded": bool(upload_info and (upload_info.get("sites") or upload_info.get("ok") is not False)),
                    "upload": upload_info,
                }
            )
        except Exception as exc:
            errors.append(str(exc))
            skipped += 1
            results.append({"ok": False, "error": str(exc), "filename": filename})

    log_event(
        f"auth-json import imported={imported} updated={updated} uploaded={uploaded} errors={len(errors)}",
        source="import-auth",
    )
    return {
        "imported": imported,
        "updated": updated,
        "uploaded": uploaded,
        "skipped": skipped,
        "errors": errors,
        "results": results,
    }


def import_auth_json_text(
    text: str,
    *,
    password: str = "",
    proxy: str = "",
    label: str = "",
    upload: bool = True,
    site_id: int | None = None,
) -> dict[str, Any]:
    """Parse pasted JSON (object, array, or NDJSON) into auth import."""
    text = (text or "").strip()
    if not text:
        return {
            "imported": 0,
            "updated": 0,
            "uploaded": 0,
            "skipped": 0,
            "errors": ["empty input"],
            "results": [],
        }

    items: list[dict[str, Any]] = []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            for el in parsed:
                if isinstance(el, dict):
                    items.append(el)
                else:
                    items.append({"_error": "non-object in array"})
        elif isinstance(parsed, dict):
            # possibly {"files":[...]} wrapper
            if isinstance(parsed.get("files"), list):
                for el in parsed["files"]:
                    if isinstance(el, dict):
                        items.append(el)
            else:
                items.append(parsed)
        else:
            return {
                "imported": 0,
                "updated": 0,
                "uploaded": 0,
                "skipped": 1,
                "errors": ["JSON root must be object or array"],
                "results": [],
            }
    except json.JSONDecodeError:
        # try NDJSON
        for i, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    items.append(obj)
                else:
                    items.append({"_error": f"line {i}: not an object"})
            except json.JSONDecodeError as exc:
                return {
                    "imported": 0,
                    "updated": 0,
                    "uploaded": 0,
                    "skipped": 1,
                    "errors": [f"invalid JSON: {exc}"],
                    "results": [],
                }

    # filter accidental error markers
    clean: list[dict[str, Any]] = []
    errors_pre: list[str] = []
    for it in items:
        if "_error" in it and len(it) == 1:
            errors_pre.append(str(it["_error"]))
            continue
        clean.append(it)

    result = import_auth_json_items(
        clean,
        password=password,
        proxy=proxy,
        label=label,
        upload=upload,
        site_id=site_id,
    )
    if errors_pre:
        result["errors"] = errors_pre + list(result.get("errors") or [])
        result["skipped"] = int(result.get("skipped") or 0) + len(errors_pre)
    return result


def import_accounts_text(text: str, default_proxy: str = "") -> dict[str, Any]:
    """Import accounts from CSV or email----password lines."""
    text = (text or "").strip()
    if not text:
        return {"imported": 0, "updated": 0, "errors": ["empty input"]}

    imported = 0
    updated = 0
    errors: list[str] = []
    rows: list[dict[str, str]] = []

    # detect CSV header
    first = text.splitlines()[0]
    if "," in first and ("email" in first.lower() or "password" in first.lower()):
        reader = csv.DictReader(io.StringIO(text))
        for r in reader:
            rows.append({(k or "").strip().lower(): (v or "").strip() for k, v in r.items()})
    else:
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            # separators: ---- / --- / | / tab / comma / spaces
            if "----" in line:
                parts = line.split("----")
            elif "---" in line:
                parts = line.split("---")
            elif "|" in line:
                parts = line.split("|")
            elif "\t" in line:
                parts = line.split("\t")
            elif "," in line and line.count("@") == 1:
                parts = line.split(",", 1)
            else:
                parts = line.split(None, 2)
            email = parts[0].strip() if parts else ""
            password = parts[1].strip() if len(parts) > 1 else ""
            proxy = parts[2].strip() if len(parts) > 2 else default_proxy
            rows.append({"email": email, "password": password, "proxy": proxy})

    for r in rows:
        email = (r.get("email") or r.get("mail") or "").strip()
        password = r.get("password") or r.get("pass") or r.get("pwd") or ""
        proxy = r.get("proxy") or default_proxy or ""
        label = r.get("label") or r.get("tag") or ""
        # recover "email---password" wrongly pasted into email-only field
        if not password and "---" in email:
            email, password = [x.strip() for x in email.split("---", 1)]
        if not password and "----" in email:
            email, password = [x.strip() for x in email.split("----", 1)]
        try:
            before = acct.get_account(email)
            acct.upsert_account(email, password, proxy=proxy, label=label)
            if before:
                updated += 1
            else:
                imported += 1
        except Exception as exc:
            errors.append(f"{email or '?'}: {exc}")

    log_event(
        f"imported={imported} updated={updated} errors={len(errors)}",
        source="import",
    )
    return {"imported": imported, "updated": updated, "errors": errors}


def summarize_recent_requests(recent: Any) -> dict[str, Any]:
    """Summarize CPA recent_requests buckets (typically 10-minute windows)."""
    items: list[dict[str, Any]] = []
    if isinstance(recent, list):
        for b in recent:
            if not isinstance(b, dict):
                continue
            items.append(
                {
                    "time": str(b.get("time") or ""),
                    "success": int(b.get("success") or 0),
                    "failed": int(b.get("failed") or 0),
                }
            )
    success_window = sum(b["success"] for b in items)
    failed_window = sum(b["failed"] for b in items)
    # last 6 buckets ≈ 1 hour when each bucket is 10 minutes
    last_1h = items[-6:] if items else []
    success_1h = sum(b["success"] for b in last_1h)
    failed_1h = sum(b["failed"] for b in last_1h)
    return {
        "recent_requests": items,
        "success_window": success_window,
        "failed_window": failed_window,
        "success_1h": success_1h,
        "failed_1h": failed_1h,
        "buckets": len(items),
    }


def _target_sites(site_id: int | None = None, *, all_enabled: bool | None = None) -> list[dict[str, Any]]:
    """Resolve which sites receive uploads / deletes."""
    settings = get_settings()
    if site_id is not None:
        raw = site_repo.get_site_raw(site_id)
        if not raw:
            raise ValueError(f"site {site_id} not found")
        return [raw]
    mode_raw = get_kv("write_sites_mode", settings.write_sites_mode or "default")
    mode_all = (
        all_enabled
        if all_enabled is not None
        else str(mode_raw or "default").lower() in ("all", "all_enabled", "multi")
    )
    if mode_all:
        out = []
        for s in site_repo.list_sites(include_disabled=False):
            raw = site_repo.get_site_raw(int(s["id"]))
            if raw:
                out.append(raw)
        if out:
            return out
    raw = site_repo.get_default_site(reveal=True)
    return [raw] if raw else []


def handle_free_quota_exhausted(email: str, *, detail: str = "") -> dict[str, Any]:
    """On free-usage-exhausted: hold remint, auto-disable, Telegram once.

    Remint/login cannot refill free rolling limits — disable so scheduling
    switches to SuperGrok / other accounts until the hold expires.
    """
    import time as _t

    email = (email or "").strip().lower()
    if not email:
        return {"ok": False, "error": "no email"}

    now_ts = int(_t.time())
    hold_key = f"quota_hold:{email}"
    disabled_key = f"quota_auto_disabled:{email}"
    notified_key = f"quota_exhausted_notified:{email}"
    prev_hold = int(get_kv(hold_key, "0") or "0")
    until = now_ts + int(FREE_QUOTA_HOLD_SEC)
    newly = prev_hold <= now_ts

    if newly:
        set_kv(hold_key, str(until))
    else:
        set_kv(hold_key, str(max(prev_hold, until)))
        until = max(prev_hold, until)

    row = acct.get_account(email) or {}
    was_enabled = bool(row.get("enabled", 1))
    auto_disabled = False
    if was_enabled:
        acct.update_account_fields(
            email,
            enabled=False,
            status="exhausted",
            last_error=(detail or exhausted_summary(detail) or "free usage exhausted")[:500],
        )
        set_kv(disabled_key, "1")
        set_kv(f"quota_auto_disabled_at:{email}", str(now_ts))
        auto_disabled = True
    else:
        # keep exhausted label even if already disabled
        acct.update_account_fields(
            email,
            status="exhausted",
            last_error=(detail or row.get("last_error") or "free usage exhausted")[:500],
        )
        if get_kv(disabled_key, "") != "1":
            # manually disabled before — don't auto re-enable later
            set_kv(disabled_key, "0")

    hold_hours = max(1, int(FREE_QUOTA_HOLD_SEC / 3600))
    notified = False
    if newly or get_kv(notified_key, "") != "1":
        try:
            send_formatted(
                format_free_quota_exhausted(
                    email=email,
                    detail=detail[:240],
                    hold_hours=hold_hours,
                    auto_disabled=auto_disabled or was_enabled,
                ),
                email=email,
            )
            set_kv(notified_key, "1")
            notified = True
        except Exception as exc:
            log_event(
                f"free quota notify failed: {exc}",
                level="warn",
                source="quota-hold",
                email=email,
            )

    if newly or auto_disabled:
        log_event(
            f"free quota exhausted; disabled={auto_disabled} hold={FREE_QUOTA_HOLD_SEC}s "
            f"— {(detail or '')[:100]}",
            level="warn",
            source="quota-hold",
            email=email,
        )

    return {
        "ok": True,
        "email": email,
        "newly": newly,
        "auto_disabled": auto_disabled,
        "notified": notified,
        "hold_until": until,
    }


def clear_free_quota_hold_if_recovered(email: str) -> dict[str, Any]:
    """When relay no longer reports free-usage-exhausted, clear hold flags.

    Does not force-enable: re-enable is handled by process_free_quota_reenables
    after the hold window, or immediately if hold already expired.
    """
    email = (email or "").strip().lower()
    if not email:
        return {"ok": False}
    prev = get_kv(f"quota_hold:{email}", "")
    if prev and prev not in ("", "0"):
        # Keep hold until wall-clock expiry so we don't thrash enable/disable
        # within the same 24h window if relay flaps. Only clear notify flag
        # so a future exhaust can notify again after recovery period.
        pass
    # Allow a future exhaust event to notify again once status is healthy
    if get_kv(f"quota_exhausted_notified:{email}", "") == "1":
        # only clear notify latch when hold expired
        import time as _t

        hold_until = int(get_kv(f"quota_hold:{email}", "0") or "0")
        if hold_until <= int(_t.time()):
            set_kv(f"quota_exhausted_notified:{email}", "0")
            set_kv(f"quota_hold:{email}", "0")
            log_event(
                "free quota hold cleared (relay recovered + window elapsed)",
                level="info",
                source="quota-hold",
                email=email,
            )
            return {"ok": True, "cleared": True}
    return {"ok": True, "cleared": False}


def process_free_quota_reenables() -> dict[str, Any]:
    """Re-enable accounts auto-disabled for free-quota after hold expires.

    Only re-enables if we set ``quota_auto_disabled:{email}=1`` ourselves
    (manual disable is left alone).
    """
    import time as _t

    now_ts = int(_t.time())
    reenabled: list[str] = []
    skipped: list[str] = []
    rows = acct.list_accounts(enabled=None) or []
    for row in rows:
        email = str(row.get("email") or "").strip().lower()
        if not email:
            continue
        auto = get_kv(f"quota_auto_disabled:{email}", "") == "1"
        if not auto:
            continue
        hold_until = int(get_kv(f"quota_hold:{email}", "0") or "0")
        if hold_until > now_ts:
            skipped.append(email)
            continue
        # Hold expired → re-enable
        acct.update_account_fields(
            email,
            enabled=True,
            status="active" if str(row.get("status")) == "exhausted" else row.get("status") or "unknown",
            last_error="",
        )
        set_kv(f"quota_auto_disabled:{email}", "0")
        set_kv(f"quota_hold:{email}", "0")
        set_kv(f"quota_exhausted_notified:{email}", "0")
        reenabled.append(email)
        log_event(
            "free quota hold expired; auto re-enabled",
            level="info",
            source="quota-hold",
            email=email,
        )
        try:
            send_formatted(
                format_free_quota_reenabled(
                    email=email,
                    reason="免费额度冷却结束（约 24h 滚动窗口）",
                ),
                email=email,
            )
        except Exception as exc:
            log_event(
                f"re-enable notify failed: {exc}",
                level="warn",
                source="quota-hold",
                email=email,
            )

    if reenabled:
        log_event(
            f"free quota re-enabled count={len(reenabled)}",
            source="quota-hold",
        )
    return {"reenabled": reenabled, "waiting": skipped, "count": len(reenabled)}


def sync_from_cpa(site_id: int | None = None) -> dict[str, Any]:
    """Pull remote auth-files status from a site into local DB (+ cache payloads)."""
    try:
        adapter = site_repo.get_adapter(site_id)
        site = site_repo.site_for_adapter(site_id)
    except Exception as exc:
        raise CpaError(str(exc)) from exc
    sid = int(site.get("id") or 0)
    try:
        creds = adapter.list_credentials()
    except Exception as exc:
        raise CpaError(str(exc)) from exc
    files = [c.to_dict() for c in creds]
    seen = 0
    for f in files:
        email = (f.get("email") or f.get("account") or "").strip().lower()
        name = f.get("name") or f.get("id") or ""
        if not email and str(name).startswith("xai-") and str(name).endswith(".json"):
            email = str(name)[4:-5]
        if not email:
            continue
        seen += 1
        status = str(f.get("status") or "unknown")
        status_message = str(f.get("status_message") or "")
        quota_exhausted = is_free_usage_exhausted(status_message)
        if quota_exhausted:
            # Free-tier rolling limit — not an auth failure; do not treat as remint target.
            status = "exhausted"
        elif f.get("unavailable"):
            status = "unavailable"
        elif f.get("disabled"):
            status = "disabled"

        if not acct.get_account(email):
            acct.upsert_account(email, password="", label=f"from-site:{site.get('name') or sid}")

        access_exp = 0
        has_refresh = 0
        last_refresh = f.get("last_refresh") or ""
        try:
            if adapter.capabilities().get("download", True):
                payload = adapter.download(name)
                save_auth_cache(email, payload)
                has_refresh = 1 if payload.get("refresh_token") else 0
                if payload.get("access_token"):
                    meta = access_meta(payload["access_token"])
                    access_exp = int(meta.get("exp") or 0)
                if payload.get("last_refresh"):
                    last_refresh = payload["last_refresh"]
        except Exception as exc:
            log_event(f"download failed: {exc}", level="warn", source="sync", email=email)

        usage = summarize_recent_requests(f.get("recent_requests"))
        last_error = (
            exhausted_summary(status_message)[:500]
            if quota_exhausted
            else status_message[:500]
        )
        acct.update_account_fields(
            email,
            cpa_name=name or credential_name(email),
            status=status,
            cpa_status=str(f.get("status") or ""),
            cpa_success=int(f.get("success") or 0),
            cpa_failed=int(f.get("failed") or 0),
            cpa_unavailable=1 if (f.get("unavailable") or quota_exhausted) else 0,
            has_refresh=has_refresh or int((acct.get_account(email) or {}).get("has_refresh") or 0),
            access_exp=access_exp or int((acct.get_account(email) or {}).get("access_exp") or 0),
            last_refresh_at=last_refresh or "",
            last_health_at=_now(),
            last_error=last_error,
            usage_success_1h=usage["success_1h"],
            usage_failed_1h=usage["failed_1h"],
            usage_success_window=usage["success_window"],
            usage_failed_window=usage["failed_window"],
            usage_recent_json=json.dumps(usage["recent_requests"], ensure_ascii=False),
            usage_updated_at=_now(),
        )
        if quota_exhausted:
            try:
                handle_free_quota_exhausted(email, detail=last_error)
            except Exception as exc:
                log_event(
                    f"free quota handle failed: {exc}",
                    level="warn",
                    source="quota-hold",
                    email=email,
                )
        else:
            try:
                clear_free_quota_hold_if_recovered(email)
            except Exception:
                pass
        site_repo.upsert_binding(
            email,
            sid,
            remote_name=name or credential_name(email),
            last_sync_status="synced",
            last_sync_error="",
        )

    log_event(
        f"synced {seen} remote auth files from site={site.get('name') or sid}",
        source="sync",
    )
    return {
        "remote_files": seen,
        "files": files,
        "site_id": sid,
        "site_name": site.get("name"),
        "adapter": site.get("adapter"),
    }


def _parse_json_list(raw: Any) -> list:
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(parsed, list):
            return parsed
    except Exception:
        pass
    return []


def _is_auth_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        k in text
        for k in (
            "unauthorized",
            "401",
            "expired",
            "invalid_token",
            "token is not active",
            "access token",
        )
    )


def _alert_thresholds() -> tuple[float, float]:
    """Return (warn, critical) usage % thresholds, clamped and ordered."""
    settings = get_settings()
    try:
        warn = float(get_kv("alert_warn_pct", str(settings.alert_warn_pct)))
    except (TypeError, ValueError):
        warn = float(settings.alert_warn_pct)
    try:
        crit = float(get_kv("alert_critical_pct", str(settings.alert_critical_pct)))
    except (TypeError, ValueError):
        crit = float(settings.alert_critical_pct)
    warn = max(0.0, min(100.0, warn))
    crit = max(0.0, min(100.0, crit))
    # If misconfigured (warn > crit), treat them as swapped so levels still make sense.
    if warn > crit:
        warn, crit = crit, warn
    return warn, crit


def _alert_level_for_usage(usage: float | None) -> str | None:
    if usage is None:
        return None
    warn, crit = _alert_thresholds()
    if usage >= crit:
        return "critical"
    if usage >= warn:
        return "warn"
    return None


def _weekly_fields_from_row(r: dict[str, Any]) -> dict[str, Any]:
    try:
        w_usage_f = float(r.get("weekly_usage_pct")) if r.get("weekly_usage_pct") is not None else -1.0
    except (TypeError, ValueError):
        w_usage_f = -1.0
    try:
        w_rem_f = (
            float(r.get("weekly_remaining_pct"))
            if r.get("weekly_remaining_pct") is not None
            else -1.0
        )
    except (TypeError, ValueError):
        w_rem_f = -1.0
    has_weekly = w_usage_f >= 0
    usage = round(w_usage_f, 2) if has_weekly else None
    remaining = round(w_rem_f, 2) if has_weekly else None
    level = _alert_level_for_usage(usage)
    warn, crit = _alert_thresholds()
    return {
        "usage_percent": usage,
        "remaining_percent": remaining,
        "period_start": r.get("weekly_period_start") or "",
        "period_end": r.get("weekly_period_end") or "",
        "breakdown": _parse_json_list(r.get("weekly_breakdown_json") or "[]"),
        "synced_at": r.get("weekly_synced_at") or "",
        "error": r.get("weekly_error") or "",
        "alert_level": level,
        "alert_warn_pct": float(warn),
        "alert_critical_pct": float(crit),
    }


def _parse_iso_ts(value: str) -> float | None:
    """Parse ISO/Z timestamps to unix seconds; None if unknown."""
    s = (value or "").strip()
    if not s:
        return None
    try:
        from datetime import datetime

        cleaned = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        return float(dt.timestamp())
    except Exception:
        return None


def sync_weekly_quota(
    email: str,
    *,
    auto_refresh: bool = True,
    client: Any = None,
) -> dict[str, Any]:
    """Pull official SuperGrok weekly credits; on auth failure refresh token once and retry.

    Pass a shared ``httpx.Client`` as ``client`` for batch pulls to reuse connections.
    """
    email = email.strip().lower()
    payload = load_auth_cache(email)
    if not payload or not payload.get("access_token"):
        raise ValueError("no local access_token; sync CPA or mint first")

    refreshed = False
    last_err: Exception | None = None
    owns_client = client is None
    if owns_client:
        client = make_quota_http_client(timeout=float(get_settings().quota_http_timeout_sec or 20))

    try:
        for attempt in range(2):
            try:
                if attempt > 0 or not payload.get("access_token"):
                    payload = load_auth_cache(email) or payload
                snap = fetch_weekly_credits_with_client(client, payload["access_token"])
                acct.update_account_fields(
                    email,
                    weekly_usage_pct=float(snap["usage_percent"]),
                    weekly_remaining_pct=float(snap["remaining_percent"]),
                    weekly_period_start=str(snap["period_start"]),
                    weekly_period_end=str(snap["period_end"]),
                    weekly_breakdown_json=json.dumps(
                        snap.get("breakdown") or [], ensure_ascii=False
                    ),
                    weekly_synced_at=_now(),
                    weekly_error="",
                )
                return {"email": email, "refreshed_token": refreshed, **snap}
            except Exception as exc:
                last_err = exc
                if attempt == 0 and auto_refresh and _is_auth_error(exc):
                    try:
                        refresh_account(email, write_back=True)
                        refreshed = True
                        payload = load_auth_cache(email) or {}
                        if not payload.get("access_token"):
                            break
                        log_event(
                            "weekly quota auth failed; refreshed token, retrying",
                            source="quota",
                            email=email,
                        )
                        continue
                    except Exception as refresh_exc:
                        last_err = RuntimeError(
                            f"quota auth failed and refresh failed: {refresh_exc}"
                        )
                        break
                break
        assert last_err is not None
        raise last_err
    finally:
        if owns_client and client is not None:
            try:
                client.close()
            except Exception:
                pass


def sync_weekly_quota_all(
    *,
    only_enabled: bool = True,
    notify: bool = True,
    force: bool = True,
    min_age_sec: int | None = None,
) -> dict[str, Any]:
    """Refresh weekly SuperGrok quota in parallel; optional desktop alerts after sync.

    Args:
        force: When False, skip accounts whose weekly_synced_at is fresher than
            ``min_age_sec`` (background worker uses this to avoid hammering xAI).
        min_age_sec: Freshness window; defaults to settings.quota_min_age_sec.
    """
    import time as _time

    settings = get_settings()
    ok = 0
    fail = 0
    skipped = 0
    details: list[dict[str, Any]] = []
    rows = acct.list_accounts(enabled=True if only_enabled else None)
    age_limit = (
        int(min_age_sec)
        if min_age_sec is not None
        else int(settings.quota_min_age_sec or 0)
    )
    now_ts = _time.time()
    emails: list[str] = []
    for row in rows:
        email = row["email"]
        if not load_auth_cache(email):
            skipped += 1
            details.append(
                {"email": email, "ok": False, "skipped": True, "error": "no auth cache"}
            )
            continue
        if not force and age_limit > 0:
            synced_at = _parse_iso_ts(str(row.get("weekly_synced_at") or ""))
            if synced_at is not None and (now_ts - synced_at) < age_limit:
                skipped += 1
                details.append(
                    {
                        "email": email,
                        "ok": True,
                        "skipped": True,
                        "cached": True,
                        "error": f"fresh (<{age_limit}s)",
                        "usage_percent": row.get("weekly_usage_pct"),
                        "remaining_percent": row.get("weekly_remaining_pct"),
                    }
                )
                continue
        emails.append(email)

    # Cap parallel workers higher than before for larger pools; still bounded.
    workers = max(
        1,
        min(int(settings.quota_parallel_workers or 8), 16, max(1, len(emails) or 1)),
    )
    if not emails:
        log_event(
            f"weekly quota sync ok=0 fail=0 skipped={skipped} force={force}",
            source="quota",
        )
        return {
            "ok": 0,
            "fail": 0,
            "skipped": skipped,
            "details": details,
            "workers": 0,
            "force": force,
            "elapsed_ms": 0,
        }

    timeout = float(settings.quota_http_timeout_sec or 20.0)
    t0 = _time.time()

    def _one(email: str, client: Any) -> dict[str, Any]:
        try:
            snap = sync_weekly_quota(email, auto_refresh=True, client=client)
            return {
                "email": email,
                "ok": True,
                "usage_percent": snap.get("usage_percent"),
                "remaining_percent": snap.get("remaining_percent"),
                "period_end": snap.get("period_end"),
                "refreshed_token": bool(snap.get("refreshed_token")),
            }
        except Exception as exc:
            acct.update_account_fields(
                email, weekly_error=str(exc)[:500], weekly_synced_at=_now()
            )
            log_event(
                f"weekly quota failed: {exc}",
                level="warn",
                source="quota",
                email=email,
            )
            return {"email": email, "ok": False, "error": str(exc)}

    with make_quota_http_client(timeout=timeout) as client:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_one, email, client): email for email in emails}
            for fut in as_completed(futures):
                item = fut.result()
                details.append(item)
                if item.get("ok"):
                    ok += 1
                else:
                    fail += 1

    elapsed_ms = int((_time.time() - t0) * 1000)
    details.sort(key=lambda d: d.get("email") or "")
    log_event(
        f"weekly quota sync ok={ok} fail={fail} skipped={skipped} "
        f"workers={workers} force={force} elapsed_ms={elapsed_ms}",
        source="quota",
    )
    alert_result: dict[str, Any] = {}
    if notify:
        try:
            overview = usage_overview(sort="usage_desc")
            alert_result = {
                "alerts": overview.get("alerts") or [],
                "notified": maybe_notify_alerts(overview.get("alerts") or []),
            }
            # clear stored alert level for healthy accounts so future spikes re-notify
            for it in overview.get("items") or []:
                weekly = it.get("weekly") or {}
                if not weekly.get("alert_level"):
                    clear_alert_level_if_recovered(str(it.get("email") or ""), "ok")
        except Exception as exc:
            log_event(f"alert pass failed: {exc}", level="warn", source="quota")
    return {
        "ok": ok,
        "fail": fail,
        "skipped": skipped,
        "workers": workers,
        "force": force,
        "elapsed_ms": elapsed_ms,
        "details": details,
        **alert_result,
    }


def recommend_accounts(
    *,
    limit: int = 5,
    min_remaining: float | None = None,
    only_active: bool = True,
) -> dict[str, Any]:
    """Pick accounts best suited for new traffic (highest weekly remaining first)."""
    settings = get_settings()
    warn_pct, crit_pct = _alert_thresholds()
    if min_remaining is None:
        # stay clear of warn threshold by default
        min_remaining = max(0.0, 100.0 - float(warn_pct))
    limit = max(1, min(int(limit or 5), 50))
    rows = acct.list_accounts(enabled=True)
    candidates: list[dict[str, Any]] = []
    for r in rows:
        status = str(r.get("status") or "")
        if only_active and status not in ("active", "unknown"):
            continue
        if status == "exhausted":
            continue
        if r.get("cpa_unavailable"):
            continue
        weekly = _weekly_fields_from_row(r)
        rem = weekly.get("remaining_percent")
        usage = weekly.get("usage_percent")
        at = str(r.get("account_type") or "").strip().lower()
        type_label = {
            "supergrok": "SuperGrok",
            "free": "Free",
            "team": "Team",
            "unknown": "未知",
        }.get(at, at or "未知")
        # Prefer SuperGrok / Team over free (free has tight 24h model limits)
        type_rank = {"supergrok": 0, "team": 1, "unknown": 2, "free": 3}.get(at, 2)
        if rem is None:
            # no weekly data yet — lower priority but still list if active
            score = -1.0
            eligible = False
        else:
            score = float(rem)
            eligible = float(rem) >= float(min_remaining)
        if weekly.get("alert_level") == "critical":
            eligible = False
        # Free accounts stay listable but deprioritized for "best pick"
        if at == "free":
            eligible = False if score < 50 else eligible
        reason_bits = []
        if rem is not None:
            reason_bits.append(f"剩余 {rem}%")
        else:
            reason_bits.append("尚未同步周额度")
        if at == "free":
            reason_bits.append("Free 日限额易耗尽")
        elif at == "supergrok":
            reason_bits.append("SuperGrok")
        candidates.append(
            {
                "email": r.get("email"),
                "status": status,
                "score": score,
                "eligible": eligible,
                "weekly": weekly,
                "usage_percent": usage,
                "remaining_percent": rem,
                "cpa_success": int(r.get("cpa_success") or 0),
                "cpa_failed": int(r.get("cpa_failed") or 0),
                "has_password": bool(r.get("password")),
                "access_exp": int(r.get("access_exp") or 0),
                "account_type": at or "unknown",
                "account_type_label": type_label,
                "account_tier": str(r.get("account_tier") or ""),
                "account_type_detail": str(r.get("account_type_detail") or ""),
                "type_rank": type_rank,
                "reason": " · ".join(reason_bits),
            }
        )
    candidates.sort(
        key=lambda x: (
            0 if x["eligible"] else 1,
            int(x.get("type_rank") or 9),
            0 if x["remaining_percent"] is not None else 1,
            -(x["remaining_percent"] if x["remaining_percent"] is not None else -1),
            0 if x["status"] == "active" else 1,
            x["email"] or "",
        )
    )
    picks = candidates[:limit]
    best = next((c for c in picks if c["eligible"]), None) or (picks[0] if picks else None)
    return {
        "min_remaining": min_remaining,
        "alert_warn_pct": float(warn_pct),
        "alert_critical_pct": float(crit_pct),
        "best": best,
        "items": picks,
        "note": (
            "按 SuperGrok 周额度剩余从高到低推荐；"
            f"默认要求剩余 ≥ {min_remaining}%（低于告警线 {warn_pct}% 已用）。"
        ),
    }


def usage_overview(*, sort: str = "usage_desc") -> dict[str, Any]:
    """Per-account CPA call stats + official SuperGrok weekly quota (if synced)."""
    settings = get_settings()
    warn_pct, crit_pct = _alert_thresholds()
    rows = acct.list_accounts()
    items: list[dict[str, Any]] = []
    total_success = 0
    total_failed = 0
    total_success_1h = 0
    total_failed_1h = 0
    weekly_known = 0
    weekly_usage_sum = 0.0
    weekly_remaining_sum = 0.0
    alerts: list[dict[str, Any]] = []
    for r in rows:
        success = int(r.get("cpa_success") or 0)
        failed = int(r.get("cpa_failed") or 0)
        s1h = int(r.get("usage_success_1h") or 0)
        f1h = int(r.get("usage_failed_1h") or 0)
        sw = int(r.get("usage_success_window") or 0)
        fw = int(r.get("usage_failed_window") or 0)
        total_success += success
        total_failed += failed
        total_success_1h += s1h
        total_failed_1h += f1h
        recent = _parse_json_list(r.get("usage_recent_json") or "[]")
        weekly = _weekly_fields_from_row(r)
        total = success + failed
        fail_rate = (failed / total) if total else 0.0
        if weekly.get("usage_percent") is not None:
            weekly_known += 1
            weekly_usage_sum += float(weekly["usage_percent"])
            weekly_remaining_sum += max(0.0, float(weekly.get("remaining_percent") or 0))
        if weekly.get("alert_level"):
            alerts.append(
                {
                    "email": r.get("email"),
                    "level": weekly["alert_level"],
                    "usage_percent": weekly.get("usage_percent"),
                    "remaining_percent": weekly.get("remaining_percent"),
                    "period_end": weekly.get("period_end") or "",
                    "message": (
                        f"周额度已用 {weekly.get('usage_percent')}%"
                        f"（阈值 warn≥{weekly.get('alert_warn_pct')}% / "
                        f"critical≥{weekly.get('alert_critical_pct')}%）"
                    ),
                }
            )
        items.append(
            {
                "email": r.get("email"),
                "status": r.get("status"),
                "cpa_status": r.get("cpa_status"),
                "success": success,
                "failed": failed,
                "success_1h": s1h,
                "failed_1h": f1h,
                "success_window": sw,
                "failed_window": fw,
                "fail_rate": round(fail_rate, 4),
                "recent_requests": recent,
                "usage_updated_at": r.get("usage_updated_at") or "",
                "last_health_at": r.get("last_health_at") or "",
                "unavailable": bool(r.get("cpa_unavailable")),
                "enabled": bool(r.get("enabled")),
                "weekly": weekly,
            }
        )

    sort = (sort or "usage_desc").strip().lower()
    if sort in ("remaining_desc", "recommend", "pick"):
        # best for new traffic: highest remaining first
        items.sort(
            key=lambda x: (
                x["weekly"]["remaining_percent"] is None,
                -(x["weekly"]["remaining_percent"] or -1),
                0 if x.get("status") == "active" else 1,
                x.get("email") or "",
            )
        )
    elif sort == "remaining_asc":
        items.sort(
            key=lambda x: (
                x["weekly"]["remaining_percent"] is None,
                x["weekly"]["remaining_percent"]
                if x["weekly"]["remaining_percent"] is not None
                else 999,
                x.get("email") or "",
            )
        )
    else:
        # usage_desc: most used / most urgent first
        items.sort(
            key=lambda x: (
                x["weekly"]["usage_percent"] is None,
                -(x["weekly"]["usage_percent"] or 0),
                -(x["success_1h"] or 0),
                -(x["success"] or 0),
            )
        )

    level_order = {"critical": 0, "warn": 1}
    alerts.sort(
        key=lambda a: (
            level_order.get(str(a.get("level")), 9),
            -(a.get("usage_percent") or 0),
        )
    )
    rec = recommend_accounts(limit=3)
    bindings = site_repo.bindings_by_email()
    for it in items:
        it["site_bindings"] = bindings.get(str(it.get("email") or ""), [])

    return {
        "note": (
            "用量含两部分：① 中转站调用成功/失败统计（若 adapter 支持）；"
            "② SuperGrok 官方周额度（GetGrokCreditsConfig，与 grok.com/?_s=usage 同源周池）。"
            f"告警阈值：≥{warn_pct}% warn / ≥{crit_pct}% critical。"
        ),
        "thresholds": {
            "warn_pct": float(warn_pct),
            "critical_pct": float(crit_pct),
            "desktop_notify": get_kv(
                "enable_desktop_notify",
                "1" if settings.enable_desktop_notify else "0",
            )
            in ("1", "true", "yes"),
        },
        "active_site": site_repo.get_default_site(reveal=False),
        "totals": {
            "success": total_success,
            "failed": total_failed,
            "success_1h": total_success_1h,
            "failed_1h": total_failed_1h,
            "accounts": len(items),
            "weekly_known": weekly_known,
            "weekly_avg_usage_percent": (
                round(weekly_usage_sum / weekly_known, 2) if weekly_known else None
            ),
            "weekly_avg_remaining_percent": (
                round(weekly_remaining_sum / weekly_known, 2) if weekly_known else None
            ),
            "alerts_warn": sum(1 for a in alerts if a.get("level") == "warn"),
            "alerts_critical": sum(1 for a in alerts if a.get("level") == "critical"),
        },
        "alerts": alerts,
        "recommend": rec,
        "sort": sort,
        "items": items,
    }


def _now() -> str:
    import time

    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def upload_account_to_cpa(
    email: str,
    payload=None,
    *,
    site_id: int | None = None,
    all_enabled: bool | None = None,
) -> dict[str, Any]:
    """Upload local auth JSON to target site(s)."""
    email = email.strip().lower()
    payload = payload or load_auth_cache(email)
    if not payload:
        raise ValueError("no auth payload to upload; mint or refresh first")
    name = credential_name(email)
    save_auth_cache(email, payload)
    targets = _target_sites(site_id, all_enabled=all_enabled)
    if not targets:
        raise ValueError("no site configured; add a relay site first")
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for site in targets:
        sid = int(site.get("id") or 0)
        try:
            from .adapters import build_adapter

            adapter = build_adapter(site)
            adapter.upload(name, payload)
            site_repo.upsert_binding(
                email,
                sid,
                remote_name=name,
                last_sync_status="ok",
                last_sync_error="",
            )
            results.append({"site_id": sid, "site_name": site.get("name"), "ok": True})
        except Exception as exc:
            errors.append(f"{site.get('name') or sid}: {exc}")
            site_repo.upsert_binding(
                email,
                sid,
                remote_name=name,
                last_sync_status="error",
                last_sync_error=str(exc),
            )
            results.append(
                {
                    "site_id": sid,
                    "site_name": site.get("name"),
                    "ok": False,
                    "error": str(exc),
                }
            )
    if not any(r.get("ok") for r in results):
        raise RuntimeError("upload failed: " + "; ".join(errors) if errors else "upload failed")
    meta = access_meta(payload["access_token"]) if payload.get("access_token") else {}
    acct.update_account_fields(
        email,
        cpa_name=name,
        status="active",
        has_refresh=1 if payload.get("refresh_token") else 0,
        access_exp=int(meta.get("exp") or 0),
        last_refresh_at=str(payload.get("last_refresh") or _now()),
        last_error=("; ".join(errors)[:500] if errors else ""),
        cpa_unavailable=0,
    )
    log_event(
        f"uploaded to {sum(1 for r in results if r.get('ok'))}/{len(results)} site(s)",
        source="upload",
        email=email,
    )
    return {
        "email": email,
        "name": name,
        "access_exp": meta.get("exp"),
        "remain": meta.get("remain"),
        "sites": results,
    }


def refresh_account(email: str, *, write_back: bool = True) -> dict[str, Any]:
    """Refresh tokens via xAI and optionally write back to configured site(s)."""
    email = email.strip().lower()
    job_id = create_job("refresh", email)
    try:
        name = (acct.get_account(email) or {}).get("cpa_name") or credential_name(email)
        payload = load_auth_cache(email)
        if not payload:
            try:
                adapter = site_repo.get_adapter()
                if adapter.capabilities().get("download", True):
                    payload = adapter.download(name)
            except Exception:
                payload = None
        if not payload or not payload.get("refresh_token"):
            raise ValueError("no refresh_token available")

        new_payload = refresh_xai_tokens(payload)
        save_auth_cache(email, new_payload)
        result: dict[str, Any] = {"email": email, "refreshed": True}
        if write_back:
            upload_result = upload_account_to_cpa(email, new_payload)
            result.update(upload_result)
        else:
            meta = access_meta(new_payload["access_token"])
            acct.update_account_fields(
                email,
                has_refresh=1,
                access_exp=int(meta.get("exp") or 0),
                last_refresh_at=str(new_payload.get("last_refresh") or _now()),
                status="active",
                last_error="",
            )
            result["access_exp"] = meta.get("exp")
            result["remain"] = meta.get("remain")

        finish_job(job_id, "ok", f"remain={result.get('remain')}")
        log_event(f"refresh ok remain={result.get('remain')}", source="refresh", email=email)
        return result
    except Exception as exc:
        finish_job(job_id, "error", str(exc))
        acct.update_account_fields(email, status="error", last_error=str(exc)[:500])
        log_event(f"refresh failed: {exc}", level="error", source="refresh", email=email)
        raise


def refresh_all_due(*, force: bool = False) -> dict[str, Any]:
    settings = get_settings()
    import time

    now = int(time.time())
    threshold = settings.refresh_before_expiry_sec
    ok = 0
    fail = 0
    skipped = 0
    details: list[dict[str, Any]] = []
    for row in acct.list_accounts(enabled=True):
        email = row["email"]
        exp = int(row.get("access_exp") or 0)
        remain = exp - now if exp else -1
        if not force and exp and remain > threshold:
            skipped += 1
            continue
        if not row.get("has_refresh") and not load_auth_cache(email):
            skipped += 1
            continue
        try:
            r = refresh_account(email, write_back=True)
            ok += 1
            details.append({"email": email, "ok": True, "remain": r.get("remain")})
        except Exception as exc:
            fail += 1
            details.append({"email": email, "ok": False, "error": str(exc)})
    return {"ok": ok, "fail": fail, "skipped": skipped, "details": details}


def delete_remote_auth(email: str, site_id: int | None = None) -> None:
    email = email.strip().lower()
    name = (acct.get_account(email) or {}).get("cpa_name") or credential_name(email)
    targets = _target_sites(site_id, all_enabled=True if site_id is None else None)
    last_exc: Exception | None = None
    for site in targets:
        sid = int(site.get("id") or 0)
        try:
            from .adapters import build_adapter

            adapter = build_adapter(site)
            if adapter.capabilities().get("delete", True):
                adapter.delete(name)
            site_repo.upsert_binding(
                email, sid, remote_name=name, last_sync_status="deleted", last_sync_error=""
            )
        except Exception as exc:
            last_exc = exc
            if isinstance(exc, (CpaError, AdapterError)) and getattr(exc, "status_code", None) == 404:
                continue
            # keep trying other sites
            log_event(f"remote delete failed: {exc}", level="warn", source="delete", email=email)
    if last_exc and not targets:
        raise last_exc
    acct.update_account_fields(
        email,
        status="removed",
        cpa_status="",
        last_error="removed from relay site(s)",
    )
    log_event("deleted remote auth", source="delete", email=email)


def _load_mint_fn():
    settings = get_settings()
    # browser automation dependency used by cpa_xai
    try:
        import DrissionPage  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "DrissionPage 未安装。请在 cpa-manager 虚拟环境执行: "
            "pip install 'DrissionPage>=4.1.1.2,<4.2'"
        ) from exc
    root = Path(settings.cpa_xai_path).expanduser().resolve()
    if not root.is_dir():
        raise RuntimeError(f"CPA_XAI_PATH 不存在: {root}")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from cpa_xai import mint_and_export  # type: ignore
    except Exception as exc:
        raise RuntimeError(
            f"cannot import cpa_xai from {root}: {exc}. "
            "Set CPA_XAI_PATH to AaronL725-grok-register root."
        ) from exc
    return mint_and_export


def mint_account(email: str, *, headless=None, proxy=None) -> dict[str, Any]:
    """Mint OAuth credentials using email/password via cpa_xai."""
    import os

    email = email.strip().lower()
    row = acct.get_account(email)
    if not row:
        raise ValueError("account not found; import email/password first")
    if not row.get("password"):
        raise ValueError("password missing for mint")

    settings = get_settings()
    job_id = create_job("mint", email)
    with _mint_lock:
        # isolate system proxy: cpa_xai.resolve_proxy falls back to env http(s)_proxy
        use_proxy = proxy if proxy is not None else (row.get("proxy") or settings.mint_proxy or "")
        use_headless = settings.mint_headless if headless is None else headless
        proxy_env_keys = (
            "http_proxy",
            "https_proxy",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "all_proxy",
            "ALL_PROXY",
        )
        saved_env = {k: os.environ.get(k) for k in proxy_env_keys}
        try:
            mint_and_export = _load_mint_fn()
            auth_dir = settings.auth_cache_dir
            if use_proxy:
                os.environ["https_proxy"] = use_proxy
                os.environ["http_proxy"] = use_proxy
            else:
                # force direct: avoid accidental system proxy (e.g. 127.0.0.1:1082)
                for k in proxy_env_keys:
                    os.environ.pop(k, None)
                # also clear runtime proxy inside cpa_xai if available
                try:
                    from cpa_xai.proxyutil import set_runtime_proxy  # type: ignore

                    set_runtime_proxy(None)
                except Exception:
                    pass

            result = mint_and_export(
                email=email,
                password=row["password"],
                auth_dir=str(auth_dir),
                proxy=use_proxy or None,
                headless=bool(use_headless),
                force_standalone=True,
                browser_timeout_sec=300.0,
                log=lambda m: log_event(str(m), source="mint", email=email),
            )
            if not result or not result.get("ok"):
                err = (result or {}).get("error") or "mint failed"
                raise RuntimeError(err)

            path = Path(result["path"])
            payload = json.loads(path.read_text(encoding="utf-8"))
            # upload to CPA
            upload_result = upload_account_to_cpa(email, payload)
            acct.update_account_fields(
                email,
                last_mint_at=_now(),
                status="active",
                last_error="",
            )
            finish_job(job_id, "ok", str(path))
            log_event("mint+upload ok", source="mint", email=email)
            return {"email": email, "path": str(path), **upload_result}
        except Exception as exc:
            finish_job(job_id, "error", str(exc))
            acct.update_account_fields(email, status="error", last_error=str(exc)[:500])
            log_event(f"mint failed: {exc}", level="error", source="mint", email=email)
            raise
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

def mint_batch(emails=None) -> dict[str, Any]:
    if emails is None:
        emails = [
            a["email"]
            for a in acct.list_accounts(enabled=True)
            if a.get("password") and a.get("status") in ("unknown", "error", "dead", "unavailable", "removed", "")
        ]
    ok = 0
    fail = 0
    details = []
    for email in emails:
        try:
            r = mint_account(email)
            ok += 1
            details.append({"email": email, "ok": True, "remain": r.get("remain")})
        except Exception as exc:
            fail += 1
            details.append({"email": email, "ok": False, "error": str(exc)})
    return {"ok": ok, "fail": fail, "details": details}


def overview() -> dict[str, Any]:
    settings = get_settings()
    stats = acct.account_stats()
    remote_count = None
    remote_error = None
    active = site_repo.get_default_site(reveal=False)
    try:
        if active:
            remote_count = len(site_repo.get_adapter(int(active["id"])).list_credentials())
        else:
            remote_error = "no site configured"
    except Exception as exc:
        remote_error = str(exc)

    # Account plan mix (SuperGrok / Free / Team)
    type_counts = {"supergrok": 0, "free": 0, "team": 0, "unknown": 0}
    for r in acct.list_accounts(enabled=True) or []:
        t = str(r.get("account_type") or "unknown").strip().lower() or "unknown"
        if t not in type_counts:
            t = "unknown"
        type_counts[t] = int(type_counts.get(t) or 0) + 1

    return {
        "app_name": settings.app_name,
        "app_version": settings.app_version,
        "local": stats,
        "by_type": type_counts,
        "remote_files": remote_count,
        "remote_error": remote_error,
        "cpa_base": (active or {}).get("base_url") or settings.cpa_base,
        "active_site": active,
        "sites_count": len(site_repo.list_sites()),
        "setup_completed": get_kv("setup_completed", "0") in ("1", "true", "yes"),
        "workers": settings.enable_workers,
        "auto_remint": settings.auto_remint,
        "health_interval_sec": settings.health_interval_sec,
        "refresh_interval_sec": settings.refresh_interval_sec,
        "write_sites_mode": get_kv("write_sites_mode", settings.write_sites_mode),
        "panel_auth_required": bool(settings.panel_token),
    }


def panel_settings_view() -> dict[str, Any]:
    settings = get_settings()
    from .backup import list_backups
    from .notify import _telegram_config, _webhook_url
    from .remint_guard import list_open_circuits

    tg_token, tg_chat = _telegram_config()
    # mask token for UI
    tg_token_set = bool(tg_token)
    tg_masked = ""
    if tg_token:
        tg_masked = ("*" * max(0, len(tg_token) - 4)) + tg_token[-4:]

    return {
        "app_name": settings.app_name,
        "app_version": settings.app_version,
        "host": settings.host,
        "port": settings.port,
        "write_sites_mode": get_kv("write_sites_mode", settings.write_sites_mode),
        "alert_warn_pct": float(get_kv("alert_warn_pct", str(settings.alert_warn_pct)) or settings.alert_warn_pct),
        "alert_critical_pct": float(
            get_kv("alert_critical_pct", str(settings.alert_critical_pct)) or settings.alert_critical_pct
        ),
        "enable_desktop_notify": get_kv(
            "enable_desktop_notify",
            "1" if settings.enable_desktop_notify else "0",
        )
        in ("1", "true", "yes"),
        "enable_workers": settings.enable_workers,
        "enable_quota_worker": settings.enable_quota_worker,
        "quota_interval_sec": settings.quota_interval_sec,
        "health_interval_sec": settings.health_interval_sec,
        "refresh_interval_sec": settings.refresh_interval_sec,
        "refresh_before_expiry_sec": settings.refresh_before_expiry_sec,
        "auto_remint": settings.auto_remint,
        "mint_headless": settings.mint_headless,
        "mint_proxy": settings.mint_proxy,
        "cpa_xai_path": str(settings.cpa_xai_path or ""),
        "panel_token_set": bool(settings.panel_token),
        "setup_completed": get_kv("setup_completed", "0") in ("1", "true", "yes"),
        # auto free register
        "enable_auto_register": settings.enable_auto_register,
        "auto_register_min_free": settings.auto_register_min_free,
        "auto_register_target_free": settings.auto_register_target_free,
        "auto_register_batch": settings.auto_register_batch,
        "auto_register_cooldown_sec": settings.auto_register_cooldown_sec,
        "auto_register_max_daily": settings.auto_register_max_daily,
        "auto_register_interval_sec": settings.auto_register_interval_sec,
        # remint safety
        "remint_cooldown_sec": settings.remint_cooldown_sec,
        "remint_max_failures": settings.remint_max_failures,
        "remint_circuit_open_sec": settings.remint_circuit_open_sec,
        "remint_quiet_hours_enabled": settings.remint_quiet_hours_enabled,
        "remint_quiet_start_hour": settings.remint_quiet_start_hour,
        "remint_quiet_end_hour": settings.remint_quiet_end_hour,
        "remint_open_circuits": list_open_circuits(),
        # remote alerts
        "telegram_bot_token_set": tg_token_set,
        "telegram_bot_token_masked": tg_masked,
        "telegram_chat_id": tg_chat,
        "alert_webhook_url": _webhook_url(),
        # backup
        "enable_backup_worker": settings.enable_backup_worker,
        "backup_interval_sec": settings.backup_interval_sec,
        "backup_keep": settings.backup_keep,
        "backup_last_ok_at": get_kv("backup:last_ok_at", ""),
        "backup_last_path": get_kv("backup:last_path", ""),
        "backups": list_backups(limit=8),
        "adapters": site_repo.adapters_info(),
        "sites": site_repo.list_sites(),
        "active_site": site_repo.get_default_site(reveal=False),
    }


def update_panel_settings(body: dict[str, Any]) -> dict[str, Any]:
    """Persist runtime-tunable settings to settings_kv (and mark setup done)."""
    body = dict(body or {})

    # ── validate write mode ──
    if "write_sites_mode" in body and body["write_sites_mode"] is not None:
        mode = str(body["write_sites_mode"]).strip().lower()
        allowed_modes = {"default", "all_enabled", "all", "multi"}
        if mode not in allowed_modes:
            raise ValueError(
                f"write_sites_mode must be one of: default, all_enabled (got {mode!r})"
            )
        # normalize aliases
        body["write_sites_mode"] = "all_enabled" if mode in ("all", "multi", "all_enabled") else "default"

    # ── validate alert thresholds ──
    warn_in = body.get("alert_warn_pct", None)
    crit_in = body.get("alert_critical_pct", None)
    if warn_in is not None or crit_in is not None:
        cur_warn, cur_crit = _alert_thresholds()
        try:
            warn_v = float(warn_in) if warn_in is not None else cur_warn
            crit_v = float(crit_in) if crit_in is not None else cur_crit
        except (TypeError, ValueError) as exc:
            raise ValueError("alert thresholds must be numbers") from exc
        if not (0 <= warn_v <= 100) or not (0 <= crit_v <= 100):
            raise ValueError("alert thresholds must be between 0 and 100")
        if warn_v > crit_v:
            raise ValueError(
                f"alert_warn_pct ({warn_v}) must be ≤ alert_critical_pct ({crit_v})"
            )
        body["alert_warn_pct"] = warn_v
        body["alert_critical_pct"] = crit_v

    mapping = {
        "write_sites_mode": "write_sites_mode",
        "alert_warn_pct": "alert_warn_pct",
        "alert_critical_pct": "alert_critical_pct",
        "enable_desktop_notify": "enable_desktop_notify",
        "setup_completed": "setup_completed",
        "telegram_chat_id": "telegram_chat_id",
        "alert_webhook_url": "alert_webhook_url",
    }
    for key, kv in mapping.items():
        if key not in body:
            continue
        val = body[key]
        if isinstance(val, bool):
            set_kv(kv, "1" if val else "0")
        else:
            set_kv(kv, str(val) if val is not None else "")

    # secrets: only update if non-empty and not masked
    if "telegram_bot_token" in body:
        tok = body.get("telegram_bot_token")
        if isinstance(tok, str) and tok.strip() and not tok.strip().startswith("*"):
            set_kv("telegram_bot_token", tok.strip())

    # Apply alert overrides into process settings object
    s = get_settings()
    if "alert_warn_pct" in body:
        try:
            s.alert_warn_pct = float(body["alert_warn_pct"])
        except Exception:
            pass
    if "alert_critical_pct" in body:
        try:
            s.alert_critical_pct = float(body["alert_critical_pct"])
        except Exception:
            pass
    if "enable_desktop_notify" in body:
        s.enable_desktop_notify = bool(body["enable_desktop_notify"])
    if "write_sites_mode" in body:
        s.write_sites_mode = str(body["write_sites_mode"] or "default")
    if body.get("setup_completed"):
        set_kv("setup_completed", "1")
    log_event("panel settings updated", source="settings")
    return panel_settings_view()


def test_site_connection(site_id: int) -> dict[str, Any]:
    from .db import connect

    adapter = site_repo.get_adapter(site_id)
    result = adapter.test_connection()
    with connect() as conn:
        conn.execute(
            """
            UPDATE sites SET last_test_at=?, last_test_ok=?, last_test_message=?, updated_at=?
            WHERE id=?
            """,
            (
                _now(),
                1 if result.get("ok") else 0,
                str(result.get("message") or "")[:500],
                _now(),
                site_id,
            ),
        )
    result["site_id"] = site_id
    return result


def export_bundle(
    *,
    include_secrets: bool = False,
    include_passwords: bool = False,
) -> dict[str, Any]:
    """Export portable config for migration / sharing (optionally redacted)."""
    settings = get_settings()
    sites_out = []
    for s in site_repo.list_sites():
        raw = site_repo.get_site_raw(int(s["id"])) or {}
        cfg = dict(raw.get("config") or {})
        if not include_secrets:
            for k in list(cfg.keys()):
                if k in site_repo.SECRET_CONFIG_KEYS:
                    cfg[k] = "" if not cfg.get(k) else "***"
        sites_out.append(
            {
                "name": raw.get("name"),
                "adapter": raw.get("adapter"),
                "config": cfg,
                "enabled": bool(raw.get("enabled")),
                "is_default": bool(raw.get("is_default")),
                "notes": raw.get("notes") or "",
            }
        )
    accounts_out = []
    for a in acct.list_accounts():
        item = {
            "email": a.get("email"),
            "label": a.get("label") or "",
            "proxy": a.get("proxy") or "",
            "enabled": bool(a.get("enabled")),
            "notes": a.get("notes") or "",
            "status": a.get("status") or "",
        }
        if include_passwords:
            item["password"] = a.get("password") or ""
        accounts_out.append(item)
    return {
        "format": "gcm-export-v1",
        "exported_at": _now(),
        "app_name": settings.app_name,
        "app_version": settings.app_version,
        "settings": {
            "write_sites_mode": settings.write_sites_mode,
            "alert_warn_pct": settings.alert_warn_pct,
            "alert_critical_pct": settings.alert_critical_pct,
            "enable_desktop_notify": settings.enable_desktop_notify,
        },
        "sites": sites_out,
        "accounts": accounts_out,
        "include_secrets": include_secrets,
        "include_passwords": include_passwords,
    }


def import_bundle(data: dict[str, Any]) -> dict[str, Any]:
    """Import sites + accounts from export bundle."""
    if not isinstance(data, dict):
        raise ValueError("invalid bundle")
    sites_in = data.get("sites") or []
    accounts_in = data.get("accounts") or []
    site_ok = 0
    acct_ok = 0
    errors: list[str] = []
    for s in sites_in:
        if not isinstance(s, dict):
            continue
        try:
            site_repo.create_site(
                name=str(s.get("name") or "Imported"),
                adapter=str(s.get("adapter") or "cliproxy_management"),
                config=s.get("config") if isinstance(s.get("config"), dict) else {},
                enabled=bool(s.get("enabled", True)),
                is_default=bool(s.get("is_default")),
                notes=str(s.get("notes") or "imported"),
            )
            site_ok += 1
        except Exception as exc:
            errors.append(f"site {s.get('name')}: {exc}")
    for a in accounts_in:
        if not isinstance(a, dict):
            continue
        email = str(a.get("email") or "").strip().lower()
        if not email:
            continue
        try:
            acct.upsert_account(
                email,
                password=str(a.get("password") or ""),
                proxy=str(a.get("proxy") or ""),
                label=str(a.get("label") or ""),
                notes=str(a.get("notes") or ""),
                enabled=a.get("enabled"),
            )
            acct_ok += 1
        except Exception as exc:
            errors.append(f"account {email}: {exc}")
    if data.get("settings") and isinstance(data["settings"], dict):
        update_panel_settings(data["settings"])
    set_kv("setup_completed", "1")
    log_event(f"imported bundle sites={site_ok} accounts={acct_ok}", source="import")
    return {"sites": site_ok, "accounts": acct_ok, "errors": errors}
