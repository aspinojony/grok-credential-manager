"""Backward-compatible thin wrapper around active site adapter.

Prefer `app.sites.get_adapter()` / `app.services` multi-site helpers for new code.
"""

from __future__ import annotations

from typing import Any

from .adapters.base import AdapterError
from .sites import get_adapter, get_default_site, get_site_raw


class CpaError(RuntimeError):
    def __init__(self, message: str, status_code=None, body: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def _wrap(exc: Exception) -> CpaError:
    if isinstance(exc, AdapterError):
        return CpaError(str(exc), status_code=exc.status_code, body=exc.body)
    return CpaError(str(exc))


class CpaClient:
    """Adapter-backed client. site_id=None uses the default/active site."""

    def __init__(
        self,
        base_url=None,
        management_key=None,
        timeout: float = 60.0,
        site_id: int | None = None,
    ):
        self.site_id = site_id
        self._base_url = base_url
        self._management_key = management_key
        self.timeout = timeout
        if site_id is None and base_url:
            # ephemeral ad-hoc cliproxy client (tests / migration)
            self._ephemeral = {
                "id": 0,
                "name": "ephemeral",
                "adapter": "cliproxy_management",
                "config": {
                    "base_url": str(base_url).rstrip("/"),
                    "management_key": management_key or "",
                    "timeout": timeout,
                },
            }
        else:
            self._ephemeral = None

    def _adapter(self):
        if self._ephemeral:
            from .adapters import build_adapter

            return build_adapter(self._ephemeral)
        try:
            return get_adapter(self.site_id)
        except Exception as exc:
            raise CpaError(str(exc)) from exc

    @property
    def base(self) -> str:
        if self._ephemeral:
            return self._ephemeral["config"]["base_url"]
        try:
            site = get_site_raw(self.site_id) if self.site_id else get_default_site(reveal=True)
            return str((site or {}).get("base_url") or "")
        except Exception:
            return ""

    def list_auth_files(self) -> list[dict[str, Any]]:
        try:
            return [c.to_dict() for c in self._adapter().list_credentials()]
        except Exception as exc:
            raise _wrap(exc) from exc

    def download_auth_file(self, name: str) -> dict[str, Any]:
        try:
            return self._adapter().download(name)
        except Exception as exc:
            raise _wrap(exc) from exc

    def upload_auth_file(self, name: str, payload: dict[str, Any] | bytes | str) -> None:
        try:
            self._adapter().upload(name, payload)
        except Exception as exc:
            raise _wrap(exc) from exc

    def delete_auth_file(self, name: str) -> None:
        try:
            self._adapter().delete(name)
        except Exception as exc:
            raise _wrap(exc) from exc

    def get_config(self) -> dict[str, Any]:
        ad = self._adapter()
        if hasattr(ad, "request"):
            try:
                _, data = ad.request("GET", "/v0/management/config")  # type: ignore[attr-defined]
                return data if isinstance(data, dict) else {"raw": data}
            except Exception as exc:
                raise _wrap(exc) from exc
        return {}

    def get_api_keys(self) -> list[str]:
        ad = self._adapter()
        if hasattr(ad, "request"):
            try:
                _, data = ad.request("GET", "/v0/management/api-keys")  # type: ignore[attr-defined]
                if isinstance(data, dict):
                    keys = data.get("api-keys") or data.get("api_keys") or []
                    return list(keys) if isinstance(keys, list) else []
            except Exception as exc:
                raise _wrap(exc) from exc
        return []
