"""Classify relay / xAI error payloads (quota vs auth vs other).

Free-tier model limits (e.g. grok-4.5-build-free) are NOT fixed by remint/login.
Re-minting only wastes browser time and can loop: exhausted → remint → active → call → exhausted.
"""

from __future__ import annotations

import json
import re
from typing import Any


# Soft hold after free quota exhaust so auto-remint does not thrash.
FREE_QUOTA_HOLD_SEC = 24 * 3600


def _as_text(msg: Any) -> str:
    if msg is None:
        return ""
    if isinstance(msg, dict):
        try:
            return json.dumps(msg, ensure_ascii=False)
        except Exception:
            return str(msg)
    return str(msg)


def parse_status_message(msg: Any) -> dict[str, Any]:
    """Best-effort parse of CPA status_message (often JSON string)."""
    text = _as_text(msg).strip()
    out: dict[str, Any] = {"raw": text, "code": "", "error": text}
    if not text:
        return out
    if text.startswith("{") and text.endswith("}"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                out["code"] = str(obj.get("code") or "")
                out["error"] = str(obj.get("error") or obj.get("message") or text)
                out["obj"] = obj
        except Exception:
            pass
    return out


def is_free_usage_exhausted(msg: Any) -> bool:
    """True when the account hit free-tier rolling usage, not an auth failure."""
    parsed = parse_status_message(msg)
    code = (parsed.get("code") or "").lower()
    err = (parsed.get("error") or parsed.get("raw") or "").lower()
    blob = f"{code}\n{err}"
    needles = (
        "free-usage-exhausted",
        "subscription:free-usage-exhausted",
        "used all the included free usage",
        "usage resets over a rolling",
        "free usage for model",
        "build-free",
        "upgrade to a grok subscription",
    )
    if any(n in blob for n in needles):
        return True
    if "tokens (actual/limit)" in blob and "free" in blob:
        return True
    return False


def is_auth_failure_message(msg: Any) -> bool:
    """Likely real credential/auth problems (remint may help)."""
    if is_free_usage_exhausted(msg):
        return False
    parsed = parse_status_message(msg)
    blob = f"{parsed.get('code') or ''}\n{parsed.get('error') or parsed.get('raw') or ''}".lower()
    needles = (
        "unauthorized",
        "invalid_grant",
        "invalid token",
        "token expired",
        "refresh_token",
        "login failed",
        "authentication",
        "401",
        "forbidden",
        "not authenticated",
    )
    return any(n in blob for n in needles)


def exhausted_summary(msg: Any) -> str:
    """Short human summary for UI / last_error."""
    parsed = parse_status_message(msg)
    err = parsed.get("error") or parsed.get("raw") or "free usage exhausted"
    err = re.sub(r"\s+", " ", str(err)).strip()
    if len(err) > 220:
        err = err[:217] + "..."
    code = parsed.get("code") or "subscription:free-usage-exhausted"
    return f"{code}: {err}"
