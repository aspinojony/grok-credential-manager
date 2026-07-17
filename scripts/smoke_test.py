#!/usr/bin/env python3
"""Quick smoke test against local modules (no server required for import)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import get_settings
from app.db import init_db
from app.token_ops import credential_name, jwt_payload
from app.cpa_client import CpaClient


def main() -> int:
    s = get_settings()
    print("base", s.cpa_base)
    print("key set", bool(s.cpa_management_key))
    init_db()
    print("db ok", s.data_dir)
    print("name", credential_name("a@b.com"))
    client = CpaClient()
    files = client.list_auth_files()
    print("remote files", len(files))
    for f in files[:5]:
        print(" -", f.get("email"), f.get("status"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
