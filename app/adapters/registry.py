"""Adapter type registry and factory."""

from __future__ import annotations

from typing import Any, Type

from .base import AuthSiteAdapter
from .cliproxy import CliproxyManagementAdapter
from .generic_http import GenericHttpAdapter
from .local_files import LocalFilesAdapter
from .webhook import WebhookPushAdapter

_REGISTRY: dict[str, Type[AuthSiteAdapter]] = {
    CliproxyManagementAdapter.adapter_type: CliproxyManagementAdapter,
    LocalFilesAdapter.adapter_type: LocalFilesAdapter,
    GenericHttpAdapter.adapter_type: GenericHttpAdapter,
    WebhookPushAdapter.adapter_type: WebhookPushAdapter,
}


def list_adapter_types() -> list[str]:
    return list(_REGISTRY.keys())


def adapter_catalog() -> list[dict[str, Any]]:
    items = []
    for key, cls in _REGISTRY.items():
        items.append(
            {
                "type": key,
                "name": cls.display_name,
                "description": cls.description,
                "schema": cls.config_schema(),
            }
        )
    return items


def build_adapter(site: dict[str, Any]) -> AuthSiteAdapter:
    adapter_type = str(site.get("adapter") or site.get("adapter_type") or "").strip()
    cls = _REGISTRY.get(adapter_type)
    if not cls:
        raise ValueError(f"unknown adapter type: {adapter_type}")
    # ensure secrets decrypted into a working view
    view = dict(site)
    cfg = view.get("config")
    if isinstance(cfg, str):
        import json

        try:
            cfg = json.loads(cfg or "{}")
        except Exception:
            cfg = {}
    view["config"] = cfg if isinstance(cfg, dict) else {}
    # promote common secrets
    if view.get("management_key") and "management_key" not in view["config"]:
        view["config"]["management_key"] = view["management_key"]
    if view.get("base_url") and "base_url" not in view["config"]:
        view["config"]["base_url"] = view["base_url"]
    return cls(view)


def get_adapter_for_site(site: dict[str, Any]) -> AuthSiteAdapter:
    return build_adapter(site)
