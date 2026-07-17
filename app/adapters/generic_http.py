"""Generic HTTP adapter with URL templates.

Config keys:
  base_url
  management_key (optional Bearer)
  list_path       default /v0/management/auth-files
  download_path   default /v0/management/auth-files/download?name={name}
  upload_path     default /v0/management/auth-files?name={name}
  delete_path     default /v0/management/auth-files?name={name}
  list_method / download_method / upload_method / delete_method
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import httpx

from .base import AdapterError, AuthSiteAdapter, CredentialInfo


class GenericHttpAdapter(AuthSiteAdapter):
    adapter_type = "generic_http"
    display_name = "Generic HTTP"
    description = (
        "自定义 HTTP 管理 API。路径可用 {name} 占位符；"
        "默认布局兼容 CLIProxy，也可改成你自己的中转路由。"
    )

    def __init__(self, site: dict[str, Any]):
        super().__init__(site)
        self.base = str(self.config.get("base_url") or "").rstrip("/")
        self.key = str(self.config.get("management_key") or "")
        self.timeout = float(self.config.get("timeout") or 60)
        self.list_path = str(self.config.get("list_path") or "/v0/management/auth-files")
        self.download_path = str(
            self.config.get("download_path")
            or "/v0/management/auth-files/download?name={name}"
        )
        self.upload_path = str(
            self.config.get("upload_path") or "/v0/management/auth-files?name={name}"
        )
        self.delete_path = str(
            self.config.get("delete_path") or "/v0/management/auth-files?name={name}"
        )
        self.list_method = str(self.config.get("list_method") or "GET").upper()
        self.download_method = str(self.config.get("download_method") or "GET").upper()
        self.upload_method = str(self.config.get("upload_method") or "POST").upper()
        self.delete_method = str(self.config.get("delete_method") or "DELETE").upper()

    @classmethod
    def config_schema(cls) -> list[dict[str, Any]]:
        return [
            {"key": "base_url", "label": "Base URL", "type": "url", "required": True},
            {
                "key": "management_key",
                "label": "Bearer Token (optional)",
                "type": "password",
                "required": False,
                "secret": True,
            },
            {
                "key": "list_path",
                "label": "List path",
                "type": "text",
                "required": False,
                "placeholder": "/v0/management/auth-files",
            },
            {
                "key": "download_path",
                "label": "Download path",
                "type": "text",
                "required": False,
                "placeholder": "/v0/management/auth-files/download?name={name}",
            },
            {
                "key": "upload_path",
                "label": "Upload path",
                "type": "text",
                "required": False,
                "placeholder": "/v0/management/auth-files?name={name}",
            },
            {
                "key": "delete_path",
                "label": "Delete path",
                "type": "text",
                "required": False,
                "placeholder": "/v0/management/auth-files?name={name}",
            },
        ]

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.key:
            h["Authorization"] = f"Bearer {self.key}"
        return h

    def _url(self, template: str, name: str = "") -> str:
        path = template.replace("{name}", quote(name, safe=""))
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return f"{self.base}{path}"

    def _request(self, method: str, url: str, **kwargs):
        with httpx.Client(timeout=self.timeout, verify=True, follow_redirects=True) as client:
            try:
                resp = client.request(method, url, headers=self._headers(), **kwargs)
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
        return data

    def test_connection(self) -> dict[str, Any]:
        try:
            files = self.list_credentials()
            return {
                "ok": True,
                "adapter": self.adapter_type,
                "base_url": self.base,
                "credential_count": len(files),
                "message": f"连通正常，列表 {len(files)} 条",
            }
        except Exception as exc:
            return {"ok": False, "adapter": self.adapter_type, "message": str(exc)}

    def list_credentials(self) -> list[CredentialInfo]:
        data = self._request(self.list_method, self._url(self.list_path))
        if isinstance(data, dict):
            files = data.get("files") or data.get("items") or data.get("data") or []
        elif isinstance(data, list):
            files = data
        else:
            files = []
        out: list[CredentialInfo] = []
        for f in files:
            if not isinstance(f, dict):
                continue
            name = str(f.get("name") or f.get("id") or f.get("filename") or "")
            email = str(f.get("email") or f.get("account") or "").lower()
            out.append(
                CredentialInfo(
                    name=name,
                    email=email,
                    status=str(f.get("status") or "unknown"),
                    success=int(f.get("success") or 0),
                    failed=int(f.get("failed") or 0),
                    unavailable=bool(f.get("unavailable")),
                    raw=f,
                )
            )
        return out

    def download(self, name: str) -> dict[str, Any]:
        data = self._request(self.download_method, self._url(self.download_path, name))
        if not isinstance(data, dict):
            raise AdapterError("download did not return JSON object")
        return data

    def upload(self, name: str, payload: dict[str, Any] | bytes | str) -> None:
        if isinstance(payload, dict):
            content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            content = payload.encode("utf-8")
        else:
            content = payload
        headers = self._headers()
        headers["Content-Type"] = "application/json"
        with httpx.Client(timeout=self.timeout, verify=True, follow_redirects=True) as client:
            resp = client.request(
                self.upload_method,
                self._url(self.upload_path, name),
                content=content,
                headers=headers,
            )
        if resp.status_code >= 400:
            raise AdapterError(
                f"upload HTTP {resp.status_code}: {resp.text[:300]}",
                status_code=resp.status_code,
            )

    def delete(self, name: str) -> None:
        self._request(self.delete_method, self._url(self.delete_path, name))
