"""Site (relay) repository."""

from __future__ import annotations

import json
import time
from typing import Any

from .adapters import adapter_catalog, build_adapter, list_adapter_types
from .crypto import decrypt_secret, encrypt_secret, mask_secret
from .db import connect, get_kv, row_to_dict, set_kv

SECRET_CONFIG_KEYS = {
    "management_key",
    "token",
    "password",
    "secret",
    "api_key",
    "api-key",
}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _parse_config(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _encrypt_config(cfg: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in (cfg or {}).items():
        if v is None:
            continue
        if k in SECRET_CONFIG_KEYS and isinstance(v, str) and v and not v.startswith("***"):
            out[k] = encrypt_secret(v)
        else:
            out[k] = v
    return out


def _decrypt_config(cfg: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in (cfg or {}).items():
        if k in SECRET_CONFIG_KEYS and isinstance(v, str):
            out[k] = decrypt_secret(v)
        else:
            out[k] = v
    return out


def _public_site(row: dict[str, Any] | None, *, reveal: bool = False) -> dict[str, Any] | None:
    if not row:
        return None
    item = dict(row)
    cfg = _parse_config(item.get("config_json"))
    if reveal:
        cfg = _decrypt_config(cfg)
    else:
        dec = _decrypt_config(cfg)
        masked = {}
        for k, v in dec.items():
            if k in SECRET_CONFIG_KEYS and isinstance(v, str) and v:
                masked[k] = mask_secret(v)
            else:
                masked[k] = v
        cfg = masked
    item["config"] = cfg
    item["adapter_type"] = item.get("adapter") or ""
    item.pop("config_json", None)
    # convenience
    item["base_url"] = cfg.get("base_url") or cfg.get("url") or cfg.get("path") or ""
    item["has_secret"] = any(
        bool(_decrypt_config(_parse_config(row.get("config_json"))).get(k))
        for k in SECRET_CONFIG_KEYS
    )
    item["enabled"] = bool(item.get("enabled"))
    item["is_default"] = bool(item.get("is_default"))
    return item


def list_sites(*, include_disabled: bool = True) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM sites ORDER BY is_default DESC, id ASC"
        ).fetchall()
    out = []
    for r in rows:
        d = row_to_dict(r)
        if not include_disabled and not d.get("enabled"):
            continue
        pub = _public_site(d)
        if pub:
            out.append(pub)
    return out


def get_site(site_id: int, *, reveal: bool = False) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM sites WHERE id=?", (site_id,)).fetchone()
    return _public_site(row_to_dict(row), reveal=reveal)


def get_site_raw(site_id: int) -> dict[str, Any] | None:
    """Site with decrypted secrets for adapter use."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM sites WHERE id=?", (site_id,)).fetchone()
    d = row_to_dict(row)
    if not d:
        return None
    cfg = _decrypt_config(_parse_config(d.get("config_json")))
    d["config"] = cfg
    d["adapter"] = d.get("adapter") or ""
    d["management_key"] = cfg.get("management_key") or ""
    d["base_url"] = cfg.get("base_url") or cfg.get("url") or cfg.get("path") or ""
    return d


def get_default_site(*, reveal: bool = False) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM sites WHERE is_default=1 AND enabled=1 ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if not row:
            row = conn.execute(
                "SELECT * FROM sites WHERE enabled=1 ORDER BY id ASC LIMIT 1"
            ).fetchone()
    if reveal:
        d = row_to_dict(row)
        if not d:
            return None
        return get_site_raw(int(d["id"]))
    return _public_site(row_to_dict(row), reveal=False)


def set_default_site(site_id: int) -> dict[str, Any]:
    with connect() as conn:
        exists = conn.execute("SELECT id FROM sites WHERE id=?", (site_id,)).fetchone()
        if not exists:
            raise ValueError("site not found")
        conn.execute("UPDATE sites SET is_default=0")
        conn.execute(
            "UPDATE sites SET is_default=1, enabled=1, updated_at=? WHERE id=?",
            (_now(), site_id),
        )
    set_kv("active_site_id", str(site_id))
    return get_site(site_id)  # type: ignore[return-value]


def create_site(
    *,
    name: str,
    adapter: str,
    config: dict[str, Any] | None = None,
    enabled: bool = True,
    is_default: bool = False,
    notes: str = "",
) -> dict[str, Any]:
    name = (name or "").strip() or "Site"
    adapter = (adapter or "").strip()
    if adapter not in list_adapter_types():
        raise ValueError(f"unknown adapter: {adapter}")
    cfg = _encrypt_config(config or {})
    now = _now()
    with connect() as conn:
        if is_default:
            conn.execute("UPDATE sites SET is_default=0")
        # first site becomes default
        count = conn.execute("SELECT COUNT(1) AS c FROM sites").fetchone()
        c = int(count["c"] if count else 0)
        if c == 0:
            is_default = True
        cur = conn.execute(
            """
            INSERT INTO sites(name, adapter, config_json, enabled, is_default, notes, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                name,
                adapter,
                json.dumps(cfg, ensure_ascii=False),
                1 if enabled else 0,
                1 if is_default else 0,
                notes or "",
                now,
                now,
            ),
        )
        site_id = int(cur.lastrowid)
    if is_default:
        set_kv("active_site_id", str(site_id))
    return get_site(site_id)  # type: ignore[return-value]


def update_site(
    site_id: int,
    *,
    name: str | None = None,
    adapter: str | None = None,
    config: dict[str, Any] | None = None,
    enabled: bool | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    row = get_site_raw(site_id)
    if not row:
        raise ValueError("site not found")
    fields: dict[str, Any] = {"updated_at": _now()}
    if name is not None:
        fields["name"] = name.strip() or row["name"]
    if adapter is not None:
        if adapter not in list_adapter_types():
            raise ValueError(f"unknown adapter: {adapter}")
        fields["adapter"] = adapter
    if notes is not None:
        fields["notes"] = notes
    if enabled is not None:
        fields["enabled"] = 1 if enabled else 0
    if config is not None:
        # merge: keep old secrets if new value is empty / masked
        old_cfg = _decrypt_config(_parse_config(row.get("config") or {}))
        if not old_cfg and row.get("config_json"):
            old_cfg = _decrypt_config(_parse_config(row.get("config_json")))
        # get_site_raw already decrypted into config
        old_cfg = dict(row.get("config") or {})
        merged = dict(old_cfg)
        for k, v in config.items():
            if v is None:
                continue
            if isinstance(v, str) and (v == "" or v.startswith("***")):
                continue  # keep previous secret
            merged[k] = v
        fields["config_json"] = json.dumps(_encrypt_config(merged), ensure_ascii=False)
    sets = ", ".join(f"{k}=?" for k in fields)
    with connect() as conn:
        conn.execute(
            f"UPDATE sites SET {sets} WHERE id=?",
            (*fields.values(), site_id),
        )
    return get_site(site_id)  # type: ignore[return-value]


def delete_site(site_id: int) -> None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM sites WHERE id=?", (site_id,)).fetchone()
        if not row:
            raise ValueError("site not found")
        was_default = bool(row["is_default"])
        conn.execute("DELETE FROM site_bindings WHERE site_id=?", (site_id,))
        conn.execute("DELETE FROM sites WHERE id=?", (site_id,))
        if was_default:
            nxt = conn.execute(
                "SELECT id FROM sites WHERE enabled=1 ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if nxt:
                conn.execute("UPDATE sites SET is_default=0")
                conn.execute(
                    "UPDATE sites SET is_default=1 WHERE id=?",
                    (nxt["id"],),
                )
                set_kv("active_site_id", str(nxt["id"]))
            else:
                set_kv("active_site_id", "")


def site_for_adapter(site_id: int | None = None) -> dict[str, Any]:
    if site_id:
        raw = get_site_raw(site_id)
        if not raw:
            raise ValueError(f"site {site_id} not found")
        return raw
    raw = get_default_site(reveal=True)
    if not raw:
        raise ValueError("no site configured; add a relay site first")
    return raw


def get_adapter(site_id: int | None = None):
    return build_adapter(site_for_adapter(site_id))


def upsert_binding(
    email: str,
    site_id: int,
    *,
    remote_name: str = "",
    last_sync_at: str = "",
    last_sync_status: str = "",
    last_sync_error: str = "",
) -> None:
    email = email.strip().lower()
    now = _now()
    with connect() as conn:
        existing = conn.execute(
            "SELECT id FROM site_bindings WHERE email=? AND site_id=?",
            (email, site_id),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE site_bindings SET remote_name=?, last_sync_at=?, last_sync_status=?,
                last_sync_error=?, updated_at=? WHERE email=? AND site_id=?
                """,
                (
                    remote_name,
                    last_sync_at or now,
                    last_sync_status,
                    last_sync_error[:500] if last_sync_error else "",
                    now,
                    email,
                    site_id,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO site_bindings(
                    email, site_id, remote_name, last_sync_at, last_sync_status,
                    last_sync_error, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    email,
                    site_id,
                    remote_name,
                    last_sync_at or now,
                    last_sync_status,
                    last_sync_error[:500] if last_sync_error else "",
                    now,
                    now,
                ),
            )


def list_bindings(email: str | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if email:
            rows = conn.execute(
                "SELECT * FROM site_bindings WHERE email=? ORDER BY site_id",
                (email.strip().lower(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM site_bindings ORDER BY email, site_id"
            ).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def bindings_by_email() -> dict[str, list[dict[str, Any]]]:
    sites = {s["id"]: s for s in list_sites()}
    out: dict[str, list[dict[str, Any]]] = {}
    for b in list_bindings():
        email = b.get("email") or ""
        sid = int(b.get("site_id") or 0)
        site = sites.get(sid) or {}
        item = {
            "site_id": sid,
            "site_name": site.get("name") or f"#{sid}",
            "adapter": site.get("adapter") or "",
            "remote_name": b.get("remote_name") or "",
            "last_sync_at": b.get("last_sync_at") or "",
            "last_sync_status": b.get("last_sync_status") or "",
            "last_sync_error": b.get("last_sync_error") or "",
        }
        out.setdefault(email, []).append(item)
    return out


def bootstrap_from_env() -> dict[str, Any] | None:
    """If no sites exist, import CPA_BASE_URL / CPA_MANAGEMENT_KEY from env."""
    from .config import get_settings

    existing = list_sites()
    if existing:
        return existing[0]
    settings = get_settings()
    base = (settings.cpa_base_url or "").strip()
    key = (settings.cpa_management_key or "").strip()
    if not base and not key:
        # still create local_files default for zero-config local use
        return create_site(
            name="Local Export",
            adapter="local_files",
            config={"path": "./data/export"},
            is_default=True,
            notes="auto-created default local target",
        )
    if base:
        return create_site(
            name="Default Relay",
            adapter="cliproxy_management",
            config={"base_url": base.rstrip("/"), "management_key": key},
            is_default=True,
            notes="imported from CPA_BASE_URL / CPA_MANAGEMENT_KEY",
        )
    return None


def adapters_info() -> list[dict[str, Any]]:
    return adapter_catalog()
