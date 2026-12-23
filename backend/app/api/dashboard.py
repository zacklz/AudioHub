from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Request

from app.api.deps import get_container, require_auth
from app.engine.library import count_library_books

router = APIRouter(prefix="/api", tags=["dashboard"], dependencies=[Depends(require_auth)])
SH_TZ = timezone(timedelta(hours=8))


def _estimate_eta_minutes(task: Dict[str, Any]) -> float:
    total = int(task.get("total_episodes") or 0)
    done = int(task.get("done_episodes") or 0)
    remaining = max(0, total - done)
    if remaining == 0:
        return 0.0
    params = task.get("params") or {}
    sleep_sec = float(params.get("sleep_sec") or 2.0)
    batch_size = max(1, int(params.get("batch_size") or 30))
    batch_pause = float(params.get("batch_pause_sec") or 60.0)
    # Include modest per-episode download overhead (~1.5s) and average jitter factor (~1.15)
    per_ep_sec = sleep_sec * 1.15 + (batch_pause / batch_size) + 1.5
    return round((remaining * per_ep_sec) / 60.0, 1)


@router.get("/dashboard")
def get_dashboard(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    all_tasks = container.db.list_tasks(limit=200)

    active_tasks: List[Dict[str, Any]] = []
    recent_completed: List[Dict[str, Any]] = []
    cutoff = (datetime.now(SH_TZ) - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")

    for t in all_tasks:
        st = t.get("status")
        if t.get("task_type") == "trial" and st in ("done", "failed"):
            continue
        if st in ("created", "probing", "running", "reconciling", "paused"):
            item = dict(t)
            item["eta_minutes"] = _estimate_eta_minutes(t)
            active_tasks.append(item)
        elif st in ("done", "partial", "failed") and (t.get("updated_at") or "") >= cutoff:
            if len(recent_completed) < 10:
                recent_completed.append(t)

    db_health = container.db.get_all_account_health()
    qq_quota = container.db.get_quota_usage("qqvip")
    qq_limit = int(container.config.get_settings().get("qq_daily_limit") or 1500)
    sources: List[Dict[str, Any]] = []
    for name, adapter in container.adapters.items():
        h = db_health.get(name) or {"source": name, "status": "unknown", "message": "尚未检测"}
        item: Dict[str, Any] = {
            "name": name,
            "display_name": adapter.display_name,
            "health": h,
        }
        if name == "qqvip":
            item["quota"] = {
                "usage_date": qq_quota["usage_date"],
                "fetch_count": qq_quota["fetch_count"],
                "download_count": qq_quota["download_count"],
                "daily_limit": qq_limit,
            }
        sources.append(item)

    pg = container.path_guard
    staging_count = 0
    if pg.staging_root.exists():
        staging_count = sum(1 for e in pg.staging_root.iterdir() if e.is_dir())
    disk_target = pg.staging_root if pg.staging_root.exists() else pg.media_root
    disk_info = None
    if disk_target.exists():
        du = shutil.disk_usage(str(disk_target))
        disk_info = {
            "total_gb": round(du.total / (1024 ** 3), 1),
            "used_gb": round(du.used / (1024 ** 3), 1),
            "free_gb": round(du.free / (1024 ** 3), 1),
            "used_percent": round((du.used / du.total) * 100.0, 1) if du.total else 0.0,
        }

    events = container.db.list_events(limit=50)
    alerts = [
        e for e in events if e.get("event_type") in ("account.expired", "system.warning", "disk.low_space")
    ][:5]

    return {
        "active_tasks": active_tasks,
        "recent_completed": recent_completed,
        "sources": sources,
        "disk": disk_info,
        "staging_count": staging_count,
        "library_count": count_library_books(pg.library_root),
        "alerts": alerts,
    }
