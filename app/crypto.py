"""Secret encryption helpers (Fernet when cryptography is available)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from typing import Optional

from .config import get_settings

_PREFIX = "enc:v1:"


def _fernet():
    try:
        from cryptography.fernet import Fernet  # type: ignore
    except ImportError:
        return None
    settings = get_settings()
    raw = (settings.master_key or settings.panel_token or "gcm-dev-insecure-key").encode("utf-8")
    digest = hashlib.sha256(raw).digest()
    key = base64.urlsafe_b64encode(digest)
    return Fernet(key)


def encrypt_secret(plain: str) -> str:
    """Encrypt a secret for DB storage. Empty string stays empty."""
    text = plain or ""
    if not text:
        return ""
    if text.startswith(_PREFIX):
        return text
    f = _fernet()
    if f is None:
        # fallback: reversible obfuscation (not strong; install cryptography)
        blob = base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")
        return _PREFIX + "b64:" + blob
    token = f.encrypt(text.encode("utf-8")).decode("ascii")
    return _PREFIX + token


def decrypt_secret(stored: str) -> str:
    text = stored or ""
    if not text:
        return ""
    if not text.startswith(_PREFIX):
        return text  # legacy plaintext
    body = text[len(_PREFIX) :]
    if body.startswith("b64:"):
        try:
            return base64.urlsafe_b64decode(body[4:].encode("ascii")).decode("utf-8")
        except Exception:
            return ""
    f = _fernet()
    if f is None:
        return ""
    try:
        return f.decrypt(body.encode("ascii")).decode("utf-8")
    except Exception:
        return ""


def mask_secret(value: str, keep: int = 4) -> str:
    if not value:
        return ""
    if len(value) <= keep:
        return "*" * len(value)
    return "*" * (len(value) - keep) + value[-keep:]


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest((a or "").encode("utf-8"), (b or "").encode("utf-8"))


def generate_token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)
