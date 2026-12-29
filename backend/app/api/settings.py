from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.api.deps import get_container, require_auth
from app.engine.abs_chapters import test_abs_connection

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
        patch_settings = dict(body.settings)
        new_qq_limit: Optional[int] = None
        if "qq_daily_limit" in patch_settings and patch_settings["qq_daily_limit"] is not None:
            try:
                raw_lim = int(patch_settings["qq_daily_limit"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="QQ音乐每日下载配额必须是整数")
            new_qq_limit = max(500, min(3000, raw_lim))
            patch_settings["qq_daily_limit"] = new_qq_limit
        sub_hour_changed = False
        if "subscription_check_hour" in patch_settings and patch_settings["subscription_check_hour"] is not None:
            try:
                raw_hr = int(patch_settings["subscription_check_hour"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="连载检查小时必须是整数（10~23）")
            patch_settings["subscription_check_hour"] = max(10, min(23, raw_hr))
            sub_hour_changed = True
        health_hours_changed = False
        if "account_health_check_hours" in patch_settings and patch_settings["account_health_check_hours"] is not None:
            try:
                raw_hh = int(patch_settings["account_health_check_hours"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="账号健康监测周期必须是整数（0~168 小时）")
            patch_settings["account_health_check_hours"] = max(0, min(168, raw_hh))
            health_hours_changed = True
        container.config.update_settings(patch_settings)
        if sub_hour_changed:
            resched = getattr(container.scheduler, "reschedule_subscriptions", None)
            if callable(resched):
                resched()
        if health_hours_changed:
            resched_h = getattr(container.scheduler, "reschedule_health_check", None)
            if callable(resched_h):
                resched_h()
        if new_qq_limit is not None:
            for t in container.db.list_tasks(limit=200):
                if (
                    t.get("source") == "qqvip"
                    and t.get("status") not in ("done", "cancelled")
                    and t.get("profile") != "custom"
                ):
                    p = dict(t.get("params") or {})
                    p["daily_limit"] = new_qq_limit
                    if t.get("profile") in ("fast", "standard"):
                        p["max_per_run"] = new_qq_limit
                    else:
                        p["max_per_run"] = min(new_qq_limit, max(650, new_qq_limit // 2))
                    container.db.update_task(t["id"], params=p)
        if "allow_same_source_concurrency" in patch_settings or "global_max_concurrency" in patch_settings:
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


@router.post("/test-abs")
def test_abs(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    abs_cfg = container.config.get_settings().get("abs") or {}
    abs_sec = container.config.get_secrets().get("abs") or {}
    try:
        return test_abs_connection(str(abs_cfg.get("url") or ""), str(abs_sec.get("token") or ""))
    except Exception as ex:
        raise HTTPException(status_code=502, detail=str(ex))
