from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.deps import get_container, require_auth
from app.engine.manifest import reset_manifest_episodes
from app.engine.naming import clean_book_title, render_folder_name
from app.engine.risk import default_rate_limit
from app.engine.trial import run_trial_download

router = APIRouter(prefix="/api/tasks", tags=["tasks"], dependencies=[Depends(require_auth)])
logger = logging.getLogger("audiohub.tasks")


class CreateTaskRequest(BaseModel):
    task_type: str = Field(default="trial", pattern="^(trial|download|incremental)$")
    source: str = Field(..., pattern="^(xima|kw|qqvip)$")
    album_id: str
    title: str = ""
    narrator: str = ""
    profile: Optional[str] = Field(default=None, pattern="^(conservative|standard|fast|custom)$")
    skip: List[int] = Field(default_factory=list)
    sample_indices: Optional[List[int]] = None
    sample_count: int = 3
    trial_task_id: Optional[str] = None
    custom_params: Optional[Dict[str, Any]] = None
    estimated_total: int = 0
    fallback_sources: List[Dict[str, Any]] = Field(default_factory=list)
    auto_subscribe: bool = False


class RetryTaskRequest(BaseModel):
    episodes: Optional[List[int]] = None


class BatchTaskRequest(BaseModel):
    action: str = Field(..., pattern="^(pause|resume|cancel|delete)$")
    task_ids: List[str] = Field(..., min_length=1)
    delete_files: bool = False


class UpdateTaskSpeedRequest(BaseModel):
    profile: str = Field(..., pattern="^(conservative|standard|fast|custom)$")
    custom_params: Optional[Dict[str, Any]] = None


@router.post("")
def create_task(body: CreateTaskRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    adapter = container.adapters.get(body.source)
    if not adapter:
        raise HTTPException(status_code=404, detail=f"未知源：{body.source}")
    settings = container.config.get_settings()

    if body.task_type == "trial":
        tid = str(uuid.uuid4())
        trial_dir = container.config.trials_dir / tid
        min_dur = int(settings.get("trial_min_duration_sec") or 180)
        max_kbps = int(settings.get("transcode_max_kbps") or 320)
        container.db.create_task(
            task_id=tid,
            task_type="trial",
            source=body.source,
            album_id=body.album_id,
            title=body.title or body.album_id,
            narrator=body.narrator,
            output_dir=str(trial_dir),
            profile="trial",
            params={"sample_count": body.sample_count, "min_duration_sec": min_dur},
            status="probing",
        )
        try:
            res = run_trial_download(
                adapter=adapter,
                album_id=body.album_id,
                trial_dir=trial_dir,
                sample_indices=body.sample_indices,
                sample_count=body.sample_count,
                min_duration_sec=min_dur,
                max_kbps=max_kbps,
                download_fn=container.runner.download_fn,
                transcode_fn=container.runner.transcode_fn,
            )
        except Exception as ex:
            err_msg = f"试水执行异常：{ex}"
            container.db.update_task(tid, status="failed", last_error=err_msg)
            raise HTTPException(status_code=502, detail=err_msg)

        passed = bool(res.get("passed"))
        final_status = "done" if passed else "failed"
        container.db.update_task(
            tid,
            status=final_status,
            title=body.title or res.get("album_title") or body.album_id,
            total_episodes=len(res.get("episodes") or []),
            done_episodes=sum(1 for e in (res.get("episodes") or []) if e.get("done")),
            failed_episodes=sum(1 for e in (res.get("episodes") or []) if not e.get("done")),
            last_error=res.get("blocked_reason") or None,
        )
        if res.get("ffmpeg_missing"):
            container.notifier.emit_event(
                "system.warning",
                {"task_id": tid, "warning": "未检测到 ffmpeg，试水时已降级保留原始格式"},
                task_id=tid,
                severity="warning",
            )
        task = container.db.get_task(tid) or {}
        task["trial_result"] = res
        return task

    # Optional trial validation (only enforced when caller explicitly supplies trial_task_id)
    if body.task_type == "download" and body.trial_task_id:
        trial = container.db.get_task(body.trial_task_id)
        if (
            not trial
            or trial.get("task_type") != "trial"
            or trial.get("source") != body.source
            or str(trial.get("album_id")) != str(body.album_id)
            or trial.get("status") != "done"
        ):
            reason = (trial or {}).get("last_error") or "关联的检测任务未通过"
            raise HTTPException(
                status_code=400,
                detail=f"音频检测未通过：{reason}",
            )

    use_profile = body.profile or str(settings.get("default_risk_profile") or "conservative")
    auto_clean = bool(settings.get("auto_clean_names", True))
    raw_title = body.title or body.album_id
    display_title = (clean_book_title(raw_title) if auto_clean else raw_title) or raw_title
    folder = render_folder_name(
        str(settings.get("folder_template") or "{title} - {narrator}"),
        title=display_title,
        narrator=body.narrator,
        source=body.source,
        album_id=body.album_id,
        auto_clean=auto_clean,
    )
    out_dir = container.path_guard.assert_writable(container.path_guard.staging_root / folder, zone="staging")

    qq_daily = int(settings.get("qq_daily_limit") or 1500)
    rate_params = default_rate_limit(
        body.source,
        total_episodes=body.estimated_total,
        profile=use_profile,
        overrides=body.custom_params,
        qq_daily_limit=qq_daily,
    )
    params_dict = rate_params.to_dict()
    params_dict["raw_title"] = raw_title
    params_dict["skip"] = sorted(set(int(i) for i in body.skip))
    params_dict["trial_task_id"] = body.trial_task_id
    params_dict["auto_subscribe"] = bool(body.auto_subscribe)
    params_dict["fallback_sources"] = [
        {"source": str(fs.get("source")), "album_id": str(fs.get("album_id")), "title": str(fs.get("title") or "")}
        for fs in (body.fallback_sources or [])
        if isinstance(fs, dict)
        and fs.get("source") in ("xima", "kw", "qqvip")
        and fs.get("album_id")
        and (str(fs.get("source")) != body.source or str(fs.get("album_id")) != str(body.album_id))
    ]

    linked_book_id: Optional[str] = None
    if body.auto_subscribe and body.task_type == "download":
        existing_bk = container.db.get_book_by_dir(str(out_dir)) or container.db.get_book_by_source_album(
            body.source, str(body.album_id)
        )
        bk = container.db.upsert_book(
            book_id=existing_bk["id"] if existing_bk else None,
            title=display_title,
            narrator=body.narrator or (existing_bk.get("narrator") if existing_bk else "") or "",
            source=body.source,
            album_id=str(body.album_id),
            library_dir=str(out_dir),
            manifest_linked=bool(existing_bk.get("manifest_linked")) if existing_bk else False,
            skip_indices=params_dict["skip"],
            naming_template=str(settings.get("naming_template") or "{index:04d} - {title}"),
            is_subscribed=True,
        )
        if bk:
            linked_book_id = bk["id"]

    task = container.db.create_task(
        task_type=body.task_type,
        source=body.source,
        album_id=body.album_id,
        book_id=linked_book_id,
        title=display_title,
        narrator=body.narrator,
        output_dir=str(out_dir),
        profile=use_profile,
        params=params_dict,
        status="created",
    )
    container.scheduler.enqueue(task["id"])
    logger.info("[tasks] created id=%s source=%s album=%s title=%s", task["id"][:8], body.source, body.album_id, task.get("title"))
    return task


@router.get("")
def list_tasks(
    request: Request,
    status: Optional[str] = Query(default=None),
    task_type: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> Dict[str, Any]:
    container = get_container(request)
    tasks = container.db.list_tasks(status=status, task_type=task_type, limit=limit)
    for t in tasks:
        if t.get("status") in ("running", "reconciling", "probing"):
            t["live_speed"] = container.runner.get_speed_snapshot(t["id"])
    settings = container.config.get_settings()
    return {
        "tasks": tasks,
        "concurrency": {
            "allow_same_source": bool(settings.get("allow_same_source_concurrency", False)),
            "global_max_concurrency": int(settings.get("global_max_concurrency") or 2),
        },
    }


def _delete_single_task(container: Any, task_id: str, delete_files: bool = False) -> bool:
    task = container.db.get_task(task_id)
    if not task:
        return False
    out_dir_str = str(task.get("output_dir") or "")
    ok = container.scheduler.delete(task_id)
    if ok:
        logger.info("[tasks] deleted id=%s title=%s delete_files=%s", task_id[:8], task.get("title"), delete_files)
    if ok and delete_files and out_dir_str and task["task_type"] not in ("repair", "incremental"):
        try:
            target = container.path_guard.assert_writable(out_dir_str, zone="staging")
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
        except Exception:
            pass
    return ok


@router.post("/batch")
def batch_task_action(body: BatchTaskRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    done_ids: List[str] = []
    for tid in body.task_ids:
        task = container.db.get_task(tid)
        if not task:
            continue
        if body.action == "pause":
            if container.scheduler.pause(tid):
                done_ids.append(tid)
        elif body.action == "resume":
            if task["status"] not in ("done", "cancelled"):
                if container.scheduler.is_running(tid):
                    if task["status"] != "running":
                        container.db.update_task(tid, status="running", pause_reason=None, next_resume_at=None)
                else:
                    container.db.update_task(tid, status="created", pause_reason=None, next_resume_at=None)
                    container.scheduler.enqueue(tid)
                done_ids.append(tid)
        elif body.action == "cancel":
            if container.scheduler.cancel(tid):
                done_ids.append(tid)
        elif body.action == "delete":
            if _delete_single_task(container, tid, delete_files=body.delete_files):
                done_ids.append(tid)
    return {"ok": len(done_ids), "action": body.action, "task_ids": done_ids}


@router.delete("/{task_id}")
def delete_task(
    task_id: str,
    request: Request,
    delete_files: bool = Query(default=False),
) -> Dict[str, Any]:
    container = get_container(request)
    if not container.db.get_task(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    ok = _delete_single_task(container, task_id, delete_files=delete_files)
    return {"ok": ok, "task_id": task_id}


@router.get("/{task_id}")
def get_task(task_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    task = container.db.get_task(task_id, include_episodes=True)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.get("status") in ("running", "reconciling", "probing"):
        task["live_speed"] = container.runner.get_speed_snapshot(task_id)
    return task


@router.get("/{task_id}/logs")
def get_task_logs(
    task_id: str,
    request: Request,
    limit: int = Query(default=200, ge=1, le=1000),
) -> Dict[str, Any]:
    container = get_container(request)
    if not container.db.get_task(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"task_id": task_id, "logs": container.db.list_task_logs(task_id, limit=limit)}


@router.post("/{task_id}/pause")
def pause_task(task_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    if not container.db.get_task(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    ok = container.scheduler.pause(task_id)
    return {"ok": ok, "task": container.db.get_task(task_id)}


@router.post("/{task_id}/resume")
def resume_task(task_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    task = container.db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["status"] in ("done", "cancelled"):
        raise HTTPException(status_code=400, detail=f"当前状态 {task['status']} 不可恢复")
    if container.scheduler.is_running(task_id):
        if task["status"] != "running":
            container.db.update_task(task_id, status="running", pause_reason=None, next_resume_at=None)
        return {"ok": True, "already_running": True, "task": container.db.get_task(task_id)}
    container.db.update_task(task_id, status="created", pause_reason=None, next_resume_at=None)
    container.scheduler.enqueue(task_id)
    return {"ok": True, "task": container.db.get_task(task_id)}


@router.post("/{task_id}/cancel")
def cancel_task(task_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    if not container.db.get_task(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    ok = container.scheduler.cancel(task_id)
    return {"ok": ok, "task": container.db.get_task(task_id)}


@router.post("/{task_id}/retry")
def retry_task(
    task_id: str,
    request: Request,
    body: RetryTaskRequest = RetryTaskRequest(),
) -> Dict[str, Any]:
    container = get_container(request)
    task = container.db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["task_type"] == "repair":
        raise HTTPException(status_code=409, detail="请回到书库重新比对，补集任务不允许覆盖重下")
    # Protect paths outside allowed writable library_root from retry/deletion
    if task.get("output_dir"):
        out_path = Path(task["output_dir"])
        in_staging = False
        try:
            container.path_guard.assert_writable(out_path, zone="staging")
            in_staging = True
        except Exception:
            in_staging = False
        if not in_staging and task.get("task_type") != "incremental":
            raise HTTPException(
                status_code=403,
                detail="任务输出目录不在允许写入的听书目录内，已阻止重下修改",
            )

    reset_count = container.db.reset_episode_attempts(task_id, ep_indices=body.episodes)
    # Also reset .manifest.json on disk & delete old file ONLY when inside staging (never delete library files)
    if task.get("output_dir"):
        out_path = Path(task["output_dir"])
        if out_path.is_dir():
            is_staging = False
            try:
                container.path_guard.assert_writable(out_path, zone="staging")
                is_staging = True
            except Exception:
                is_staging = False
            manifest_reset = reset_manifest_episodes(
                out_path,
                ep_indices=body.episodes,
                remove_files=bool(body.episodes) and is_staging,
            )
            reset_count = max(reset_count, manifest_reset)
    container.db.update_task(task_id, status="created", pause_reason=None, next_resume_at=None, last_error=None)
    container.scheduler.enqueue(task_id)
    return {"ok": True, "reset_episodes": reset_count, "task": container.db.get_task(task_id)}


@router.patch("/{task_id}/speed")
def update_task_speed(
    task_id: str,
    body: UpdateTaskSpeedRequest,
    request: Request,
) -> Dict[str, Any]:
    container = get_container(request)
    task = container.db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["status"] in ("done", "cancelled"):
        raise HTTPException(status_code=400, detail=f"当前状态 {task['status']} 不支持修改限速档")
    settings = container.config.get_settings()
    qq_daily = int(settings.get("qq_daily_limit") or 1500)
    total_ep = int(task.get("total_episodes") or 0)
    cur_params = dict(task.get("params") or {})
    new_rate = default_rate_limit(
        task["source"],
        total_episodes=total_ep,
        profile=body.profile,
        overrides=body.custom_params,
        qq_daily_limit=qq_daily,
    ).to_dict()
    for keep_k in ("selection", "repair_mode", "skip", "raw_title", "fallback_sources", "trial_task_id", "min_duration_sec", "transcode_kbps"):
        if keep_k in cur_params:
            new_rate[keep_k] = cur_params[keep_k]
    container.db.update_task(task_id, profile=body.profile, params=new_rate)
    container.db.add_task_log(
        task_id,
        f"限速档已切换为：{body.profile}（间隔 {new_rate['sleep_sec']}s / 并发 {new_rate.get('cdn_workers', 1)}）",
    )
    return {"ok": True, "task": container.db.get_task(task_id)}
