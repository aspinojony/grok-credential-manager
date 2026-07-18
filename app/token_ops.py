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


def classify_account_type(auth_payload: dict[str, Any] | None) -> dict[str, Any]:
    """Infer account plan type from xAI OAuth tokens + auth JSON.

    Observed signals (best-effort, xAI may change claims):
    - JWT ``tier`` present (≥1) → SuperGrok / paid pool
    - JWT ``principal_type`` Team → team account
    - No ``tier`` claim on access token → typically free / unsubscribed
    - Scopes often include ``grok-cli:access`` and ``api:access``
    """
    payload = auth_payload if isinstance(auth_payload, dict) else {}
    access = str(payload.get("access_token") or "").strip()
    id_tok = str(payload.get("id_token") or "").strip()
    claims: dict[str, Any] = {}
    for tok in (access, id_tok):
        if not tok:
            continue
        try:
            claims.update(jwt_payload(tok))
        except Exception:
            continue

    if not access and not claims:
        return {
            "account_type": "unknown",
            "account_tier": "",
            "account_scopes": "",
            "account_type_detail": "无 access_token",
            "label": "未知",
        }

    scope_raw = str(claims.get("scope") or claims.get("scp") or "").strip()
    if isinstance(claims.get("scope"), list):
        scope_raw = " ".join(str(x) for x in claims.get("scope") or [])
    scopes = [s for s in scope_raw.replace(",", " ").split() if s]
    principal = str(claims.get("principal_type") or "").strip()
    tier_raw = claims.get("tier")
    if tier_raw is None:
        tier_raw = claims.get("subscription_tier") or claims.get("plan_tier")
    tier_s = "" if tier_raw is None else str(tier_raw).strip()
    try:
        tier_n = int(float(tier_s)) if tier_s != "" else None
    except (TypeError, ValueError):
        tier_n = None

    has_cli = any("grok-cli" in s or s.endswith(":cli") for s in scopes)
    has_api = any(s == "api:access" or s.endswith("api:access") or s == "api" for s in scopes)

    # Classification
    account_type = "free"
    label = "Free"
    detail_parts: list[str] = []

    if principal and principal.lower() in ("team", "organization", "org"):
        account_type = "team"
        label = "Team"
        detail_parts.append(f"principal={principal}")
    elif tier_n is not None and tier_n >= 1:
        account_type = "supergrok"
        label = "SuperGrok"
        detail_parts.append(f"tier={tier_n}")
    elif tier_s and tier_s.lower() not in ("0", "free", "none", "null"):
        # non-numeric tier string
        account_type = "supergrok"
        label = "SuperGrok"
        detail_parts.append(f"tier={tier_s}")
    else:
        account_type = "free"
        label = "Free"
        if tier_n == 0:
            detail_parts.append("tier=0")
        else:
            detail_parts.append("JWT 无 tier")

    caps: list[str] = []
    if has_cli:
        caps.append("CLI")
    if has_api:
        caps.append("API")
    if caps:
        detail_parts.append("+".join(caps))
    if principal and account_type != "team":
        detail_parts.append(principal)

    return {
        "account_type": account_type,
        "account_tier": tier_s if tier_s != "" else (str(tier_n) if tier_n is not None else ""),
        "account_scopes": " ".join(scopes),
        "account_type_detail": " · ".join(detail_parts),
        "label": label,
        "principal_type": principal,
        "has_cli": has_cli,
        "has_api": has_api,
    }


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
