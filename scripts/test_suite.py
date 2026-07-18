#!/usr/bin/env python3
"""GCM regression / QA suite (unit + optional live API).

Usage:
  python scripts/test_suite.py              # unit only
  python scripts/test_suite.py --live       # unit + http://127.0.0.1:8787
"""

from __future__ import annotations

import argparse
import base64
import json
import struct
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0
RESULTS: list[tuple[str, str, str]] = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    global PASS, FAIL
    status = "PASS" if cond else "FAIL"
    if cond:
        PASS += 1
    else:
        FAIL += 1
    RESULTS.append((status, name, detail))
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))
    return cond


def section(title: str) -> None:
    print(f"\n=== {title} ===")


# ── protobuf helpers for weekly parser ──────────────────────────────


def _encode_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            break
    return bytes(out)


def _field_bytes(num: int, data: bytes) -> bytes:
    return _encode_varint((num << 3) | 2) + _encode_varint(len(data)) + data


def _field_float(num: int, f: float) -> bytes:
    bits = struct.unpack("<I", struct.pack("<f", f))[0]
    return _encode_varint((num << 3) | 5) + bits.to_bytes(4, "little")


def _field_varint(num: int, v: int) -> bytes:
    return _encode_varint((num << 3) | 0) + _encode_varint(v)


def _ts_msg(dt: datetime) -> bytes:
    return _field_varint(1, int(dt.timestamp()))


def _grpc_frame(msg: bytes) -> bytes:
    trailer = b"grpc-status:0\r\n"
    return (
        bytes([0])
        + len(msg).to_bytes(4, "big")
        + msg
        + bytes([0x80])
        + len(trailer).to_bytes(4, "big")
        + trailer
    )


def test_weekly_parser() -> None:
    section("weekly_quota parser")
    from app.weekly_quota import parse_weekly_credits_response

    start = datetime(2026, 7, 14, 1, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(days=7)

    config = (
        _field_float(1, 42.5)
        + _field_bytes(4, _ts_msg(start))
        + _field_bytes(5, _ts_msg(end))
    )
    snap = parse_weekly_credits_response(_grpc_frame(_field_bytes(1, config)))
    check("normal usage", abs(snap["usage_percent"] - 42.5) < 0.01, str(snap["usage_percent"]))

    # proto3 omits default float when unused
    config0 = _field_bytes(4, _ts_msg(start)) + _field_bytes(5, _ts_msg(end))
    snap0 = parse_weekly_credits_response(_grpc_frame(_field_bytes(1, config0)))
    check("missing usage → 0%", snap0["usage_percent"] == 0.0, str(snap0))

    config_z = (
        _field_float(1, 0.0)
        + _field_bytes(4, _ts_msg(start))
        + _field_bytes(5, _ts_msg(end))
    )
    snapz = parse_weekly_credits_response(_grpc_frame(_field_bytes(1, config_z)))
    check("explicit 0%", snapz["usage_percent"] == 0.0)

    try:
        bad = (
            _field_float(1, 10.0)
            + _field_bytes(4, _ts_msg(end))
            + _field_bytes(5, _ts_msg(start))
        )
        parse_weekly_credits_response(_grpc_frame(_field_bytes(1, bad)))
        check("bad period raises", False)
    except Exception as exc:
        check("bad period raises", "period" in str(exc).lower(), str(exc)[:60])

    try:
        parse_weekly_credits_response(b"")
        check("empty body raises", False)
    except Exception:
        check("empty body raises", True)


def test_crypto() -> None:
    section("crypto")
    from app.crypto import (
        constant_time_equals,
        decrypt_secret,
        encrypt_secret,
        generate_token,
        mask_secret,
    )

    plain = "super-secret-key-123"
    enc = encrypt_secret(plain)
    check("encrypt prefix", enc.startswith("enc:v1:"))
    check("decrypt roundtrip", decrypt_secret(enc) == plain)
    check("empty encrypt", encrypt_secret("") == "")
    check("legacy plaintext", decrypt_secret("legacy") == "legacy")
    check("idempotent re-encrypt", encrypt_secret(enc) == enc)
    check("mask", mask_secret("abcdef").endswith("cdef"))
    check("const eq", constant_time_equals("a", "a") and not constant_time_equals("a", "b"))
    check("token", len(generate_token()) > 10)


def test_remint_guard() -> None:
    section("remint_guard")
    from app.config import get_settings
    from app.remint_guard import (
        can_auto_remint,
        get_remint_state,
        record_remint_failure,
        record_remint_success,
        reset_remint_guard,
    )

    email = "__qa_remint@example.com"
    reset_remint_guard(email)
    record_remint_success(email)
    st = get_remint_state(email)
    check("success resets fails", st["fail_count"] == 0 and not st["circuit_open"])

    reset_remint_guard(email)
    s = get_settings()
    max_f = max(1, int(s.remint_max_failures or 3))
    opened = None
    for i in range(max_f):
        opened = record_remint_failure(email, f"err{i}")
    check("circuit opens", bool(opened and opened.get("circuit_opened")))
    ok, reason = can_auto_remint(email)
    check("circuit reason preferred", (not ok) and reason.startswith("circuit open"), reason)
    n = reset_remint_guard(email)
    check("reset clears", n >= 1)
    st = get_remint_state(email)
    check("after reset closed", not st["circuit_open"] and st["fail_count"] == 0)


def test_settings_validation() -> None:
    section("settings validation")
    from app.db import get_kv, set_kv
    from app.services import _alert_thresholds, update_panel_settings

    # restore baseline first
    set_kv("alert_warn_pct", "80")
    set_kv("alert_critical_pct", "95")
    set_kv("write_sites_mode", "default")

    try:
        update_panel_settings({"alert_warn_pct": 120})
        check("reject warn>100", False)
    except ValueError as exc:
        check("reject warn>100", "100" in str(exc) or "between" in str(exc), str(exc))

    try:
        update_panel_settings({"alert_warn_pct": 90, "alert_critical_pct": 80})
        check("reject warn>crit", False)
    except ValueError as exc:
        check("reject warn>crit", True, str(exc)[:80])

    try:
        update_panel_settings({"write_sites_mode": "explode"})
        check("reject bad write mode", False)
    except ValueError as exc:
        check("reject bad write mode", "write_sites_mode" in str(exc), str(exc)[:80])

    update_panel_settings(
        {"alert_warn_pct": 80, "alert_critical_pct": 95, "write_sites_mode": "default"}
    )
    check("accept valid settings", get_kv("alert_warn_pct") == "80.0" or get_kv("alert_warn_pct") == "80")

    # clamp path for corrupt kv
    set_kv("alert_warn_pct", "150")
    set_kv("alert_critical_pct", "200")
    w, c = _alert_thresholds()
    check("clamp corrupt thresholds", w <= 100 and c <= 100 and w <= c, f"{w}/{c}")
    set_kv("alert_warn_pct", "80")
    set_kv("alert_critical_pct", "95")


def test_notify_templates() -> None:
    section("notify templates")
    from app.notify import (
        _bar,
        _h,
        format_quota_alert,
        format_status_alert,
        format_status_recovered,
        format_test_notify,
    )

    q = format_quota_alert(
        email="a@b.com",
        level="critical",
        usage_percent=96.5,
        remaining_percent=3.5,
        period_end="2026-07-20T12:00:00Z",
    )
    check("quota html", "<b>" in q["telegram"] and "a@b.com" in q["telegram"])
    qx = format_quota_alert(
        email="<script>x</script>@x.com",
        level="warn",
        usage_percent=80,
        remaining_percent=20,
    )
    check("xss escaped", "<script>" not in qx["telegram"] and "&lt;script&gt;" in qx["telegram"])
    check("escape helper", _h("<x>") == "&lt;x&gt;")
    check("bar ends", _bar(0).count("░") == 10 and _bar(100).count("█") == 10)
    check("test template", "GCM" in format_test_notify()["title"])
    st = format_status_alert(
        kind="sync_error",
        summary="中转同步失败",
        detail="connection refused",
        level="critical",
    )
    check("status alert", "同步" in st["title"] and "connection refused" in st["telegram"])
    rec = format_status_recovered(kind="account_bad", summary="账号状态已恢复 active", email="a@b.com")
    check("status recover", "恢复" in rec["title"] and "a@b.com" in rec["telegram"])


def test_token_ops() -> None:
    section("token_ops")
    from app.token_ops import access_meta, credential_name

    check("cred name", credential_name("a@b.com").startswith("xai-"))
    check("sanitize space", " " not in credential_name("a b@x.com"))

    def mkjwt(payload: dict) -> str:
        h = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
        p = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        return f"{h}.{p}.sig"

    now = int(time.time())
    meta = access_meta(mkjwt({"exp": now + 3600, "iat": now, "sub": "u"}))
    check("jwt remain", meta["remain"] > 0 and not meta["expired"])
    meta2 = access_meta(mkjwt({"exp": now - 10, "iat": now - 100}))
    check("jwt expired", meta2["expired"] is True)


def test_accounts_import() -> None:
    section("accounts import")
    from app import accounts as acct
    from app.services import import_accounts_text

    email = "__qa_import@example.com"
    acct.delete_account(email)
    r = import_accounts_text(f"{email}----QaPass123!\nnot-email\n")
    check("import counts", r.get("imported", 0) >= 1 and r.get("errors"), str(r))
    check("delete", acct.delete_account(email))


def test_backup() -> None:
    section("backup")
    from app.backup import create_backup, list_backups

    b = create_backup(label="qa")
    check("create backup", bool(b.get("ok") and b.get("name")), str(b)[:100])
    lst = list_backups()
    check("list backups", isinstance(lst, list) and len(lst) >= 1)


def test_live_api(base: str) -> None:
    section(f"live API {base}")
    try:
        import httpx
    except ImportError:
        check("httpx available", False)
        return

    try:
        c = httpx.Client(base_url=base, timeout=60.0)
        r = c.get("/api/health")
        check("health", r.status_code == 200 and r.json().get("status") == "ok", r.text[:80])
    except Exception as exc:
        check("health reachable", False, str(exc))
        return

    for path in (
        "/api/overview",
        "/api/accounts",
        "/api/usage",
        "/api/recommend",
        "/api/settings",
        "/api/sites",
        "/api/adapters",
        "/api/events",
        "/api/backups",
        "/api/remint/circuits",
    ):
        r = c.get(path)
        check(f"GET {path}", r.status_code == 200, f"status={r.status_code}")

    r = c.post("/api/usage/weekly")
    check("POST weekly", r.status_code == 200)
    if r.status_code == 200:
        body = r.json()
        sync = body.get("sync") or {}
        check("weekly fail=0", sync.get("fail", 1) == 0, str(sync)[:120])

    # validation via API
    r = c.put("/api/settings", json={"alert_warn_pct": 150})
    check("API reject bad threshold", r.status_code == 400, f"{r.status_code} {r.text[:80]}")
    r = c.put("/api/settings", json={"write_sites_mode": "nope"})
    check("API reject bad mode", r.status_code == 400, f"{r.status_code} {r.text[:80]}")
    r = c.put(
        "/api/settings",
        json={"alert_warn_pct": 80, "alert_critical_pct": 95, "write_sites_mode": "default"},
    )
    check("API accept valid settings", r.status_code == 200)

    acc = c.get("/api/accounts").json().get("items") or []
    check("passwords masked", all(a.get("password") in ("", "********") for a in acc))

    r = c.post("/api/accounts", json={"email": ""})
    check("empty email 400", r.status_code in (400, 422))

    c.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="GCM QA suite")
    parser.add_argument("--live", action="store_true", help="hit local server")
    parser.add_argument("--base", default="http://127.0.0.1:8787")
    args = parser.parse_args()

    test_weekly_parser()
    test_crypto()
    test_remint_guard()
    test_settings_validation()
    test_notify_templates()
    test_token_ops()
    test_accounts_import()
    test_backup()
    if args.live:
        test_live_api(args.base)

    print("\n" + "=" * 50)
    print(f"RESULTS: {PASS} PASS / {FAIL} FAIL / {PASS + FAIL} total")
    for status, name, detail in RESULTS:
        if status == "FAIL":
            print(f"  FAIL: {name} — {detail}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
