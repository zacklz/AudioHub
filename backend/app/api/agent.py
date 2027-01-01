from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import APP_VERSION
from app.api.dashboard import _estimate_eta_minutes
from app.api.deps import get_container, require_auth
from app.api.search import _mark_skip_hints
from app.engine.library import scan_library_readonly
from app.engine.naming import render_folder_name
from app.engine.risk import default_rate_limit
from app.engine.transcode import detect_ffmpeg
from app.engine.trial import run_trial_download

router = APIRouter(prefix="/api/agent", tags=["agent"], dependencies=[Depends(require_auth)])


@router.get("/capabilities")
def agent_capabilities() -> Dict[str, Any]:
    return {
        "name": "Audio Hub Agent API",
        "version": APP_VERSION,
        "auth": {
            "accepted": ["Authorization: Bearer <API_KEY>", "X-API-Key: <API_KEY>", "Cookie: audiohub_session"],
            "rotation": "POST /api/auth/api-key/rotate",
        },
        "endpoints": [
            {"method": "GET", "path": "/api/books/{book_id}/compare?source=&album_id=", "desc": "只读比对目录"},
            {"method": "GET", "path": "/api/books/{book_id}/listen/{index}", "desc": "试听本地异常章节"},
            {"method": "POST", "path": "/api/books/{book_id}/repair", "desc": "确认后仅补选中章节，必须提供集号、标识和标题"},
            {"method": "GET", "path": "/api/books/{book_id}/audit", "desc": "只读核对单本书的章节清单与本地文件"},
            {"method": "GET", "path": "/api/agent/overview", "desc": "单次获取服务健康/账号/配额/活跃任务/告警快照"},
            {"method": "GET", "path": "/api/agent/library", "desc": "只读盘库，返回全部已入库书目及清单元信息（用于去重）"},
            {"method": "GET", "path": "/api/search?src=all&q=", "desc": "多源聚合搜索（喜马匿名、QQ/酷我直连）"},
            {"method": "GET", "path": "/api/albums/{src}/{album_id}/episodes", "desc": "曲目表与首尾/短时片花辅助提示"},
            {"method": "POST", "path": "/api/albums/{src}/{album_id}/probe", "desc": "可取率探针（qqvip/kw/xima）"},
            {"method": "POST", "path": "/api/agent/quick-order", "desc": "一站式预检(dry_run=true)或编排(探针→试水→下单)"},
            {"method": "GET", "path": "/api/tasks/{id}", "desc": "分集粒度任务详情"},
            {"method": "POST", "path": "/api/tasks/{id}/pause|resume|cancel|retry", "desc": "任务控制与单集子集重下"},
            {"method": "GET", "path": "/api/tasks/{id}/logs", "desc": "脱敏任务日志"},
            {"method": "GET", "path": "/api/events", "desc": "历史事件与通知投递状态"},
        ],
        "rules": {
            "trial_gate": "不可绕过；quick-order(dry_run=false) 仍强制执行独立试水任务",
            "skip_policy": "片花排除必须显式传 skip 集号列表，服务端不做关键词自动批杀",
            "xima_search": "始终匿名请求，不消耗会员下载风控额度",
            "media_isolation": "读写严格限制在配置的媒体与听书目录白名单内，防路径穿越",
            "default_rate_limits": {
                "xima_large_gt200": {"sleep_sec": 8.0, "batch_size": 30, "batch_pause_sec": 150.0, "max_per_run": 100},
                "xima_small_le200": {"sleep_sec": 1.5, "batch_size": 30, "batch_pause_sec": 60.0, "max_per_run": 200},
                "qqvip": {"sleep_sec": 4.0, "batch_size": 30, "batch_pause_sec": 120.0, "daily_limit": 1500},
                "kw": {"sleep_sec": 1.0, "batch_size": 30, "batch_pause_sec": 45.0, "max_per_run": 200},
            },
        },
    }


@router.get("/overview")
def agent_overview(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    db_health = container.db.get_all_account_health()
    qq_quota = container.db.get_quota_usage("qqvip")
    qq_limit = int(container.config.get_settings().get("qq_daily_limit") or 1500)

    sources: Dict[str, Any] = {}
    for name in container.adapters:
        h = db_health.get(name) or {"status": "unknown", "message": "尚未检测"}
        entry: Dict[str, Any] = {"status": h.get("status"), "message": h.get("message"), "checked_at": h.get("checked_at")}
        if name == "qqvip":
            dl_cnt = int(qq_quota.get("download_count") or 0)
            entry["quota"] = {
                "usage_date": qq_quota.get("usage_date"),
                "download_count": dl_cnt,
                "fetch_count": int(qq_quota.get("fetch_count") or 0),
                "daily_limit": qq_limit,
                "remaining": max(0, qq_limit - dl_cnt),
            }
        sources[name] = entry

    active_tasks: List[Dict[str, Any]] = []
    for t in container.db.list_tasks(limit=100):
        if t.get("status") in ("created", "probing", "running", "reconciling", "paused"):
            active_tasks.append(
                {
                    "id": t["id"],
                    "title": t["title"],
                    "source": t["source"],
                    "album_id": t["album_id"],
                    "status": t["status"],
                    "pause_reason": t.get("pause_reason"),
                    "next_resume_at": t.get("next_resume_at"),
                    "done": t["done_episodes"],
                    "total": t["total_episodes"],
                    "failed": t["failed_episodes"],
                    "eta_minutes": _estimate_eta_minutes(t),
                }
            )

    pg = container.path_guard
    staging_count = sum(1 for e in pg.staging_root.iterdir() if e.is_dir()) if pg.staging_root.exists() else 0
    disk_target = pg.staging_root if pg.staging_root.exists() else pg.media_root
    free_gb = round(shutil.disk_usage(str(disk_target)).free / (1024 ** 3), 1) if disk_target.exists() else None
    alerts = [
        {"id": e["id"], "type": e["event_type"], "severity": e["severity"], "payload": e["payload"], "created_at": e["created_at"]}
        for e in container.db.list_events(limit=30)
        if e.get("event_type") in ("account.expired", "system.warning", "disk.low_space")
    ][:5]

    return {
        "status": "ok",
        "version": APP_VERSION,
        "ffmpeg_available": bool(detect_ffmpeg()),
        "sources": sources,
        "active_tasks": active_tasks,
        "staging_count": staging_count,
        "disk_free_gb": free_gb,
        "alerts": alerts,
    }


@router.get("/library")
def agent_library(request: Request) -> Dict[str, Any]:
    pg = get_container(request).path_guard
    books = scan_library_readonly(pg.library_root)
    return {
        "library_root": str(pg.library_root),
        "book_count": len(books),
        "manifest_count": sum(1 for b in books if b["has_manifest"]),
        "books": books,
    }


class QuickOrderRequest(BaseModel):
    source: str = Field(..., pattern="^(xima|kw|qqvip)$")
    album_id: str
    title: str = ""
    narrator: str = ""
    skip: List[int] = Field(default_factory=list)
    profile: Optional[str] = Field(default=None, pattern="^(conservative|standard|fast|custom)$")
    custom_params: Optional[Dict[str, Any]] = None
    dry_run: bool = True
    run_probe: bool = True
    sample_count: int = Field(default=3, ge=1, le=5)
    force_after_probe_warn: bool = False


@router.post("/quick-order")
def agent_quick_order(body: QuickOrderRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    adapter = container.adapters.get(body.source)
    if not adapter:
        raise HTTPException(status_code=404, detail=f"未知源：{body.source}")

    # 1) Deduplicate against read-only library scan
    existing_books = scan_library_readonly(container.path_guard.library_root)
    matches = [
        b["folder"]
        for b in existing_books
        if (b.get("manifest") and b["manifest"].get("source") == body.source and str(b["manifest"].get("album_id")) == str(body.album_id))
        or (body.title and body.title.strip().lower() in b["folder"].lower())
    ]

    # 2) Fetch episodes & skip candidates (advisory only)
    try:
        album_title, ep_objs = adapter.episodes(body.album_id)
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"拉取剧集失败：{ex}")
    if not ep_objs:
        return {"status": "failed", "reason": "专辑无可用曲目", "library_matches": matches}

    ep_dicts = _mark_skip_hints([e.to_dict() for e in ep_objs])
    skip_candidates = [e for e in ep_dicts if e.get("skip_candidate")]
    effective_title = body.title or album_title or body.album_id
    skip_sorted = sorted(set(int(i) for i in body.skip))
    effective_total = max(0, len(ep_dicts) - len([e for e in ep_dicts if int(e["index"]) in set(skip_sorted)]))

    # 3) Optional availability probe
    probe_dict: Optional[Dict[str, Any]] = None
    if body.run_probe:
        sample_n = 20 if body.source == "qqvip" else (10 if body.source == "kw" else 3)
        try:
            probe_dict = adapter.probe(body.album_id, sample_n=sample_n).to_dict()
        except Exception as ex:
            probe_dict = {"source": body.source, "album_id": body.album_id, "error": str(ex), "rate": None}

    if body.dry_run:
        return {
            "status": "dry_run",
            "source": body.source,
            "album_id": body.album_id,
            "title": effective_title,
            "total_episodes": len(ep_dicts),
            "effective_total": effective_total,
            "library_matches": matches,
            "probe": probe_dict,
            "head_episodes": ep_dicts[:5],
            "tail_episodes": ep_dicts[-5:] if len(ep_dicts) > 5 else [],
            "skip_candidates": skip_candidates,
            "next_step": "人工核对 skip_candidates 后，带 dry_run=false 和显式 skip 列表再次调用即可（将强制执行试水门禁）",
        }

    # Block on probe warning if high risk (e.g. Ximalaya exclusive on QQ)
    if (
        probe_dict
        and not body.force_after_probe_warn
        and probe_dict.get("ximalaya_exclusive_suspected")
        and probe_dict.get("rate") is not None
        and float(probe_dict["rate"]) < 0.5
    ):
        return {
            "status": "blocked_by_probe",
            "reason": probe_dict.get("verdict") or "可取率探针未通过",
            "probe": probe_dict,
            "library_matches": matches,
        }

    # 4) Mandatory trial gate (NEVER bypassed)
    settings = container.config.get_settings()
    min_dur = int(settings.get("trial_min_duration_sec") or 180)
    max_kbps = int(settings.get("transcode_max_kbps") or 320)
    trial_id = str(uuid.uuid4())
    trial_dir = container.config.trials_dir / trial_id
    container.db.create_task(
        task_id=trial_id,
        task_type="trial",
        source=body.source,
        album_id=body.album_id,
        title=effective_title,
        narrator=body.narrator,
        output_dir=str(trial_dir),
        profile="trial",
        params={"sample_count": body.sample_count, "min_duration_sec": min_dur},
        status="probing",
    )
    try:
        trial_res = run_trial_download(
            adapter=adapter,
            album_id=body.album_id,
            trial_dir=trial_dir,
            sample_count=body.sample_count,
            min_duration_sec=min_dur,
            max_kbps=max_kbps,
            download_fn=container.runner.download_fn,
            transcode_fn=container.runner.transcode_fn,
        )
    except Exception as ex:
        container.db.update_task(
            trial_id,
            status="failed",
            last_error=f"试水异常：{ex}",
        )
        raise HTTPException(status_code=500, detail=f"试水异常：{ex}")
    trial_passed = bool(trial_res.get("passed"))
    container.db.update_task(
        trial_id,
        status="done" if trial_passed else "failed",
        total_episodes=len(trial_res.get("episodes") or []),
        done_episodes=sum(1 for e in (trial_res.get("episodes") or []) if e.get("done")),
        failed_episodes=sum(1 for e in (trial_res.get("episodes") or []) if not e.get("done")),
        last_error=trial_res.get("blocked_reason") or None,
    )
    if not trial_passed:
        return {
            "status": "blocked_by_trial",
            "reason": trial_res.get("blocked_reason") or "试水未通过",
            "trial_task_id": trial_id,
            "trial_result": trial_res,
            "probe": probe_dict,
            "library_matches": matches,
        }

    # 5) Enqueue formal download task
    folder = render_folder_name(
        str(settings.get("folder_template") or "{title} - {narrator}"),
        title=effective_title,
        narrator=body.narrator,
        source=body.source,
        album_id=body.album_id,
    )
    out_dir = container.path_guard.assert_writable(container.path_guard.staging_root / folder, zone="staging")
    qq_daily = int(settings.get("qq_daily_limit") or 1500)
    use_profile = body.profile or str(settings.get("default_risk_profile") or "conservative")
    if use_profile not in ("conservative", "standard", "fast", "custom"):
        use_profile = "conservative"
    rate_params = default_rate_limit(
        body.source,
        total_episodes=effective_total,
        profile=use_profile,
        overrides=body.custom_params,
        qq_daily_limit=qq_daily,
    )
    params_dict = rate_params.to_dict()
    params_dict["skip"] = skip_sorted
    params_dict["trial_task_id"] = trial_id

    task = container.db.create_task(
        task_type="download",
        source=body.source,
        album_id=body.album_id,
        title=effective_title,
        narrator=body.narrator,
        output_dir=str(out_dir),
        profile=use_profile,
        params=params_dict,
        status="created",
    )
    container.scheduler.enqueue(task["id"])
    return {
        "status": "queued",
        "task_id": task["id"],
        "trial_task_id": trial_id,
        "probe": probe_dict,
        "trial_result": trial_res,
        "library_matches": matches,
        "task": task,
    }
