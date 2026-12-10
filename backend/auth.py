# -*- coding: utf-8 -*-
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from db import connect, ensure_db, now_iso

DEFAULT_PASS = "admin123"
SESSION_TTL_HOURS = 12


def ensure_users() -> None:
    ensure_db()
    with connect() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        if n:
            return
        conn.execute(
            "INSERT INTO users(username, password, role) VALUES (?,?,?)",
            ("admin", DEFAULT_PASS, "mapper"),
        )
        conn.execute(
            "INSERT INTO users(username, password, role) VALUES (?,?,?)",
            ("observer", DEFAULT_PASS, "observer"),
        )


def _expiry() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)).isoformat(timespec="seconds")


def _parse_ts(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text))
    except ValueError:
        return None


def login(username: str, password: str) -> str | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT username, role, password FROM users WHERE username=?",
            (username,),
        ).fetchone()
        if not row or row["password"] != password:
            return None
        token = secrets.token_hex(16)
        conn.execute(
            "INSERT INTO app_session(token, username, role, created_at, expires_at) VALUES (?,?,?,?,?)",
            (token, row["username"], row["role"], now_iso(), _expiry()),
        )
    return token


def user_of(token: str | None) -> dict | None:
    if not token:
        return None
    with connect() as conn:
        row = conn.execute(
            "SELECT username, role, expires_at FROM app_session WHERE token=?",
            (str(token),),
        ).fetchone()
        if not row:
            return None
        expires = _parse_ts(row["expires_at"])
        if expires is not None and datetime.now(timezone.utc) > expires:
            conn.execute("DELETE FROM app_session WHERE token=?", (str(token),))
            return None
        return {"username": row["username"], "role": row["role"]}


def logout(token: str | None) -> None:
    if not token:
        return
    try:
        with connect() as conn:
            conn.execute("DELETE FROM app_session WHERE token=?", (str(token),))
    except Exception:
        pass
