from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.deps import get_container, require_auth

router = APIRouter(prefix="/api/sources", tags=["sources"], dependencies=[Depends(require_auth)])


@router.get("")
def list_sources(request: Request, check: bool = Query(default=False)) -> Dict[str, Any]:
    container = get_container(request)
    db_health = container.db.get_all_account_health()
    qq_quota = container.db.get_quota_usage("qqvip")
    qq_limit = int(container.config.get_settings().get("qq_daily_limit") or 1500)

    items: List[Dict[str, Any]] = []
    for name, adapter in container.adapters.items():
        if check:
            h = adapter.account_status()
            db_h = container.db.set_account_health(name, h.status, h.message, extra=h.extra)
        else:
            db_h = db_health.get(name) or {"source": name, "status": "unknown", "message": "尚未检测", "extra": {}}
        item: Dict[str, Any] = {
            "name": name,
            "display_name": adapter.display_name,
            "capabilities": adapter.capabilities,
            "health": db_h,
        }
        if name == "qqvip":
            item["quota"] = {
                "usage_date": qq_quota["usage_date"],
                "fetch_count": qq_quota["fetch_count"],
                "download_count": qq_quota["download_count"],
                "daily_limit": qq_limit,
            }
        items.append(item)
    raw_hh = container.config.get_settings().get("account_health_check_hours")
    health_check_hours = 6 if raw_hh is None else max(0, min(168, int(raw_hh)))
    return {"sources": items, "health_check_hours": health_check_hours}


@router.post("/check-health")
def run_health_check_now(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    return container.scheduler.check_accounts_health()


@router.post("/xima/qr")
def create_xima_qr(request: Request) -> Dict[str, Any]:
    adapter = get_container(request).adapters["xima"]
    try:
        return adapter.create_qr()
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"生成喜马拉雅二维码失败：{ex}")


@router.get("/xima/qr/{qr_id}")
def poll_xima_qr(qr_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    adapter = container.adapters["xima"]
    res = adapter.poll_qr(qr_id)
    if res.get("status") == "confirmed" and res.get("health"):
        h = res["health"]
        container.db.set_account_health("xima", h.get("status", "ok"), h.get("message", ""), extra=h.get("extra"))
    return res


@router.post("/qqvip/qr")
def create_qqvip_qr(
    request: Request,
    login_type: str = Query(default="qq", pattern="^(qq|wx)$"),
) -> Dict[str, Any]:
    adapter = get_container(request).adapters["qqvip"]
    try:
        return adapter.create_qr(login_type=login_type)
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"生成 QQ 音乐二维码失败：{ex}")


@router.get("/qqvip/qr/{qr_id}")
def poll_qqvip_qr(qr_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    adapter = container.adapters["qqvip"]
    res = adapter.poll_qr(qr_id)
    if res.get("status") == "confirmed" and res.get("health"):
        h = res["health"]
        container.db.set_account_health("qqvip", h.get("status", "ok"), h.get("message", ""), extra=h.get("extra"))
    return res


@router.post("/qqvip/refresh")
def refresh_qqvip(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    adapter = container.adapters["qqvip"]
    try:
        ok, msg = adapter.refresh_credential()
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"刷新失败：{ex}")
    if ok:
        h = adapter.account_status()
        container.db.set_account_health("qqvip", h.status, h.message, extra=h.extra)
    return {"ok": ok, "message": msg}
