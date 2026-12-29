from __future__ import annotations

import hmac
import ipaddress
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.api.deps import SESSION_COOKIE_NAME, get_container, require_auth
from app.security import hash_password, mask_secret, sign_session_token, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRateLimiter:
    """In-memory per-IP brute-force protection: max 5 failures in 5m -> 10m lock."""

    def __init__(self, max_failures: int = 5, window_sec: int = 300, lock_sec: int = 600) -> None:
        self.max_failures = max_failures
        self.window_sec = window_sec
        self.lock_sec = lock_sec
        self._lock = threading.Lock()
        self._failures: Dict[str, List[float]] = {}
        self._locked_until: Dict[str, float] = {}

    def check(self, key: str, now: Optional[float] = None) -> Tuple[bool, int]:
        ts = now if now is not None else time.time()
        with self._lock:
            until = self._locked_until.get(key, 0.0)
            if until > ts:
                return False, int(until - ts) + 1
            if key in self._locked_until and until <= ts:
                self._locked_until.pop(key, None)
            return True, 0

    def record_failure(self, key: str, now: Optional[float] = None) -> Tuple[bool, int]:
        ts = now if now is not None else time.time()
        with self._lock:
            hist = [t for t in self._failures.get(key, []) if ts - t <= self.window_sec]
            hist.append(ts)
            self._failures[key] = hist
            if len(hist) >= self.max_failures:
                self._locked_until[key] = ts + self.lock_sec
                self._failures.pop(key, None)
                return True, self.lock_sec
            return False, 0

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)


_LOGIN_LIMITER = LoginRateLimiter()


def _is_trusted_proxy(host: str) -> bool:
    if not host or host in ("localhost", "testclient"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback
    except ValueError:
        return False


def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if _is_trusted_proxy(peer):
        real_ip = (request.headers.get("X-Real-IP") or "").strip()
        if real_ip:
            return real_ip
        xff = [p.strip() for p in request.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
        if xff:
            return xff[-1]
    return peer


class LoginRequest(BaseModel):
    username: Optional[str] = None
    password: str


class SetupAccountRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=32)
    password: str = Field(..., min_length=6, max_length=128)


class UpdateCredentialsRequest(BaseModel):
    current_password: str
    new_username: Optional[str] = Field(default=None, min_length=2, max_length=32)
    new_password: Optional[str] = Field(default=None, min_length=6, max_length=128)


@router.get("/status")
def auth_status(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    needs = container.config.needs_auth_setup()
    return {
        "needs_setup": needs,
        "username_hint": "",
    }


@router.post("/setup")
def setup_account(body: SetupAccountRequest, request: Request, response: Response) -> Dict[str, str]:
    container = get_container(request)
    if not container.config.needs_auth_setup():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="管理员账号已初始化，请登录后在系统设置修改账密",
        )
    uname = body.username.strip()
    if not uname:
        raise HTTPException(status_code=400, detail="用户名不能为空")
    container.config.update_secrets(
        {
            "auth": {
                "username": uname,
                "password_hash": hash_password(body.password),
                "initialized_by_user": True,
            }
        }
    )
    auth_sec = container.config.get_secrets().get("auth") or {}
    token = sign_session_token(str(auth_sec.get("session_secret") or ""), username=uname)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=86400 * 7,
    )
    return {"status": "ok", "user": uname}


@router.post("/login")
def login(body: LoginRequest, request: Request, response: Response) -> Dict[str, str]:
    container = get_container(request)
    if container.config.needs_auth_setup():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="首次使用请先创建管理员账号与密码",
        )

    ip = _client_ip(request)
    allowed, wait_sec = _LOGIN_LIMITER.check(ip)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"登录失败次数过多，请 {wait_sec} 秒后再试",
        )

    auth_sec = container.config.get_secrets().get("auth") or {}
    stored_user = str(auth_sec.get("username") or "admin")
    pw_hash = str(auth_sec.get("password_hash") or "")

    user_ok = True
    if body.username is not None and body.username.strip():
        user_ok = hmac.compare_digest(
            body.username.strip().encode("utf-8"),
            stored_user.encode("utf-8"),
        )
    pw_ok = verify_password(body.password, pw_hash)

    if not (user_ok and pw_ok):
        locked, lock_s = _LOGIN_LIMITER.record_failure(ip)
        if locked:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"连续失败次数过多，已锁定 {lock_s // 60} 分钟",
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="账号或密码错误",
        )

    _LOGIN_LIMITER.reset(ip)
    token = sign_session_token(str(auth_sec.get("session_secret") or ""), username=stored_user)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=86400 * 7,
    )
    return {"status": "ok", "user": stored_user}


@router.post("/credentials")
def update_credentials(
    body: UpdateCredentialsRequest,
    request: Request,
    response: Response,
    _: Dict[str, str] = Depends(require_auth),
) -> Dict[str, str]:
    container = get_container(request)
    auth_sec = container.config.get_secrets().get("auth") or {}
    pw_hash = str(auth_sec.get("password_hash") or "")
    if pw_hash and not verify_password(body.current_password, pw_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="当前密码不正确")

    patch: Dict[str, Any] = {"initialized_by_user": True}
    new_user = str(auth_sec.get("username") or "admin")
    if body.new_username and body.new_username.strip():
        new_user = body.new_username.strip()
        patch["username"] = new_user
    if body.new_password:
        patch["password_hash"] = hash_password(body.new_password)
    if len(patch) == 1:
        raise HTTPException(status_code=400, detail="请至少填写新的用户名或新密码")

    # Rotate session_secret whenever username or password changes so old cookies immediately expire
    new_session_secret = secrets.token_hex(32)
    patch["session_secret"] = new_session_secret
    container.config.update_secrets({"auth": patch})
    token = sign_session_token(new_session_secret, username=new_user)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=86400 * 7,
    )
    return {"status": "ok", "user": new_user}


@router.post("/logout")
def logout(response: Response) -> Dict[str, str]:
    response.delete_cookie(SESSION_COOKIE_NAME)
    return {"status": "ok"}


@router.get("/me")
def me(request: Request, user: Dict[str, str] = Depends(require_auth)) -> Dict[str, str]:
    auth_sec = get_container(request).config.get_secrets().get("auth") or {}
    return {**user, "username": str(auth_sec.get("username") or user.get("user") or "admin")}


@router.get("/api-key")
def get_api_key_info(request: Request, _: Dict[str, str] = Depends(require_auth)) -> Dict[str, Any]:
    container = get_container(request)
    api_key = str((container.config.get_secrets().get("auth") or {}).get("api_key") or "")
    return {
        "configured": bool(api_key),
        "api_key_masked": mask_secret(api_key) if api_key else "",
        "headers": ["Authorization: Bearer <API_KEY>", "X-API-Key: <API_KEY>"],
        "openapi_url": "/docs",
    }


@router.post("/api-key/rotate")
def rotate_api_key(request: Request, _: Dict[str, str] = Depends(require_auth)) -> Dict[str, Any]:
    container = get_container(request)
    new_key = secrets.token_hex(24)
    container.config.set_secret_value("auth", "api_key", new_key)
    container.db.add_event(
        "system.api_key_rotated",
        {"api_key_masked": mask_secret(new_key), "message": "Agent API Key 已轮换，旧 Key 立即失效"},
        severity="info",
        notify_status="skipped",
    )
    return {
        "status": "ok",
        "api_key": new_key,
        "api_key_masked": mask_secret(new_key),
        "notice": "新 API Key 仅本次完整展示一次，请立即保存（旧 Key 已立即失效）",
    }
