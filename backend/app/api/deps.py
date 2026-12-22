from __future__ import annotations

import hmac
from typing import Any, Dict

from fastapi import Cookie, Header, HTTPException, Request, status

from app.security import verify_session_token

SESSION_COOKIE_NAME = "audiohub_session"


def get_container(request: Request) -> Any:
    return request.app.state.container


def require_auth(
    request: Request,
    audiohub_session: str = Cookie(default="", alias=SESSION_COOKIE_NAME),
    x_api_key: str = Header(default="", alias="X-API-Key"),
    authorization: str = Header(default="", alias="Authorization"),
) -> Dict[str, str]:
    container = get_container(request)
    auth_sec = container.config.get_secrets().get("auth") or {}
    api_key = str(auth_sec.get("api_key") or "")
    session_secret = str(auth_sec.get("session_secret") or "")

    # 1) X-API-Key header
    if x_api_key and api_key and hmac.compare_digest(x_api_key.strip(), api_key):
        return {"user": "api_key", "method": "x_api_key"}

    # 2) Authorization: Bearer <api_key>
    if authorization and api_key:
        parts = authorization.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
            if hmac.compare_digest(token, api_key):
                return {"user": "api_key", "method": "bearer"}

    # 3) HttpOnly session cookie
    if audiohub_session and session_secret:
        user = verify_session_token(session_secret, audiohub_session)
        if user:
            return {"user": user, "method": "cookie"}

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="未登录或会话已过期（支持 Cookie / X-API-Key / Authorization: Bearer）",
    )
