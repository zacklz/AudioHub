from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import get_container, require_auth
from app.engine.library import AUDIO_EXTS, finalize_book_dir
from app.engine.manifest import count_completed, load_manifest, save_manifest
from app.engine.metadata import embed_audio_metadata, fetch_and_write_book_metadata
from app.engine.naming import clean_book_title, clean_episode_title, render_episode_base, render_folder_name
from app.engine.path_guard import PathSecurityError
from app.engine.transcode import sniff_ext

router = APIRouter(prefix="/api/staging", tags=["staging"], dependencies=[Depends(require_auth)])
downloads_router = APIRouter(prefix="/api/downloads", tags=["downloads"], dependencies=[Depends(require_auth)])
logger = logging.getLogger("audiohub.downloads")


class DeleteDownloadsRequest(BaseModel):
    names: List[str] = Field(..., min_length=1)


class OrganizeDownloadsRequest(BaseModel):
    names: List[str] = Field(..., min_length=1)
    embed_tags: bool = True


def _delete_download_folder(container: Any, name: str) -> None:
    clean = str(name or "").strip()
    if not clean or clean in (".", "..") or "/" in clean or "\\" in clean:
        raise HTTPException(status_code=400, detail=f"非法目录名：{name}")
    pg = container.path_guard
    try:
        target = pg.assert_writable(pg.staging_root / clean, zone="staging")
    except PathSecurityError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    if target == pg.staging_root or target.parent != pg.staging_root:
        raise HTTPException(status_code=400, detail="禁止删除根目录或越权路径")
    if not target.is_dir():
        raise HTTPException(status_code=404, detail=f"目录不存在：{clean}")

    # Refuse deletion if an active running/reconciling task currently writes to this folder
    target_str = str(target)
    for t in container.db.list_tasks(limit=200):
        if t.get("status") in ("running", "reconciling", "probing") and str(t.get("output_dir") or "") == target_str:
            raise HTTPException(status_code=409, detail=f"目录「{clean}」有正在进行的下载任务，请先暂停或取消任务")

    shutil.rmtree(target)
    logger.info("[downloads] deleted folder=%s", clean)


@downloads_router.get("")
@router.get("")
def list_staging(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    pg = container.path_guard
    staging_root = pg.staging_root
    items: List[Dict[str, Any]] = []
    if staging_root.exists():
        for entry in sorted(staging_root.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            m = load_manifest(entry)
            size_bytes = 0
            audio_count = 0
            for f in entry.rglob("*"):
                if not f.is_file() or f.name.startswith("._"):
                    continue
                size_bytes += f.stat().st_size
                if f.suffix.lower() in AUDIO_EXTS:
                    audio_count += 1
            if m:
                done_cnt, total_cnt = count_completed(m)
            else:
                done_cnt, total_cnt = audio_count, audio_count
            try:
                rel_path = str(entry.relative_to(pg.media_root))
            except ValueError:
                rel_path = f"{staging_root.name}/{entry.name}"
            has_metadata = (entry / "metadata.json").is_file() or (entry / "cover.jpg").is_file()
            items.append(
                {
                    "name": entry.name,
                    "path": str(entry),
                    "rel_path": rel_path,
                    "has_manifest": m is not None,
                    "has_metadata": has_metadata,
                    "source": m.get("source") if m else None,
                    "album_id": m.get("album_id") if m else None,
                    "done": done_cnt,
                    "total": total_cnt,
                    "size_bytes": size_bytes,
                }
            )
    disk_target = staging_root if staging_root.exists() else pg.media_root
    disk_info = None
    if disk_target.exists():
        du = shutil.disk_usage(str(disk_target))
        disk_info = {
            "total_bytes": du.total,
            "used_bytes": du.used,
            "free_bytes": du.free,
            "free_gb": round(du.free / (1024 ** 3), 2),
        }
    return {"staging_root": str(staging_root), "items": items, "disk": disk_info}


@downloads_router.post("/delete")
@router.post("/delete")
def batch_delete_downloads(body: DeleteDownloadsRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    deleted: List[str] = []
    for name in body.names:
        _delete_download_folder(container, name)
        deleted.append(name)
    return {"deleted": deleted, "count": len(deleted)}


@downloads_router.delete("/{folder_name}")
@router.delete("/{folder_name}")
def delete_download(folder_name: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    _delete_download_folder(container, folder_name)
    return {"deleted": folder_name, "ok": True}


def _organize_download_folder(container: Any, name: str, *, embed_tags: bool = True) -> Dict[str, Any]:
    clean = str(name or "").strip()
    if not clean or clean in (".", "..") or "/" in clean or "\\" in clean:
        raise HTTPException(status_code=400, detail=f"非法目录名：{name}")
    pg = container.path_guard
    try:
        src_dir = pg.assert_writable(pg.staging_root / clean, zone="staging")
    except PathSecurityError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    if not src_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"目录不存在：{clean}")

    src_str = str(src_dir)
    linked_tasks = [
        t for t in container.db.list_tasks(limit=200)
        if str(t.get("output_dir") or "") == src_str
    ]
    for t in linked_tasks:
        if t.get("status") in ("running", "reconciling", "probing"):
            raise HTTPException(status_code=409, detail=f"目录「{clean}」有正在运行的任务，请先暂停后再整理")

    manifest = load_manifest(src_dir)
    if not manifest:
        raise HTTPException(status_code=400, detail=f"目录「{clean}」缺少 .manifest.json，暂不支持自动重命名")

    settings = container.config.get_settings()
    auto_clean = bool(settings.get("auto_clean_names", True))
    folder_tmpl = str(settings.get("folder_template") or "{title} - {narrator}")
    naming_tmpl = str(settings.get("naming_template") or "{index:04d} - {title}")
    write_meta = bool(settings.get("write_book_metadata", True))

    src_name = str(manifest.get("source") or "")
    album_id = str(manifest.get("album_id") or "")
    raw_title = str(manifest.get("title") or clean)
    narrator = ""
    if linked_tasks:
        narrator = str(linked_tasks[0].get("narrator") or "")
    if not narrator and " - " in clean:
        narrator = clean.rsplit(" - ", 1)[-1].strip()

    adapter = container.adapters.get(src_name)
    book_title = (clean_book_title(raw_title) if auto_clean else raw_title) or raw_title

    meta_info: Dict[str, Any] = {}
    if write_meta:
        meta_info = fetch_and_write_book_metadata(
            adapter=adapter,
            source=src_name,
            album_id=album_id,
            output_dir=src_dir,
            book_title=book_title,
            narrator=narrator,
            raw_title=raw_title,
            overwrite=True,
        )
        narrator = str(meta_info.get("narrator") or narrator)
        book_title = str(meta_info.get("title") or book_title)

    cover_path = meta_info.get("cover_path") or (
        str(src_dir / "cover.jpg") if (src_dir / "cover.jpg").is_file() else ""
    )
    pub_year = str(meta_info.get("pub_year") or "")

    total_eps = int(manifest.get("total") or len(manifest.get("episodes") or []))
    renamed_files = 0
    tagged_files = 0
    for ep in manifest.get("episodes") or []:
        if not ep.get("done") or not ep.get("file"):
            continue
        old_fp = src_dir / str(ep["file"])
        if not old_fp.is_file():
            continue
        ep_idx = int(ep["index"])
        raw_ep = str(ep.get("title") or "")
        ep_clean = clean_episode_title(raw_ep, book_title=book_title, index=ep_idx) if auto_clean else raw_ep
        new_base = render_episode_base(
            naming_tmpl,
            index=ep_idx,
            title=ep_clean,
            album=book_title,
            narrator=narrator,
            auto_clean=False,
        )
        new_name = new_base + old_fp.suffix.lower()
        new_fp = src_dir / new_name
        if new_name != old_fp.name and not new_fp.exists():
            os.replace(old_fp, new_fp)
            ep["file"] = new_name
            renamed_files += 1
            old_fp = new_fp
        if embed_tags and sniff_ext(str(old_fp)) is not None:
            ok = embed_audio_metadata(
                str(old_fp),
                title=ep_clean or new_base,
                album=book_title,
                artist=narrator,
                album_artist=narrator,
                track=f"{ep_idx}/{total_eps}" if total_eps > 0 else str(ep_idx),
                date=pub_year,
                cover_path=cover_path or None,
            )
            if ok:
                tagged_files += 1
        ep["size"] = old_fp.stat().st_size

    manifest["title"] = book_title
    save_manifest(src_dir, manifest)

    target_folder = render_folder_name(
        folder_tmpl,
        title=book_title,
        narrator=narrator,
        source=src_name,
        album_id=album_id,
        auto_clean=False,
    )
    dst_dir = pg.assert_writable(pg.staging_root / target_folder, zone="staging")
    final_dir = src_dir
    if dst_dir != src_dir and not dst_dir.exists():
        os.replace(src_dir, dst_dir)
        final_dir = dst_dir

    for t in linked_tasks:
        container.db.update_task(t["id"], title=book_title, narrator=narrator, output_dir=str(final_dir))
        container.db.upsert_task_episodes(t["id"], manifest.get("episodes") or [])

    logger.info(
        "[downloads] organized '%s' -> '%s' (renamed=%d tagged=%d)",
        clean,
        final_dir.name,
        renamed_files,
        tagged_files,
    )
    return {
        "old_name": clean,
        "new_name": final_dir.name,
        "renamed_files": renamed_files,
        "tagged_files": tagged_files,
        "metadata_written": bool(write_meta),
    }


@downloads_router.post("/organize")
@router.post("/organize")
def organize_downloads(body: OrganizeDownloadsRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    results = [_organize_download_folder(container, n, embed_tags=body.embed_tags) for n in body.names]
    return {"results": results, "count": len(results)}


@downloads_router.post("/{folder_name}/finalize")
@router.post("/{folder_name}/finalize")
def finalize_download_folder(folder_name: str, request: Request) -> Dict[str, Any]:
    """Manually move a completed staging book directory into library_root and register in books table."""
    clean = str(folder_name or "").strip()
    if not clean or clean in (".", "..") or "/" in clean or "\\" in clean:
        raise HTTPException(status_code=400, detail=f"非法目录名：{folder_name}")
    container = get_container(request)
    pg = container.path_guard
    try:
        src_dir = pg.assert_writable(pg.staging_root / clean, zone="staging")
    except PathSecurityError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    if not src_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"目录不存在：{clean}")

    src_str = str(src_dir)
    linked_tasks = [
        t for t in container.db.list_tasks(limit=200)
        if str(t.get("output_dir") or "") == src_str
    ]
    for t in linked_tasks:
        if t.get("status") in ("running", "reconciling", "probing"):
            raise HTTPException(status_code=409, detail=f"目录「{clean}」有正在进行的任务，请等待完成或暂停后再入库")

    manifest = load_manifest(src_dir)
    try:
        dst_dir = finalize_book_dir(pg, src_dir)
    except FileExistsError as ex:
        raise HTTPException(status_code=409, detail=str(ex))
    except Exception as ex:
        raise HTTPException(status_code=400, detail=str(ex))

    settings = container.config.get_settings()
    naming_tmpl = str(settings.get("naming_template") or "{index:04d} - {title}")
    title = clean.rsplit(" - ", 1)[0].strip() if " - " in clean else clean
    narrator = clean.rsplit(" - ", 1)[1].strip() if " - " in clean else ""
    src_name = str((manifest or {}).get("source") or "local")
    album_id = str((manifest or {}).get("album_id") or "")
    skip_idx = [int(i) for i in ((manifest or {}).get("skipped") or [])]
    if linked_tasks:
        title = str(linked_tasks[0].get("title") or title)
        narrator = str(linked_tasks[0].get("narrator") or narrator)
        src_name = str(linked_tasks[0].get("source") or src_name)
        album_id = str(linked_tasks[0].get("album_id") or album_id)

    book = container.db.upsert_book(
        title=title,
        narrator=narrator,
        source=src_name,
        album_id=album_id,
        library_dir=str(dst_dir),
        manifest_linked=manifest is not None,
        skip_indices=skip_idx,
        naming_template=naming_tmpl,
    )
    if manifest:
        done_cnt, total_cnt = count_completed(manifest)
        container.db.update_book(book["id"], last_ep_count=max(done_cnt, total_cnt))
    for t in linked_tasks:
        container.db.update_task(t["id"], output_dir=str(dst_dir), book_id=book["id"])

    logger.info("[downloads] finalized '%s' -> '%s'", clean, dst_dir)
    return {"ok": True, "library_dir": str(dst_dir), "book": container.db.get_book(book["id"])}
