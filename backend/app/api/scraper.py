from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.deps import get_container, require_auth
from app.engine.naming import clean_book_title, extract_author_hint
from app.engine.path_guard import PathSecurityError
from app.engine.scraper import (
    browse_media_dir,
    execute_scrape_organize,
    preflight_scrape_organize,
    scan_source_dir,
)

router = APIRouter(prefix="/api/scraper", tags=["scraper"], dependencies=[Depends(require_auth)])

_JOBS_LOCK = threading.RLock()
_SCRAPE_JOBS: Dict[str, Dict[str, Any]] = {}


def _prune_old_jobs() -> None:
    now = time.time()
    stale = [
        jid
        for jid, j in _SCRAPE_JOBS.items()
        if j.get("status") != "running" and (now - float(j.get("updated_ts") or 0)) > 3600
    ]
    for jid in stale:
        _SCRAPE_JOBS.pop(jid, None)


class ScanSourceRequest(BaseModel):
    path: str = Field(..., min_length=1)
    probe_durations: bool = False


class MatchMetadataRequest(BaseModel):
    keyword: str = Field(..., min_length=1)
    src: str = Field(default="all", pattern="^(all|xima|qqvip|kw)$")


class ExecuteScrapeRequest(BaseModel):
    source_rel: str = Field(..., min_length=1)
    mode: str = Field(..., pattern="^(hardlink|move|copy|inplace)$")
    title: str = Field(..., min_length=1)
    narrator: str = ""
    author: str = ""
    pub_year: str = ""
    intro: str = ""
    cover_url: str = ""
    tags: List[str] = Field(default_factory=list)
    source: str = "local"
    album_id: str = ""
    selected_files: List[Dict[str, Any]] = Field(..., min_length=1)
    embed_tags: bool = False
    target_folder_override: str = ""
    overwrite: bool = False
    transcode_mp3: bool = False


@router.get("/browse")
def api_browse(request: Request, path: str = Query(default="")) -> Dict[str, Any]:
    container = get_container(request)
    try:
        return browse_media_dir(container.path_guard, rel_path=path)
    except PathSecurityError as ex:
        raise HTTPException(status_code=403, detail=str(ex))
    except FileNotFoundError as ex:
        raise HTTPException(status_code=404, detail=str(ex))


@router.post("/scan")
def api_scan(body: ScanSourceRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    try:
        return scan_source_dir(container.path_guard, body.path, probe_durations=body.probe_durations)
    except PathSecurityError as ex:
        raise HTTPException(status_code=403, detail=str(ex))
    except FileNotFoundError as ex:
        raise HTTPException(status_code=404, detail=str(ex))
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))


@router.post("/match")
def api_match(body: MatchMetadataRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    kw = body.keyword.strip()
    targets = ["xima", "qqvip", "kw"] if body.src == "all" else [body.src]
    candidates: List[Dict[str, Any]] = []
    errors: Dict[str, str] = {}
    for src_name in targets:
        adapter = container.adapters.get(src_name)
        if not adapter:
            continue
        try:
            items = adapter.search(kw, page=1)
            for it in items[:8]:
                d = it.to_dict()
                d["clean_title"] = clean_book_title(d.get("title") or "")
                candidates.append(d)
        except Exception as ex:
            errors[src_name] = str(ex)
    return {"keyword": kw, "candidates": candidates, "errors": errors}


@router.get("/match-detail/{source}/{album_id}")
def api_match_detail(source: str, album_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    adapter = container.adapters.get(source)
    if not adapter:
        raise HTTPException(status_code=404, detail=f"未知来源：{source}")
    detail_fn = getattr(adapter, "album_detail", None)
    if not callable(detail_fn):
        raise HTTPException(status_code=400, detail=f"来源 {source} 不支持详情查询")
    try:
        detail = detail_fn(album_id) or {}
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"拉取元数据失败：{ex}")
    raw_title = str(detail.get("title") or "")
    intro = str(detail.get("intro") or "")
    pub_date = str(detail.get("publish_date") or "")
    return {
        "source": source,
        "album_id": album_id,
        "raw_title": raw_title,
        "title": clean_book_title(raw_title) or raw_title,
        "narrator": str(detail.get("narrator") or ""),
        "author": extract_author_hint(raw_title, intro),
        "pub_year": pub_date[:4] if len(pub_date) >= 4 and pub_date[:4].isdigit() else "",
        "cover_url": str(detail.get("cover_url") or ""),
        "intro": intro,
        "tags": list(detail.get("tags") or []),
    }


@router.post("/execute")
def api_execute(body: ExecuteScrapeRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    try:
        return execute_scrape_organize(
            path_guard=container.path_guard,
            db=container.db,
            settings=container.config.get_settings(),
            source_rel=body.source_rel,
            mode=body.mode,
            title=body.title,
            narrator=body.narrator,
            author=body.author,
            pub_year=body.pub_year,
            intro=body.intro,
            cover_url=body.cover_url,
            tags=body.tags,
            source=body.source,
            album_id=body.album_id,
            selected_files=body.selected_files,
            embed_tags=body.embed_tags,
            target_folder_override=body.target_folder_override,
            overwrite=body.overwrite,
            transcode_mp3=body.transcode_mp3,
        )
    except PathSecurityError as ex:
        raise HTTPException(status_code=403, detail=str(ex))
    except FileExistsError as ex:
        raise HTTPException(status_code=409, detail=str(ex))
    except FileNotFoundError as ex:
        raise HTTPException(status_code=404, detail=str(ex))
    except (ValueError, RuntimeError) as ex:
        raise HTTPException(status_code=400, detail=str(ex))


@router.post("/jobs")
def api_start_scrape_job(body: ExecuteScrapeRequest, request: Request) -> Dict[str, Any]:
    """Start an async scrape/transcode job after synchronous preflight validation."""
    container = get_container(request)
    settings = container.config.get_settings()
    try:
        pre = preflight_scrape_organize(
            path_guard=container.path_guard,
            db=container.db,
            settings=settings,
            source_rel=body.source_rel,
            mode=body.mode,
            title=body.title,
            narrator=body.narrator,
            author=body.author,
            pub_year=body.pub_year,
            intro=body.intro,
            source=body.source,
            album_id=body.album_id,
            selected_files=body.selected_files,
            target_folder_override=body.target_folder_override,
            overwrite=body.overwrite,
            transcode_mp3=body.transcode_mp3,
        )
    except PathSecurityError as ex:
        raise HTTPException(status_code=403, detail=str(ex))
    except FileExistsError as ex:
        raise HTTPException(status_code=409, detail=str(ex))
    except FileNotFoundError as ex:
        raise HTTPException(status_code=404, detail=str(ex))
    except (ValueError, RuntimeError) as ex:
        raise HTTPException(status_code=400, detail=str(ex))

    job_id = uuid.uuid4().hex[:12]
    total = len(pre["resolved_items"])
    now = time.time()
    job: Dict[str, Any] = {
        "job_id": job_id,
        "status": "running",
        "title": pre["book_title"],
        "mode": pre["mode"],
        "transcode_mp3": bool(body.transcode_mp3),
        "done": 0,
        "total": total,
        "current_file": "",
        "result": None,
        "error": None,
        "created_ts": now,
        "updated_ts": now,
    }
    with _JOBS_LOCK:
        _prune_old_jobs()
        _SCRAPE_JOBS[job_id] = job

    def _on_progress(done: int, tot: int, fname: str) -> None:
        with _JOBS_LOCK:
            if job_id in _SCRAPE_JOBS:
                _SCRAPE_JOBS[job_id]["done"] = done
                _SCRAPE_JOBS[job_id]["total"] = tot
                _SCRAPE_JOBS[job_id]["current_file"] = fname
                _SCRAPE_JOBS[job_id]["updated_ts"] = time.time()

    def _worker() -> None:
        try:
            res = execute_scrape_organize(
                path_guard=container.path_guard,
                db=container.db,
                settings=settings,
                source_rel=body.source_rel,
                mode=body.mode,
                title=body.title,
                narrator=body.narrator,
                author=body.author,
                pub_year=body.pub_year,
                intro=body.intro,
                cover_url=body.cover_url,
                tags=body.tags,
                source=body.source,
                album_id=body.album_id,
                selected_files=body.selected_files,
                embed_tags=body.embed_tags,
                target_folder_override=body.target_folder_override,
                overwrite=body.overwrite,
                transcode_mp3=body.transcode_mp3,
                progress_cb=_on_progress,
            )
            with _JOBS_LOCK:
                if job_id in _SCRAPE_JOBS:
                    _SCRAPE_JOBS[job_id]["status"] = "done"
                    _SCRAPE_JOBS[job_id]["done"] = res.get("processed_count", total)
                    _SCRAPE_JOBS[job_id]["result"] = res
                    _SCRAPE_JOBS[job_id]["updated_ts"] = time.time()
        except Exception as ex:
            with _JOBS_LOCK:
                if job_id in _SCRAPE_JOBS:
                    _SCRAPE_JOBS[job_id]["status"] = "failed"
                    _SCRAPE_JOBS[job_id]["error"] = str(ex)
                    _SCRAPE_JOBS[job_id]["updated_ts"] = time.time()

    threading.Thread(target=_worker, name=f"scrape-job-{job_id}", daemon=True).start()
    return dict(job)


@router.get("/jobs")
def api_list_scrape_jobs() -> Dict[str, Any]:
    with _JOBS_LOCK:
        _prune_old_jobs()
        jobs = sorted(_SCRAPE_JOBS.values(), key=lambda j: float(j.get("created_ts") or 0), reverse=True)
        return {"jobs": [dict(j) for j in jobs[:20]]}


@router.get("/jobs/{job_id}")
def api_get_scrape_job(job_id: str) -> Dict[str, Any]:
    with _JOBS_LOCK:
        job = _SCRAPE_JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="整理任务不存在")
        return dict(job)
