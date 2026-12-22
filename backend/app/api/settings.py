from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.api.deps import get_container, require_auth

router = APIRouter(prefix="/api/settings", tags=["settings"], dependencies=[Depends(require_auth)])


class SettingsUpdateRequest(BaseModel):
    settings: Optional[Dict[str, Any]] = None
    secrets: Optional[Dict[str, Any]] = None
    clear_secrets: Optional[Dict[str, bool]] = None


def _strip_redacted_secrets(obj: Any) -> Any:
    """Recursively drop empty or masked ('***') values so saving a form never overwrites real credentials."""
    if not isinstance(obj, dict):
        return obj
    cleaned: Dict[str, Any] = {}
    for k, v in obj.items():
        if isinstance(v, dict):
            sub = _strip_redacted_secrets(v)
            if sub:
                cleaned[k] = sub
        elif v is None:
            continue
        elif isinstance(v, str):
            sv = v.strip()
            if not sv or sv == "***" or sv.endswith("***"):
                continue
            cleaned[k] = sv
        else:
            cleaned[k] = v
    return cleaned


@router.get("")
def get_settings(request: Request) -> Dict[str, Any]:
    return get_container(request).config.get_redacted_view()


@router.put("")
def update_settings(body: SettingsUpdateRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    if body.settings:
        container.config.update_settings(body.settings)
        if "allow_same_source_concurrency" in body.settings or "global_max_concurrency" in body.settings:
            container.scheduler.trigger_dispatch()
    if body.secrets:
        # Never allow overwriting password_hash/session_secret via settings API
        raw_sec = {k: v for k, v in body.secrets.items() if k != "auth"}
        safe_sec = _strip_redacted_secrets(raw_sec)
        if safe_sec:
            container.config.update_secrets(safe_sec)
    if body.clear_secrets:
        for path, should_clear in body.clear_secrets.items():
            if not should_clear or path.startswith("auth"):
                continue
            parts = path.split(".")
            if len(parts) == 2:
                container.config.update_secrets({parts[0]: {parts[1]: ""}})
            elif len(parts) == 3:
                container.config.update_secrets({parts[0]: {parts[1]: {parts[2]: ""}}})
    return container.config.get_redacted_view()


@router.post("/test-notify")
def test_notify(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    return container.notifier.emit_event(
        "system.test",
        {"message": "这是一条来自 Audio Hub 的测试通知（验证推送链路）"},
        severity="info",
    )
