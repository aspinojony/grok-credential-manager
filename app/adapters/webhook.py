"""Webhook push adapter — fire-and-forget credential push on upload."""

from __future__ import annotations

import json
from typing import Any

import httpx

from .base import AdapterError, AuthSiteAdapter, CredentialInfo


class WebhookPushAdapter(AuthSiteAdapter):
    adapter_type = "webhook_push"
    display_name = "Webhook Push"
    description = (
        "续期/上传时 POST 完整 auth JSON 到你的 webhook。"
        "list/download 不可用（只推送）。适合自定义中转站接入。"
    )

    def __init__(self, site: dict[str, Any]):
        super().__init__(site)
        self.url = str(self.config.get("url") or self.config.get("base_url") or "").strip()
        self.key = str(self.config.get("management_key") or self.config.get("token") or "")
        self.timeout = float(self.config.get("timeout") or 30)
        self.method = str(self.config.get("method") or "POST").upper()

    @classmethod
    def config_schema(cls) -> list[dict[str, Any]]:
        return [
            {
                "key": "url",
                "label": "Webhook URL",
                "type": "url",
                "required": True,
                "placeholder": "https://your-relay.example/hooks/xai-auth",
            },
            {
                "key": "management_key",
                "label": "Bearer / Token (optional)",
                "type": "password",
                "required": False,
                "secret": True,
            },
            {
                "key": "method",
                "label": "HTTP method",
                "type": "text",
                "required": False,
                "placeholder": "POST",
            },
        ]

    def capabilities(self) -> dict[str, bool]:
        return {
            "list": False,
            "download": False,
            "upload": True,
            "delete": False,
            "usage_stats": False,
            "multi_write": True,
        }

    def test_connection(self) -> dict[str, Any]:
        if not self.url:
            return {"ok": False, "message": "url required", "adapter": self.adapter_type}
        # lightweight HEAD/OPTIONS; some webhooks only accept POST
        return {
            "ok": True,
            "adapter": self.adapter_type,
            "url": self.url,
            "message": "已配置 webhook（上传时会真实探测）",
        }

    def list_credentials(self) -> list[CredentialInfo]:
        return []

    def download(self, name: str) -> dict[str, Any]:
        raise AdapterError("webhook adapter does not support download", status_code=501)

    def upload(self, name: str, payload: dict[str, Any] | bytes | str) -> None:
        if not self.url:
            raise AdapterError("webhook url not configured")
        if isinstance(payload, dict):
            body = {**payload, "_credential_name": name}
            content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            content = payload.encode("utf-8")
        else:
            content = payload
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Credential-Name": name,
        }
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
            resp = client.request(self.method, self.url, content=content, headers=headers)
        if resp.status_code >= 400:
            raise AdapterError(
                f"webhook HTTP {resp.status_code}: {resp.text[:300]}",
                status_code=resp.status_code,
            )

    def delete(self, name: str) -> None:
        # optional soft notify
        return
