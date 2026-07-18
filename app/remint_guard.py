"""Auto-remint cooldown and circuit breaker.

State is stored in settings_kv so it survives restarts:
  remint:last_ok:{email}       unix ts of last successful auto remint
  remint:last_try:{email}      unix ts of last attempt
  remint:fail_count:{email}    consecutive failures
  remint:open_until:{email}    circuit open until this unix ts
"""

from __future__ import annotations

import time
from typing import Any

from .config import get_settings
from .db import get_kv, log_event, set_kv


def _now() -> int:
    return int(time.time())


def _key(kind: str, email: str) -> str:
    return f"remint:{kind}:{email.strip().lower()}"


def get_remint_state(email: str) -> dict[str, Any]:
    email = email.strip().lower()
    fail = int(get_kv(_key("fail_count", email), "0") or "0")
    last_ok = int(get_kv(_key("last_ok", email), "0") or "0")
    last_try = int(get_kv(_key("last_try", email), "0") or "0")
    open_until = int(get_kv(_key("open_until", email), "0") or "0")
    now = _now()
    circuit_open = open_until > now
    return {
        "email": email,
        "fail_count": fail,
        "last_ok_at": last_ok,
        "last_try_at": last_try,
        "open_until": open_until,
        "circuit_open": circuit_open,
        "seconds_to_retry": max(0, open_until - now) if circuit_open else 0,
    }


def can_auto_remint(email: str) -> tuple[bool, str]:
    """Return (allowed, reason). Manual mint should bypass this."""
    settings = get_settings()
    if not settings.auto_remint:
        return False, "auto_remint disabled"

    email = email.strip().lower()
    now = _now()
    state = get_remint_state(email)

    # Circuit first — operators need to see open fuses even during quiet hours.
    if state["circuit_open"]:
        mins = max(1, int(state["seconds_to_retry"] / 60))
        return False, f"circuit open (~{mins}m left, fails={state['fail_count']})"

    # Quiet hours: local wall clock (machine TZ)
    if settings.remint_quiet_hours_enabled:
        start = int(settings.remint_quiet_start_hour) % 24
        end = int(settings.remint_quiet_end_hour) % 24
        hour = time.localtime(now).tm_hour
        in_quiet = (
            start <= hour < end
            if start < end
            else hour >= start or hour < end  # wraps midnight e.g. 23→8
        )
        if in_quiet:
            return False, f"quiet hours {start:02d}:00–{end:02d}:00"

    cooldown = max(0, int(settings.remint_cooldown_sec or 0))
    # Cooldown from last attempt (success or fail that didn't open circuit)
    last_ref = max(state["last_ok_at"], state["last_try_at"])
    if cooldown and last_ref and (now - last_ref) < cooldown:
        left = cooldown - (now - last_ref)
        return False, f"cooldown {left}s remaining"

    return True, "ok"


def record_remint_attempt(email: str) -> None:
    set_kv(_key("last_try", email), str(_now()))


def record_remint_success(email: str) -> None:
    email = email.strip().lower()
    set_kv(_key("last_ok", email), str(_now()))
    set_kv(_key("last_try", email), str(_now()))
    set_kv(_key("fail_count", email), "0")
    set_kv(_key("open_until", email), "0")
    log_event("auto remint success; circuit reset", source="remint-guard", email=email)


def record_remint_failure(email: str, error: str = "") -> dict[str, Any]:
    """Increment fail count; open circuit after max_failures."""
    settings = get_settings()
    email = email.strip().lower()
    now = _now()
    set_kv(_key("last_try", email), str(now))
    fail = int(get_kv(_key("fail_count", email), "0") or "0") + 1
    set_kv(_key("fail_count", email), str(fail))
    max_f = max(1, int(settings.remint_max_failures or 3))
    opened = False
    open_until = 0
    if fail >= max_f:
        open_for = max(300, int(settings.remint_circuit_open_sec or 21600))
        open_until = now + open_for
        set_kv(_key("open_until", email), str(open_until))
        opened = True
        log_event(
            f"remint circuit OPEN fails={fail} until={open_until} err={error[:200]}",
            level="error",
            source="remint-guard",
            email=email,
        )
    else:
        log_event(
            f"remint fail {fail}/{max_f}: {error[:200]}",
            level="warn",
            source="remint-guard",
            email=email,
        )
    return {
        "email": email,
        "fail_count": fail,
        "max_failures": max_f,
        "circuit_opened": opened,
        "open_until": open_until,
    }


def reset_remint_guard(email: str | None = None) -> int:
    """Clear guard state for one email or all remint:* keys."""
    from .db import connect

    cleared = 0
    with connect() as conn:
        if email:
            prefix = f"remint:%:{email.strip().lower()}"
            # exact keys we know
            for kind in ("fail_count", "last_ok", "last_try", "open_until"):
                k = _key(kind, email)
                cur = conn.execute("DELETE FROM settings_kv WHERE key=?", (k,))
                cleared += cur.rowcount
        else:
            cur = conn.execute("DELETE FROM settings_kv WHERE key LIKE 'remint:%'")
            cleared = cur.rowcount
    log_event(f"remint guard reset cleared={cleared}", source="remint-guard", email=email or "")
    return cleared


def list_open_circuits() -> list[dict[str, Any]]:
    from .db import connect

    now = _now()
    out = []
    with connect() as conn:
        rows = conn.execute(
            "SELECT key, value FROM settings_kv WHERE key LIKE 'remint:open_until:%'"
        ).fetchall()
    for r in rows:
        key = r["key"] if hasattr(r, "keys") else r[0]
        val = int((r["value"] if hasattr(r, "keys") else r[1]) or 0)
        if val <= now:
            continue
        email = str(key).split("remint:open_until:", 1)[-1]
        out.append(get_remint_state(email))
    return out
