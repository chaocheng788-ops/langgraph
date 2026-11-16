"""本地账号与会话认证。

密码：PBKDF2-HMAC-SHA256 + 每账号随机盐，不存明文。
会话：随机 token 存 auth_sessions，通过 HttpOnly Cookie 传递，服务端可随时失效。
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

from . import db

COOKIE_NAME = "vo_session"
SESSION_TTL_DAYS = 7
_PBKDF2_ROUNDS = 120_000


def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), _PBKDF2_ROUNDS
    ).hex()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _public(account_id: str):
    row = db.fetch_one(
        "SELECT id, email, display_name, created_at FROM auth_accounts WHERE id = ?",
        (account_id,),
    )
    return row


def register(email: str, password: str, display_name: str = ""):
    email = email.strip().lower()
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        raise ValueError("邮箱格式不正确")
    if len(password) < 8:
        raise ValueError("密码至少 8 位")
    if db.fetch_one("SELECT id FROM auth_accounts WHERE email = ?", (email,)):
        raise ValueError("该邮箱已注册")

    salt = secrets.token_hex(16)
    account_id = "acct_" + secrets.token_hex(8)
    db.execute(
        "INSERT INTO auth_accounts(id, email, password_hash, salt, display_name) "
        "VALUES (?, ?, ?, ?, ?)",
        (account_id, email, _hash(password, salt), salt, display_name or email.split("@")[0]),
    )
    return _public(account_id)


def login(email: str, password: str):
    email = email.strip().lower()
    row = db.fetch_one("SELECT * FROM auth_accounts WHERE email = ?", (email,))
    if not row or not secrets.compare_digest(row["password_hash"], _hash(password, row["salt"])):
        raise ValueError("邮箱或密码错误")

    token = secrets.token_urlsafe(32)
    expires = _fmt(_utc_now() + timedelta(days=SESSION_TTL_DAYS))
    db.execute(
        "INSERT INTO auth_sessions(token, account_id, expires_at) VALUES (?, ?, ?)",
        (token, row["id"], expires),
    )
    return token


def logout(token: str) -> None:
    if token:
        db.execute("DELETE FROM auth_sessions WHERE token = ?", (token,))


def account_by_token(token: str):
    if not token:
        return None
    row = db.fetch_one(
        "SELECT s.token, s.expires_at, a.id, a.email, a.display_name "
        "FROM auth_sessions s JOIN auth_accounts a ON a.id = s.account_id "
        "WHERE s.token = ?",
        (token,),
    )
    if not row:
        return None
    try:
        expires = datetime.strptime(row["expires_at"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        logout(token)
        return None
    if expires < _utc_now():
        logout(token)
        return None
    return {"id": row["id"], "email": row["email"], "display_name": row["display_name"]}


def current_account(request: Request):
    return account_by_token(request.cookies.get(COOKIE_NAME, ""))


def require_account(request: Request):
    account = current_account(request)
    if not account:
        raise HTTPException(status_code=401, detail="请先登录后再执行此操作")
    return account


def set_cookie(response, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        samesite="lax",
        secure=False,  # 本地 http；上 HTTPS 后应改为 True
        max_age=SESSION_TTL_DAYS * 24 * 3600,
        path="/",
    )
