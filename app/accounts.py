"""Account repository operations."""

from __future__ import annotations

import time
from typing import Any

from .db import connect, row_to_dict
from .token_ops import credential_name


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def upsert_account(
    email: str,
    password: str = "",
    *,
    proxy: str = "",
    label: str = "",
    notes: str = "",
    enabled=None,
) -> dict[str, Any]:
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise ValueError("invalid email")
    now = _now()
    with connect() as conn:
        existing = conn.execute(
            "SELECT * FROM accounts WHERE email=?", (email,)
        ).fetchone()
        if existing:
            fields = {
                "updated_at": now,
            }
            if password:
                fields["password"] = password
            if proxy is not None and proxy != "":
                fields["proxy"] = proxy
            if label:
                fields["label"] = label
            if notes:
                fields["notes"] = notes
            if enabled is not None:
                fields["enabled"] = 1 if enabled else 0
            sets = ", ".join(f"{k}=?" for k in fields)
            conn.execute(
                f"UPDATE accounts SET {sets} WHERE email=?",
                (*fields.values(), email),
            )
        else:
            conn.execute(
                """
                INSERT INTO accounts(
                    email, password, proxy, label, enabled, status, cpa_name,
                    notes, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    email,
                    password or "",
                    proxy or "",
                    label or "",
                    1 if enabled is not False else 0,
                    "unknown",
                    credential_name(email),
                    notes or "",
                    now,
                    now,
                ),
            )
        row = conn.execute("SELECT * FROM accounts WHERE email=?", (email,)).fetchone()
    return row_to_dict(row)  # type: ignore[return-value]


def update_account_fields(email: str, **fields: Any) -> None:
    email = email.strip().lower()
    if not fields:
        return
    fields = {**fields, "updated_at": _now()}
    # normalize bools
    for k, v in list(fields.items()):
        if isinstance(v, bool):
            fields[k] = 1 if v else 0
    sets = ", ".join(f"{k}=?" for k in fields)
    with connect() as conn:
        conn.execute(
            f"UPDATE accounts SET {sets} WHERE email=?",
            (*fields.values(), email),
        )


def get_account(email: str):
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM accounts WHERE email=?",
            (email.strip().lower(),),
        ).fetchone()
    return row_to_dict(row)


def get_account_by_id(account_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM accounts WHERE id=?", (account_id,)
        ).fetchone()
    return row_to_dict(row)


def list_accounts(
    *,
    status=None,
    enabled=None,
    q=None,
):
    sql = "SELECT * FROM accounts WHERE 1=1"
    params: list[Any] = []
    if status:
        sql += " AND status=?"
        params.append(status)
    if enabled is not None:
        sql += " AND enabled=?"
        params.append(1 if enabled else 0)
    if q:
        sql += " AND (email LIKE ? OR label LIKE ? OR notes LIKE ?)"
        like = f"%{q}%"
        params.extend([like, like, like])
    sql += " ORDER BY updated_at DESC, id DESC"
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def delete_account(email: str) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM accounts WHERE email=?",
            (email.strip().lower(),),
        )
        return cur.rowcount > 0


def account_stats() -> dict[str, Any]:
    with connect() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM accounts").fetchone()["c"]
        enabled = conn.execute(
            "SELECT COUNT(*) AS c FROM accounts WHERE enabled=1"
        ).fetchone()["c"]
        by_status = conn.execute(
            "SELECT status, COUNT(*) AS c FROM accounts GROUP BY status"
        ).fetchall()
        alive = conn.execute(
            "SELECT COUNT(*) AS c FROM accounts WHERE status='active'"
        ).fetchone()["c"]
        dead = conn.execute(
            "SELECT COUNT(*) AS c FROM accounts WHERE status IN ('error','dead','unavailable')"
        ).fetchone()["c"]
        exhausted = conn.execute(
            "SELECT COUNT(*) AS c FROM accounts WHERE status='exhausted'"
        ).fetchone()["c"]
    return {
        "total": total,
        "enabled": enabled,
        "active": alive,
        "dead": dead,
        "exhausted": exhausted,
        "by_status": {r["status"]: r["c"] for r in by_status},
    }
