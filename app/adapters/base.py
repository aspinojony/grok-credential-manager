"""Abstract auth-site adapter interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class AdapterError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None, body: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


@dataclass
class CredentialInfo:
    name: str
    email: str = ""
    status: str = "unknown"
    success: int = 0
    failed: int = 0
    unavailable: bool = False
    disabled: bool = False
    last_refresh: str = ""
    status_message: str = ""
    recent_requests: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "email": self.email,
            "status": self.status,
            "success": self.success,
            "failed": self.failed,
            "unavailable": self.unavailable,
            "disabled": self.disabled,
            "last_refresh": self.last_refresh,
            "status_message": self.status_message,
            "recent_requests": self.recent_requests,
            "raw": self.raw,
        }


class AuthSiteAdapter(ABC):
    """Adapter for a remote credential store / relay management API."""

    adapter_type: str = "base"
    display_name: str = "Base"
    description: str = ""

    def __init__(self, site: dict[str, Any]):
        self.site = site
        self.site_id = int(site.get("id") or 0)
        self.name = str(site.get("name") or "")
        self.config = site.get("config") if isinstance(site.get("config"), dict) else {}
        if isinstance(site.get("config"), str):
            import json

            try:
                self.config = json.loads(site["config"] or "{}")
            except Exception:
                self.config = {}

    @classmethod
    def config_schema(cls) -> list[dict[str, Any]]:
        """UI field descriptors for site config."""
        return []

    @abstractmethod
    def test_connection(self) -> dict[str, Any]:
        ...

    @abstractmethod
    def list_credentials(self) -> list[CredentialInfo]:
        ...

    @abstractmethod
    def download(self, name: str) -> dict[str, Any]:
        ...

    @abstractmethod
    def upload(self, name: str, payload: dict[str, Any] | bytes | str) -> None:
        ...

    @abstractmethod
    def delete(self, name: str) -> None:
        ...

    def capabilities(self) -> dict[str, bool]:
        return {
            "list": True,
            "download": True,
            "upload": True,
            "delete": True,
            "usage_stats": False,
            "multi_write": True,
        }
