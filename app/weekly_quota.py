"""Fetch SuperGrok weekly credits via GetGrokCreditsConfig (gRPC-Web).

This is the same pool shown on https://grok.com/?_s=usage for paid SuperGrok.
Uses the OAuth access_token from local auth_cache (no browser SSO cookie required).
"""

from __future__ import annotations

import math
import struct
from datetime import datetime, timezone
from typing import Any

import httpx

GROK_BASE = "https://grok.com"
WEEKLY_ENDPOINT = f"{GROK_BASE}/grok_api_v2.GrokBuildBilling/GetGrokCreditsConfig"

# Product enum from grok2api (best-effort labels; unknown codes stay numeric)
PRODUCT_NAMES = {
    0: "third_party",
    1: "api",
    2: "build",
    3: "plugins",
    4: "chat",
    5: "imagine",
    6: "voice",
}


def _consume_varint(buf: bytes, i: int = 0) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if i >= len(buf):
            raise ValueError("unexpected end of protobuf (varint)")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, i
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def _skip_field(buf: bytes, i: int, wire: int) -> int:
    if wire == 0:
        _, i = _consume_varint(buf, i)
        return i
    if wire == 1:
        return i + 8
    if wire == 2:
        length, i = _consume_varint(buf, i)
        return i + length
    if wire == 5:
        return i + 4
    raise ValueError(f"unsupported wire type {wire}")


def _first_grpc_web_message(body: bytes) -> bytes:
    i = 0
    message: bytes | None = None
    grpc_status = ""
    while i + 5 <= len(body):
        flag = body[i]
        length = int.from_bytes(body[i + 1 : i + 5], "big")
        i += 5
        if length < 0 or i + length > len(body):
            raise ValueError("invalid gRPC-Web frame length")
        payload = body[i : i + length]
        i += length
        if flag & 0x80:
            for line in payload.split(b"\n"):
                line = line.strip()
                if b":" not in line:
                    continue
                name, value = line.split(b":", 1)
                if name.strip().lower() == b"grpc-status":
                    grpc_status = value.strip().decode("utf-8", errors="replace")
            continue
        if flag != 0:
            raise ValueError("compressed gRPC-Web frames are not supported")
        if message is None:
            message = payload
    if grpc_status and grpc_status != "0":
        raise ValueError(f"gRPC status {grpc_status}")
    if message is None:
        raise ValueError("gRPC-Web response missing data frame")
    return message


def _message_field(message: bytes, target: int) -> bytes:
    i = 0
    while i < len(message):
        tag, i = _consume_varint(message, i)
        number = tag >> 3
        wire = tag & 7
        if number == target and wire == 2:
            length, i = _consume_varint(message, i)
            return message[i : i + length]
        i = _skip_field(message, i, wire)
    raise ValueError(f"protobuf missing field {target}")


def _parse_timestamp(message: bytes) -> datetime:
    i = 0
    seconds = 0
    nanos = 0
    while i < len(message):
        tag, i = _consume_varint(message, i)
        number = tag >> 3
        wire = tag & 7
        if wire == 0 and number in (1, 2):
            value, i = _consume_varint(message, i)
            if number == 1:
                seconds = int(value)
            else:
                nanos = int(value)
        else:
            i = _skip_field(message, i, wire)
    if seconds <= 0 or nanos < 0 or nanos >= 1_000_000_000:
        raise ValueError("invalid protobuf timestamp")
    return datetime.fromtimestamp(seconds + nanos / 1e9, tz=timezone.utc)


def _parse_breakdown(message: bytes) -> dict[str, Any] | None:
    i = 0
    code: int | None = None
    usage: float | None = None
    while i < len(message):
        tag, i = _consume_varint(message, i)
        number = tag >> 3
        wire = tag & 7
        if number == 1 and wire == 0:
            code, i = _consume_varint(message, i)
            code = int(code)
        elif number == 2 and wire == 5:
            bits = int.from_bytes(message[i : i + 4], "little")
            i += 4
            usage = struct.unpack("<f", struct.pack("<I", bits))[0]
        else:
            i = _skip_field(message, i, wire)
    if code is None or usage is None:
        return None
    if not math.isfinite(usage) or usage < 0 or usage > 100:
        return None
    return {
        "product_code": code,
        "product": PRODUCT_NAMES.get(code, f"product_{code}"),
        "usage_percent": round(float(usage), 4),
    }


def parse_weekly_credits_response(body: bytes) -> dict[str, Any]:
    """Parse GetGrokCreditsConfig gRPC-Web body into a weekly quota snapshot."""
    payload = _first_grpc_web_message(body)
    config = _message_field(payload, 1)

    usage_percent: float | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None
    breakdown: list[dict[str, Any]] = []

    i = 0
    while i < len(config):
        tag, i = _consume_varint(config, i)
        number = tag >> 3
        wire = tag & 7
        if number == 1 and wire == 5:
            bits = int.from_bytes(config[i : i + 4], "little")
            i += 4
            usage_percent = struct.unpack("<f", struct.pack("<I", bits))[0]
        elif number in (4, 5) and wire == 2:
            length, i = _consume_varint(config, i)
            raw = config[i : i + length]
            i += length
            ts = _parse_timestamp(raw)
            if number == 4:
                period_start = ts
            else:
                period_end = ts
        elif number == 7 and wire == 2:
            length, i = _consume_varint(config, i)
            raw = config[i : i + length]
            i += length
            item = _parse_breakdown(raw)
            if item:
                breakdown.append(item)
        else:
            i = _skip_field(config, i, wire)

    if period_start is None or period_end is None or period_end <= period_start:
        raise ValueError("weekly credits response missing valid period")

    # Proto3 omits default floats: unused SuperGrok accounts often have no field 1.
    # When the weekly period is present, treat a missing usage field as 0%.
    if usage_percent is None:
        usage_percent = 0.0
    if not math.isfinite(usage_percent) or usage_percent < 0 or usage_percent > 100:
        raise ValueError("weekly credits response missing valid usage percent")

    window_seconds = int((period_end - period_start).total_seconds())
    if window_seconds < 24 * 3600 or window_seconds > 31 * 24 * 3600:
        raise ValueError(f"weekly period length abnormal: {window_seconds}s")

    used = float(usage_percent)
    remaining = max(0.0, 100.0 - used)
    return {
        "mode": "weekly",
        "usage_percent": round(used, 4),
        "remaining_percent": round(remaining, 4),
        "period_start": period_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "period_end": period_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_seconds": window_seconds,
        "breakdown": breakdown,
        "source": "GetGrokCreditsConfig",
    }


def _quota_headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/grpc-web+proto",
        "Accept": "*/*",
        "Origin": GROK_BASE,
        "Referer": f"{GROK_BASE}/",
        "x-grpc-web": "1",
        "x-user-agent": "connect-es/2.1.1",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    }


# empty protobuf message framed as gRPC-Web data frame
_EMPTY_GRPC_WEB_BODY = bytes([0, 0, 0, 0, 0])


def fetch_weekly_credits_with_client(
    client: httpx.Client,
    access_token: str,
) -> dict[str, Any]:
    """Call weekly credits endpoint using a shared httpx client (thread-safe)."""
    token = (access_token or "").strip()
    if not token:
        raise ValueError("access_token required")
    response = client.post(
        WEEKLY_ENDPOINT,
        content=_EMPTY_GRPC_WEB_BODY,
        headers=_quota_headers(token),
    )
    if response.status_code == 401:
        raise ValueError("unauthorized (access token expired or invalid)")
    if response.status_code < 200 or response.status_code >= 300:
        snippet = (response.text or "")[:200]
        raise ValueError(f"weekly credits HTTP {response.status_code}: {snippet}")
    return parse_weekly_credits_response(response.content)


def fetch_weekly_credits(access_token: str, *, timeout: float = 20.0) -> dict[str, Any]:
    """Call official weekly credits endpoint with Bearer OAuth token."""
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        return fetch_weekly_credits_with_client(client, access_token)


def make_quota_http_client(*, timeout: float = 20.0) -> httpx.Client:
    """Shared client for parallel weekly-quota pulls."""
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
    )
