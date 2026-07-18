"""FastAPI application entry — Grok Credential Manager."""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import accounts as acct
from . import sites as site_repo
from .config import get_settings
from .crypto import constant_time_equals
from .db import init_db, list_events, list_jobs, log_event
from .backup import create_backup, list_backups
from .notify import test_notify_channels
from .remint_guard import list_open_circuits, reset_remint_guard
from .auto_register import evaluate_auto_register, register_hub_status, run_auto_register
from .services import (
    classify_all_account_types,
    delete_remote_auth,
    export_bundle,
    import_accounts_text,
    import_auth_json_items,
    import_auth_json_text,
    import_bundle,
    mint_account,
    mint_batch,
    overview,
    panel_settings_view,
    process_free_quota_reenables,
    recommend_accounts,
    refresh_account,
    refresh_all_due,
    sync_from_cpa,
    sync_weekly_quota,
    sync_weekly_quota_all,
    test_site_connection,
    update_panel_settings,
    upload_account_to_cpa,
    usage_overview,
)
from .workers import start_workers, stop_workers

STATIC = Path(__file__).resolve().parent / "static"
executor = ThreadPoolExecutor(max_workers=6)

settings0 = get_settings()
app = FastAPI(title=settings0.app_name, version=settings0.app_version)
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

PUBLIC_PATHS = {
    "/api/health",
    "/api/auth/check",
}


@app.middleware("http")
async def panel_auth_middleware(request: Request, call_next):
    settings = get_settings()
    path = request.url.path
    if path in PUBLIC_PATHS or path.startswith("/static"):
        return await call_next(request)
    token = (settings.panel_token or "").strip()
    if not token:
        return await call_next(request)
    # HTML shell always loadable; API protected
    if path == "/" or not path.startswith("/api/"):
        return await call_next(request)
    provided = (
        request.headers.get("x-panel-token")
        or request.headers.get("authorization")
        or ""
    )
    if provided.lower().startswith("bearer "):
        provided = provided[7:].strip()
    # also allow ?panel_token= for simple GET
    if not provided:
        provided = request.query_params.get("panel_token") or ""
    if not constant_time_equals(provided, token):
        return JSONResponse({"detail": "unauthorized: panel token required"}, status_code=401)
    return await call_next(request)


@app.on_event("startup")
def on_startup() -> None:
    settings = get_settings()
    if (
        settings.require_panel_token_on_public
        and not settings.is_loopback
        and not (settings.panel_token or "").strip()
    ):
        msg = (
            f"Refusing to start: HOST={settings.host!r} is non-loopback but "
            "PANEL_TOKEN is empty. Set PANEL_TOKEN or bind 127.0.0.1, "
            "or set REQUIRE_PANEL_TOKEN_ON_PUBLIC=false (not recommended)."
        )
        log_event(msg, level="error", source="app")
        raise RuntimeError(msg)
    init_db()
    try:
        site_repo.bootstrap_from_env()
    except Exception as exc:
        log_event(f"site bootstrap: {exc}", level="warn", source="app")
    log_event(f"{settings.app_name} started", source="app")
    start_workers()


@app.on_event("shutdown")
def on_shutdown() -> None:
    stop_workers()


def _run(fn, *args, **kwargs):
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(executor, lambda: fn(*args, **kwargs))


class ImportBody(BaseModel):
    text: str
    default_proxy: str = ""


class ImportAuthJsonBody(BaseModel):
    """Paste one or more xAI / CLIProxy auth JSON objects."""

    text: str = ""
    items: List[Dict[str, Any]] = Field(default_factory=list)
    password: str = ""
    proxy: str = ""
    label: str = ""
    upload: bool = True
    site_id: Optional[int] = None


class AccountUpsert(BaseModel):
    email: str
    password: str = ""
    proxy: str = ""
    label: str = ""
    notes: str = ""
    enabled: Optional[bool] = None


class EmailList(BaseModel):
    emails: List[str] = Field(default_factory=list)


class MintBody(BaseModel):
    headless: Optional[bool] = None
    proxy: Optional[str] = None


class SiteBody(BaseModel):
    name: str = "Site"
    adapter: str = "cliproxy_management"
    config: Dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    is_default: bool = False
    notes: str = ""


class SiteUpdateBody(BaseModel):
    name: Optional[str] = None
    adapter: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    enabled: Optional[bool] = None
    notes: Optional[str] = None


class SettingsBody(BaseModel):
    write_sites_mode: Optional[str] = None
    alert_warn_pct: Optional[float] = None
    alert_critical_pct: Optional[float] = None
    enable_desktop_notify: Optional[bool] = None
    setup_completed: Optional[bool] = None
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    alert_webhook_url: Optional[str] = None


class ExportBody(BaseModel):
    include_secrets: bool = False
    include_passwords: bool = False


class PushBody(BaseModel):
    site_id: Optional[int] = None
    all_enabled: bool = False


@app.get("/", response_class=HTMLResponse)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    s = get_settings()
    return {"status": "ok", "app": s.app_name, "version": s.app_version}


@app.get("/api/auth/check")
def api_auth_check(
    x_panel_token: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    s = get_settings()
    required = bool(s.panel_token)
    if not required:
        return {"required": False, "ok": True}
    provided = x_panel_token or ""
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    ok = constant_time_equals(provided, s.panel_token)
    return {"required": True, "ok": ok}


@app.get("/api/overview")
async def api_overview() -> Dict[str, Any]:
    return await _run(overview)


@app.get("/api/accounts")
def api_accounts(
    status: Optional[str] = None,
    q: Optional[str] = None,
    enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    rows = acct.list_accounts(status=status, enabled=enabled, q=q)
    bindings = site_repo.bindings_by_email()
    out = []
    for r in rows:
        item = dict(r)
        pw = item.get("password") or ""
        item["has_password"] = bool(pw)
        item["password"] = "********" if pw else ""
        item["site_bindings"] = bindings.get(item.get("email") or "", [])
        # Friendly type label for UI
        at = str(item.get("account_type") or "").strip().lower()
        item["account_type_label"] = {
            "supergrok": "SuperGrok",
            "free": "Free",
            "team": "Team",
            "unknown": "未知",
        }.get(at, at or "未知")
        out.append(item)
    return {"items": out, "total": len(out)}


@app.post("/api/accounts/classify-types")
async def api_classify_account_types(only_enabled: bool = True) -> Dict[str, Any]:
    """Re-detect SuperGrok / Free / Team from local auth JWTs for all accounts."""
    return await _run(classify_all_account_types, only_enabled=only_enabled)


@app.post("/api/accounts")
def api_upsert_account(body: AccountUpsert) -> Dict[str, Any]:
    try:
        row = acct.upsert_account(
            body.email,
            body.password,
            proxy=body.proxy,
            label=body.label,
            notes=body.notes,
            enabled=body.enabled,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    row = dict(row)
    row["has_password"] = bool(row.get("password"))
    row["password"] = "********" if row.get("password") else ""
    return row


@app.delete("/api/accounts/{email}")
def api_delete_account(email: str, remote: bool = False) -> Dict[str, Any]:
    if remote:
        try:
            delete_remote_auth(email)
        except Exception as exc:
            raise HTTPException(400, str(exc)) from exc
    ok = acct.delete_account(email)
    if not ok:
        raise HTTPException(404, "account not found")
    return {"deleted": True, "email": email}


@app.post("/api/import")
def api_import(body: ImportBody) -> Dict[str, Any]:
    return import_accounts_text(body.text, default_proxy=body.default_proxy)


@app.post("/api/import/file")
async def api_import_file(file: UploadFile = File(...)) -> Dict[str, Any]:
    raw = await file.read()
    text = raw.decode("utf-8", errors="replace")
    return import_accounts_text(text)


@app.post("/api/import/auth-json")
def api_import_auth_json(body: ImportAuthJsonBody) -> Dict[str, Any]:
    """Import pre-minted xAI auth JSON (register machine / cpa_auths style)."""
    if body.items:
        return import_auth_json_items(
            list(body.items),
            password=body.password,
            proxy=body.proxy,
            label=body.label,
            upload=body.upload,
            site_id=body.site_id,
        )
    return import_auth_json_text(
        body.text,
        password=body.password,
        proxy=body.proxy,
        label=body.label,
        upload=body.upload,
        site_id=body.site_id,
    )


@app.post("/api/import/auth-json/files")
async def api_import_auth_json_files(
    files: List[UploadFile] = File(...),
    password: str = Form(""),
    proxy: str = Form(""),
    label: str = Form(""),
    upload: str = Form("true"),
    site_id: Optional[int] = Form(None),
) -> Dict[str, Any]:
    """Multipart upload of one or more ``xai-*.json`` auth files."""
    upload_flag = str(upload or "true").strip().lower() in ("1", "true", "yes", "on")
    sid = int(site_id) if site_id not in (None, "", "null") else None
    items: List[Dict[str, Any]] = []
    errors: List[str] = []
    for f in files or []:
        name = f.filename or "upload.json"
        try:
            raw = await f.read()
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                errors.append(f"{name}: empty file")
                continue
            payload = json.loads(text)
            if not isinstance(payload, dict):
                errors.append(f"{name}: root must be a JSON object")
                continue
            items.append({"payload": payload, "filename": name})
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    result = import_auth_json_items(
        items,
        password=password,
        proxy=proxy,
        label=label,
        upload=upload_flag,
        site_id=sid,
    )
    if errors:
        result["errors"] = list(result.get("errors") or []) + errors
        result["skipped"] = int(result.get("skipped") or 0) + len(errors)
    return result


@app.post("/api/sync")
async def api_sync(site_id: Optional[int] = None) -> Dict[str, Any]:
    try:
        return await _run(sync_from_cpa, site_id)
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc


@app.post("/api/accounts/{email}/refresh")
async def api_refresh_one(email: str) -> Dict[str, Any]:
    try:
        return await _run(refresh_account, email, write_back=True)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/refresh-all")
async def api_refresh_all(force: bool = False) -> Dict[str, Any]:
    return await _run(refresh_all_due, force=force)


@app.post("/api/accounts/{email}/mint")
async def api_mint_one(email: str, body: Optional[MintBody] = None) -> Dict[str, Any]:
    body = body or MintBody()
    try:
        return await _run(mint_account, email, headless=body.headless, proxy=body.proxy)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/mint-batch")
async def api_mint_batch(body: EmailList) -> Dict[str, Any]:
    emails = body.emails or None
    return await _run(mint_batch, emails)


@app.post("/api/accounts/{email}/upload")
async def api_upload_one(email: str, body: Optional[PushBody] = None) -> Dict[str, Any]:
    body = body or PushBody()
    try:
        return await _run(
            upload_account_to_cpa,
            email,
            None,
            site_id=body.site_id,
            all_enabled=body.all_enabled or None,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/accounts/{email}/disable")
def api_disable(email: str) -> Dict[str, Any]:
    if not acct.get_account(email):
        raise HTTPException(404, "not found")
    # Manual disable — clear auto-reenable latch so we don't fight the user
    from .db import set_kv

    acct.update_account_fields(email, enabled=False, status="disabled")
    set_kv(f"quota_auto_disabled:{email.strip().lower()}", "0")
    return {"email": email, "enabled": False}


@app.post("/api/accounts/{email}/enable")
def api_enable(email: str) -> Dict[str, Any]:
    if not acct.get_account(email):
        raise HTTPException(404, "not found")
    from .db import set_kv

    acct.update_account_fields(email, enabled=True)
    set_kv(f"quota_auto_disabled:{email.strip().lower()}", "0")
    return {"email": email, "enabled": True}


@app.post("/api/quota/process-reenables")
async def api_process_quota_reenables() -> Dict[str, Any]:
    """Manually run free-quota cool-down re-enable pass."""
    return await _run(process_free_quota_reenables)


@app.get("/api/auto-register/status")
def api_auto_register_status() -> Dict[str, Any]:
    """Preview free-pool counts and whether a replenish would run."""
    return evaluate_auto_register(force=False)


@app.get("/api/register/hub")
def api_register_hub() -> Dict[str, Any]:
    """Unified register + free-pool dashboard for the panel."""
    return register_hub_status()


@app.post("/api/auto-register/run")
async def api_auto_register_run(force: bool = False) -> Dict[str, Any]:
    """Run auto free-account replenish (register CLI + import).

    ``force=true`` ignores min-free gate (still respects path / lock).
    May open a browser via grok-register — host only.
    """
    return await _run(run_auto_register, force=force)


@app.post("/api/register/import-latest")
async def api_register_import_latest(upload: bool = True) -> Dict[str, Any]:
    """Import latest accounts_*.txt + cpa_auths from CPA_XAI_PATH without registering."""
    from .auto_register import _import_latest_batch, _register_root

    root = _register_root()
    if not root:
        raise HTTPException(400, "CPA_XAI_PATH invalid or grok-register not found")
    return await _run(lambda: _import_latest_batch(root, upload=upload))


@app.get("/api/events")
def api_events(limit: int = 100) -> Dict[str, Any]:
    return {"items": list_events(limit=limit)}


@app.get("/api/jobs")
def api_jobs(limit: int = 50) -> Dict[str, Any]:
    return {"items": list_jobs(limit=limit)}


@app.get("/api/usage")
async def api_usage(
    refresh: bool = False,
    weekly: bool = False,
    force: bool = True,
    sort: str = "usage_desc",
) -> Dict[str, Any]:
    """Usage overview.

    - ``refresh=true``: also pull CPA/relay call stats (slower; use 同步活跃站 for that).
    - ``weekly=true``: pull SuperGrok weekly quota (fast path; default force full re-fetch).
    """
    if refresh:
        try:
            await _run(sync_from_cpa)
        except Exception as exc:
            raise HTTPException(500, str(exc)) from exc
    if weekly:
        try:
            await _run(sync_weekly_quota_all, force=force)
        except Exception as exc:
            raise HTTPException(500, str(exc)) from exc
    return await _run(usage_overview, sort=sort)


@app.post("/api/usage/weekly")
async def api_usage_weekly(force: bool = True) -> Dict[str, Any]:
    """Force-refresh official weekly quota only (does not re-sync relay auth files)."""
    try:
        result = await _run(sync_weekly_quota_all, force=force)
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc
    overview_data = await _run(usage_overview, sort="usage_desc")
    return {"sync": result, "usage": overview_data}


@app.get("/api/recommend")
async def api_recommend(
    limit: int = 5,
    min_remaining: Optional[float] = None,
) -> Dict[str, Any]:
    return await _run(
        recommend_accounts,
        limit=limit,
        min_remaining=min_remaining,
        only_active=True,
    )


@app.get("/api/accounts/{email}/usage")
async def api_account_usage(
    email: str,
    refresh: bool = False,
    weekly: bool = False,
) -> Dict[str, Any]:
    if refresh:
        try:
            await _run(sync_from_cpa)
        except Exception as exc:
            raise HTTPException(500, str(exc)) from exc
    if weekly:
        try:
            await _run(sync_weekly_quota, email)
        except Exception as exc:
            log_event(
                f"weekly quota one-shot failed: {exc}",
                level="warn",
                source="quota",
                email=email,
            )
    data = await _run(usage_overview, sort="usage_desc")
    email_l = email.strip().lower()
    for item in data.get("items") or []:
        if str(item.get("email") or "").lower() == email_l:
            return {
                "note": data.get("note"),
                "thresholds": data.get("thresholds"),
                "item": item,
            }
    raise HTTPException(404, "account not found")


# ── Sites ──────────────────────────────────────────────────────────


@app.get("/api/adapters")
def api_adapters() -> Dict[str, Any]:
    return {"items": site_repo.adapters_info()}


@app.get("/api/sites")
def api_list_sites() -> Dict[str, Any]:
    return {
        "items": site_repo.list_sites(),
        "active": site_repo.get_default_site(reveal=False),
        "adapters": site_repo.adapters_info(),
    }


@app.post("/api/sites")
def api_create_site(body: SiteBody) -> Dict[str, Any]:
    try:
        return site_repo.create_site(
            name=body.name,
            adapter=body.adapter,
            config=body.config,
            enabled=body.enabled,
            is_default=body.is_default,
            notes=body.notes,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/sites/{site_id}")
def api_get_site(site_id: int) -> Dict[str, Any]:
    row = site_repo.get_site(site_id)
    if not row:
        raise HTTPException(404, "site not found")
    return row


@app.patch("/api/sites/{site_id}")
def api_update_site(site_id: int, body: SiteUpdateBody) -> Dict[str, Any]:
    try:
        return site_repo.update_site(
            site_id,
            name=body.name,
            adapter=body.adapter,
            config=body.config,
            enabled=body.enabled,
            notes=body.notes,
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/sites/{site_id}")
def api_delete_site(site_id: int) -> Dict[str, Any]:
    try:
        site_repo.delete_site(site_id)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"deleted": True, "id": site_id}


@app.post("/api/sites/{site_id}/default")
def api_set_default_site(site_id: int) -> Dict[str, Any]:
    try:
        return site_repo.set_default_site(site_id)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/sites/{site_id}/test")
async def api_test_site(site_id: int) -> Dict[str, Any]:
    try:
        return await _run(test_site_connection, site_id)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/sites/{site_id}/sync")
async def api_sync_site(site_id: int) -> Dict[str, Any]:
    try:
        return await _run(sync_from_cpa, site_id)
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc


@app.post("/api/sites/{site_id}/push-all")
async def api_push_all(site_id: int) -> Dict[str, Any]:
    def _push():
        ok = fail = skip = 0
        details = []
        for row in acct.list_accounts(enabled=True):
            email = row["email"]
            from .services import load_auth_cache

            if not load_auth_cache(email):
                skip += 1
                details.append({"email": email, "ok": False, "skipped": True})
                continue
            try:
                upload_account_to_cpa(email, site_id=site_id)
                ok += 1
                details.append({"email": email, "ok": True})
            except Exception as exc:
                fail += 1
                details.append({"email": email, "ok": False, "error": str(exc)})
        return {"ok": ok, "fail": fail, "skipped": skip, "details": details}

    return await _run(_push)


# ── Settings / export ──────────────────────────────────────────────


@app.get("/api/settings")
def api_settings() -> Dict[str, Any]:
    return panel_settings_view()


@app.put("/api/settings")
def api_settings_put(body: SettingsBody) -> Dict[str, Any]:
    data = body.model_dump(exclude_none=True)
    try:
        return update_panel_settings(data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/export")
def api_export(body: ExportBody) -> Dict[str, Any]:
    return export_bundle(
        include_secrets=body.include_secrets,
        include_passwords=body.include_passwords,
    )


@app.post("/api/import/bundle")
def api_import_bundle(body: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return import_bundle(body)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


# ── Ops: notify / remint guard / backup ─────────────────────────────


@app.post("/api/notify/test")
def api_notify_test() -> Dict[str, Any]:
    return test_notify_channels()


@app.get("/api/remint/circuits")
def api_remint_circuits() -> Dict[str, Any]:
    return {"items": list_open_circuits()}


@app.post("/api/remint/reset")
def api_remint_reset(email: Optional[str] = None) -> Dict[str, Any]:
    n = reset_remint_guard(email)
    return {"cleared": n, "email": email or "*"}


@app.get("/api/backups")
def api_list_backups() -> Dict[str, Any]:
    return {"items": list_backups(limit=30)}


@app.post("/api/backups")
async def api_create_backup() -> Dict[str, Any]:
    try:
        return await _run(create_backup, label="manual")
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc
