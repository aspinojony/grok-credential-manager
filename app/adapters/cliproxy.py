"""CLIProxy / CPA-style management API adapter.

Compatible with endpoints:
  GET    /v0/management/auth-files
  GET    /v0/management/auth-files/download?name=
  POST   /v0/management/auth-files?name=
  DELETE /v0/management/auth-files?name=
  GET    /v0/management/config  (optional)
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import httpx

from .base import AdapterError, AuthSiteAdapter, CredentialInfo


class CliproxyManagementAdapter(AuthSiteAdapter):
    adapter_type = "cliproxy_management"
    display_name = "CLIProxy / CPA Management"
    description = (
        "CLIProxyAPI / CPA 管理口：Bearer management key + /v0/management/auth-files。"
        "兼容多数基于 CLIProxy 的 Grok/xAI 中转站。"
    )

    def __init__(self, site: dict[str, Any]):
        super().__init__(site)
        self.base = str(self.config.get("base_url") or site.get("base_url") or "").rstrip("/")
        self.key = str(self.config.get("management_key") or site.get("management_key") or "")
        self.timeout = float(self.config.get("timeout") or 60)

    @classmethod
    def config_schema(cls) -> list[dict[str, Any]]:
        return [
            {
                "key": "base_url",
                "label": "Base URL",
                "type": "url",
                "required": True,
                "placeholder": "https://your-cliproxy.example",
            },
            {
                "key": "management_key",
                "label": "Management Key",
                "type": "password",
                "required": True,
                "secret": True,
            },
            {
                "key": "timeout",
                "label": "Timeout (sec)",
                "type": "number",
                "required": False,
                "placeholder": "60",
            },
        ]

    def capabilities(self) -> dict[str, bool]:
        caps = super().capabilities()
        caps["usage_stats"] = True
        return caps

    def _headers(self) -> dict[str, str]:
        if not self.key:
            raise AdapterError("management_key is not configured")
        return {
            "Authorization": f"Bearer {self.key}",
            "Accept": "application/json",
        }

    def request(
        self,
        method: str,
        path: str,
        *,
        content=None,
        json_body: Any = None,
        headers=None,
    ):
        if not self.base:
            raise AdapterError("base_url is not configured")
        hdrs = self._headers()
        if headers:
            hdrs.update(headers)
        url = f"{self.base}{path}"
        with httpx.Client(timeout=self.timeout, verify=True, follow_redirects=True) as client:
            try:
                resp = client.request(
                    method,
                    url,
                    content=content,
                    json=json_body,
                    headers=hdrs,
                )
            except httpx.HTTPError as exc:
                raise AdapterError(f"request failed: {exc}") from exc
        text = resp.text
        try:
            data = resp.json() if text else None
        except Exception:
            data = text
        if resp.status_code >= 400:
            raise AdapterError(
                f"HTTP {resp.status_code}: {text[:300]}",
                status_code=resp.status_code,
                body=text,
            )
        return resp.status_code, data

    def test_connection(self) -> dict[str, Any]:
        try:
            files = self.list_credentials()
            version = ""
            try:
                _, cfg = self.request("GET", "/v0/management/config")
                if isinstance(cfg, dict):
                    version = str(cfg.get("version") or cfg.get("app") or "")[:80]
            except Exception:
                pass
            return {
                "ok": True,
                "adapter": self.adapter_type,
                "base_url": self.base,
                "credential_count": len(files),
                "version": version,
                "message": f"连通正常，远端凭证 {len(files)} 个",
            }
        except Exception as exc:
            return {
                "ok": False,
                "adapter": self.adapter_type,
                "base_url": self.base,
                "message": str(exc),
            }

    def list_credentials(self) -> list[CredentialInfo]:
        _, data = self.request("GET", "/v0/management/auth-files")
        if isinstance(data, dict):
            files = data.get("files") or []
        elif isinstance(data, list):
            files = data
        else:
            files = []
        out: list[CredentialInfo] = []
        for f in files:
            if not isinstance(f, dict):
                continue
            name = str(f.get("name") or f.get("id") or "")
            email = str(f.get("email") or f.get("account") or "").strip().lower()
            if not email and name.startswith("xai-") and name.endswith(".json"):
                email = name[4:-5]
            status = str(f.get("status") or "unknown")
            out.append(
                CredentialInfo(
                    name=name,
                    email=email,
                    status=status,
                    success=int(f.get("success") or 0),
                    failed=int(f.get("failed") or 0),
                    unavailable=bool(f.get("unavailable")),
                    disabled=bool(f.get("disabled")),
                    last_refresh=str(f.get("last_refresh") or ""),
                    status_message=str(f.get("status_message") or ""),
                    recent_requests=list(f.get("recent_requests") or [])
                    if isinstance(f.get("recent_requests"), list)
                    else [],
                    raw=f,
                )
            )
        return out

    def download(self, name: str) -> dict[str, Any]:
        enc = quote(name, safe="")
        _, data = self.request("GET", f"/v0/management/auth-files/download?name={enc}")
        if not isinstance(data, dict):
            raise AdapterError(f"unexpected download payload for {name}")
        return data

    def upload(self, name: str, payload: dict[str, Any] | bytes | str) -> None:
        if isinstance(payload, dict):
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        elif isinstance(payload, str):
            raw = payload.encode("utf-8")
        else:
            raw = payload
        enc = quote(name, safe="")
        self.request(
            "POST",
            f"/v0/management/auth-files?name={enc}",
            content=raw,
            headers={"Content-Type": "application/json"},
        )

    def delete(self, name: str) -> None:
        enc = quote(name, safe="")
        try:
            self.request("DELETE", f"/v0/management/auth-files?name={enc}")
        except AdapterError as exc:
            if exc.status_code == 404:
                self.request("DELETE", f"/v0/management/auth-files?name={enc}&confirm=1")
            else:
                raise
