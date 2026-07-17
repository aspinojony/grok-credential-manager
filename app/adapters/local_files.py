"""Local directory adapter — no remote relay."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .base import AdapterError, AuthSiteAdapter, CredentialInfo


class LocalFilesAdapter(AuthSiteAdapter):
    adapter_type = "local_files"
    display_name = "Local Files"
    description = "仅写入本地目录（无中转）。适合自建网关直接读文件，或作为备份目标。"

    def __init__(self, site: dict[str, Any]):
        super().__init__(site)
        path = self.config.get("path") or site.get("base_url") or "./data/export"
        self.root = Path(str(path)).expanduser()
        if not self.root.is_absolute():
            from ..config import get_settings

            self.root = (get_settings().data_dir.parent / self.root).resolve()
        else:
            self.root = self.root.resolve()

    @classmethod
    def config_schema(cls) -> list[dict[str, Any]]:
        return [
            {
                "key": "path",
                "label": "Directory path",
                "type": "text",
                "required": True,
                "placeholder": "./data/export",
            }
        ]

    def capabilities(self) -> dict[str, bool]:
        caps = super().capabilities()
        caps["usage_stats"] = False
        return caps

    def _ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    def test_connection(self) -> dict[str, Any]:
        try:
            self._ensure()
            n = len(list(self.root.glob("*.json")))
            return {
                "ok": True,
                "adapter": self.adapter_type,
                "path": str(self.root),
                "credential_count": n,
                "message": f"本地目录可写，现有 {n} 个 JSON",
            }
        except Exception as exc:
            return {"ok": False, "adapter": self.adapter_type, "message": str(exc)}

    def list_credentials(self) -> list[CredentialInfo]:
        self._ensure()
        out: list[CredentialInfo] = []
        for p in sorted(self.root.glob("*.json")):
            email = ""
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                email = str(data.get("email") or "").lower()
            except Exception:
                data = {}
            if not email and p.name.startswith("xai-") and p.name.endswith(".json"):
                email = p.name[4:-5]
            out.append(
                CredentialInfo(
                    name=p.name,
                    email=email,
                    status="local",
                    raw={"path": str(p)},
                )
            )
        return out

    def download(self, name: str) -> dict[str, Any]:
        path = self.root / Path(name).name
        if not path.is_file():
            raise AdapterError(f"file not found: {name}", status_code=404)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise AdapterError("invalid local auth json")
        return data

    def upload(self, name: str, payload: dict[str, Any] | bytes | str) -> None:
        self._ensure()
        path = self.root / Path(name).name
        if isinstance(payload, dict):
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        elif isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_bytes(payload)

    def delete(self, name: str) -> None:
        path = self.root / Path(name).name
        if path.is_file():
            path.unlink()
