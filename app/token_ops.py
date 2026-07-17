"""JWT helpers and xAI OAuth refresh."""

from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

import httpx

DEFAULT_TOKEN_ENDPOINT = "https://auth.x.ai/oauth2/token"
DEFAULT_CLIENT_ID = "b1a00492-073a-47ea-816f-4c329264a828"


def b64url_json(segment: str) -> dict[str, Any]:
    pad = "=" * (-len(segment) % 4)
    return json.loads(base64.urlsafe_b64decode(segment + pad).decode("utf-8"))


def jwt_payload(token: str) -> dict[str, Any]:
    parts = str(token or "").split(".")
    if len(parts) < 2:
        raise ValueError("not a JWT")
    return b64url_json(parts[1])


def access_meta(access_token: str) -> dict[str, Any]:
    payload = jwt_payload(access_token)
    now = int(time.time())
    exp = int(payload.get("exp") or 0)
    iat = int(payload.get("iat") or 0)
    aud = payload.get("aud")
    if isinstance(aud, list):
        aud = aud[0] if aud else ""
    return {
        "exp": exp,
        "iat": iat,
        "ttl": (exp - iat) if exp and iat else 0,
        "remain": (exp - now) if exp else 0,
        "expired": bool(exp and exp <= now),
        "sub": str(payload.get("sub") or ""),
        "scope": payload.get("scope"),
        "client_id": str(aud or DEFAULT_CLIENT_ID),
        "email_claim": str(payload.get("email") or payload.get("preferred_username") or ""),
    }


def iso_utc(ts=None) -> str:
    if ts is None:
        ts = time.time()
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def refresh_xai_tokens(auth: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    """Use refresh_token against xAI token endpoint. Returns updated auth dict."""
    refresh = str(auth.get("refresh_token") or "").strip()
    if not refresh:
        raise ValueError("refresh_token missing")

    access = str(auth.get("access_token") or "")
    client_id = DEFAULT_CLIENT_ID
    if access.count(".") >= 2:
        try:
            meta = access_meta(access)
            if meta.get("client_id"):
                client_id = meta["client_id"]
        except Exception:
            pass

    endpoint = str(auth.get("token_endpoint") or DEFAULT_TOKEN_ENDPOINT).strip()
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": client_id,
    }
    with httpx.Client(timeout=timeout, verify=True) as client:
        resp = client.post(
            endpoint,
            data=form,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"refresh failed HTTP {resp.status_code}: {resp.text[:300]}")

    data = resp.json()
    new_access = str(data.get("access_token") or "").strip()
    if not new_access:
        raise RuntimeError("refresh response missing access_token")

    out = dict(auth)
    out["access_token"] = new_access
    if data.get("id_token"):
        out["id_token"] = data["id_token"]
    if data.get("refresh_token"):
        out["refresh_token"] = data["refresh_token"]
    if data.get("expires_in") is not None:
        out["expires_in"] = int(data["expires_in"])
    if data.get("token_type"):
        out["token_type"] = data["token_type"]

    meta = access_meta(new_access)
    out["last_refresh"] = iso_utc()
    if meta["exp"]:
        out["expired"] = iso_utc(meta["exp"])
    out.setdefault("type", "xai")
    out.setdefault("auth_kind", "oauth")
    out.setdefault("token_endpoint", endpoint)
    return out


def credential_name(email: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "@._-" else "-" for ch in (email or "").strip())
    return f"xai-{safe}.json" if safe else f"xai-{int(time.time())}.json"
