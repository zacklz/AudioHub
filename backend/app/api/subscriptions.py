from __future__ import annotations

from pathlib import Path
from threading import Lock
from typing import Literal, Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.deps import get_container, require_auth
from app.engine.abs_chapters import append_abs_chapters, find_abs_item
from app.engine.book_audit import audit_book
from app.engine.book_repair import book_folder, compare, selected_rows
from app.engine.episode_files import valid_name
from app.engine.library import AUDIO_EXTS, import_existing_library
from app.engine.risk import default_rate_limit
from app.engine.subscriptions import check_all_subscriptions, check_book_subscription

books_router = APIRouter(prefix="/api/books", tags=["books"], dependencies=[Depends(require_auth)])
subs_router = APIRouter(prefix="/api/subscriptions", tags=["subscriptions"], dependencies=[Depends(require_auth)])


class UpdateBookRequest(BaseModel):
    title: Optional[str] = None
    narrator: Optional[str] = None
    source: Optional[str] = None
    album_id: Optional[str] = None
    is_subscribed: Optional[bool] = None
    skip_indices: Optional[List[int]] = None
    abs_item_id: Optional[str] = None


@books_router.get("")
def list_books(request: Request, subscribed: bool = Query(default=False)) -> Dict[str, Any]:
    container = get_container(request)
    books = container.db.list_books(subscribed_only=subscribed)
    abs_cfg = container.config.get_settings().get("abs") or {}
    return {
        "books": books,
        "count": len(books),
        "library_root": str(container.path_guard.library_root),
        "abs_enabled": bool(abs_cfg.get("enabled") and abs_cfg.get("url")),
    }


class AudioCheckRequest(BaseModel):
    mode: Literal["standard", "deep"]
    first: Optional[int] = Field(default=None, ge=1, le=9999999)
    last: Optional[int] = Field(default=None, ge=1, le=9999999)


@books_router.get("/audio-check")
def check_progress(request: Request):
    return get_container(request).audio_check.status()


@books_router.post("/audio-check/{job_id}/cancel")
def stop_audio_check(job_id: str, request: Request):
    if not get_container(request).audio_check.cancel(job_id):
        raise HTTPException(409, "该体检已结束")
    return {"ok": True}


@books_router.post("/{book_id}/audio-check", status_code=202)
def start_audio_check(book_id: str, body: AudioCheckRequest, request: Request):
    container = get_container(request)
    book, folder = _book_path(container, book_id)
    if (body.first is None) != (body.last is None) or (body.first and body.first > body.last):
        raise HTTPException(422, "请填写完整的起止编号，或留空检查全书")
    try:
        return container.audio_check.start(book, folder, body.mode, body.first, body.last)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(503, str(exc))


@books_router.post("/import")
def import_library_books(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    return import_existing_library(container.db, container.path_guard.library_root)


@books_router.patch("/{book_id}")
def patch_book(book_id: str, body: UpdateBookRequest, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    book = container.db.get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="书目不存在")
    updates: Dict[str, Any] = {}
    if body.title is not None:
        updates["title"] = body.title.strip()
    if body.narrator is not None:
        updates["narrator"] = body.narrator.strip()
    if body.source is not None:
        if body.source not in ("xima", "qqvip", "kw", "local"):
            raise HTTPException(status_code=400, detail=f"无效来源：{body.source}")
        updates["source"] = body.source
    if body.album_id is not None:
        updates["album_id"] = body.album_id.strip()
    if body.is_subscribed is not None:
        eff_src = updates.get("source", book.get("source"))
        eff_alb = updates.get("album_id", book.get("album_id"))
        if body.is_subscribed and (eff_src not in ("xima", "qqvip", "kw") or not eff_alb):
            raise HTTPException(status_code=400, detail="请先绑定在线平台来源与专辑 ID 后再开启连载订阅")
        updates["is_subscribed"] = body.is_subscribed
    if body.skip_indices is not None:
        updates["skip_indices"] = body.skip_indices
    if body.abs_item_id is not None:
        updates["abs_item_id"] = body.abs_item_id.strip()

    updated = container.db.update_book(book_id, **updates)
    return {"ok": True, "book": updated}


@books_router.delete("/{book_id}")
def delete_book_record(book_id: str, request: Request) -> Dict[str, Any]:
    """Remove DB book record only (NEVER deletes local audio files in library)."""
    container = get_container(request)
    if not container.db.get_book(book_id):
        raise HTTPException(status_code=404, detail="书目不存在")
    container.db.delete_book(book_id)
    return {"ok": True, "deleted": book_id}


@books_router.get("/{book_id}/audit")
def audit_library_book(book_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    book = container.db.get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="书目不存在")
    folder = Path(book.get("library_dir") or "")
    guard = container.path_guard
    if not folder.is_absolute() or folder.is_symlink() or not guard.is_library_path(folder):
        raise HTTPException(status_code=400, detail="书目目录超出听书库或为软链接")
    try:
        return audit_book(folder.resolve())
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        raise HTTPException(status_code=422, detail="无法体检，请检查目录权限和章节清单格式")


@books_router.post("/{book_id}/abs-chapters")
def sync_book_abs_chapters(book_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    book = container.db.get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="书目不存在")
    abs_cfg = container.config.get_settings().get("abs") or {}
    abs_sec = container.config.get_secrets().get("abs") or {}
    url = str(abs_cfg.get("url") or "").strip()
    token = str(abs_sec.get("token") or "").strip()
    if not url or not token:
        raise HTTPException(status_code=400, detail="请先在「系统设置」中配置 Audiobookshelf 地址与 Token")

    item_id = str(book.get("abs_item_id") or "").strip()
    if not item_id:
        item_id = find_abs_item(
            url,
            token,
            title=str(book.get("title") or ""),
            library_dir=str(book.get("library_dir") or ""),
        ) or ""
        if not item_id:
            raise HTTPException(status_code=404, detail="未在 Audiobookshelf 中匹配到该书目，可手动填写 ABS Item ID")
        container.db.update_book(book_id, abs_item_id=item_id)

    try:
        res = append_abs_chapters(
            url,
            token,
            item_id,
            backup_dir=container.config.data_dir / "abs_backups",
        )
    except Exception as ex:
        raise HTTPException(status_code=502, detail=str(ex))
    return {**res, "abs_item_id": item_id}


@subs_router.get("")
def list_subscriptions(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    subs = container.db.list_books(subscribed_only=True)
    hour = int(container.config.get_settings().get("subscription_check_hour") or 10)
    return {
        "subscriptions": subs,
        "count": len(subs),
        "check_hour": max(10, min(23, hour)),
    }


@subs_router.post("/{book_id}/check")
def check_one_subscription(book_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    book = container.db.get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="书目不存在")
    return check_book_subscription(
        book,
        db=container.db,
        config=container.config,
        path_guard=container.path_guard,
        adapters=container.adapters,
        scheduler=container.scheduler,
        notifier=container.notifier,
    )


@subs_router.post("/check-all")
def check_all_subs(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    results = check_all_subscriptions(
        db=container.db,
        config=container.config,
        path_guard=container.path_guard,
        adapters=container.adapters,
        scheduler=container.scheduler,
        notifier=container.notifier,
    )
    return {
        "checked": len(results),
        "enqueued": sum(1 for r in results if r.get("enqueued")),
        "results": results,
    }


class ChapterSelection(BaseModel):
    index: int = Field(gt=0, strict=True)
    id: str = Field(min_length=1, max_length=256)
    title: str = Field(max_length=2048)


class RepairRequest(BaseModel):
    source: Literal["xima", "qqvip", "kw"]
    album_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    selection: List[ChapterSelection] = Field(min_length=1, max_length=100)


def _book_path(container, book_id):
    book = container.db.get_book(book_id)
    if not book:
        raise HTTPException(404, "书目不存在")
    try:
        return book, book_folder(book, container.path_guard)
    except (ValueError, RuntimeError, OSError):
        raise HTTPException(400, "书目目录或清单路径不可用")


@books_router.get("/{book_id}/compare")
def compare_library_book(book_id: str, request: Request, source: Literal["xima", "qqvip", "kw"],
                         album_id: str = Query(pattern=r"^[A-Za-z0-9_-]{1,128}$")):
    container = get_container(request)
    book, folder = _book_path(container, book_id)
    if source not in container.adapters:
        raise HTTPException(400, "平台不可用")
    try:
        return compare(book, folder, source, album_id, container.adapters[source])
    except RuntimeError:
        raise HTTPException(502, "平台目录读取失败，请稍后再试")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    except (OSError, KeyError, TypeError, AttributeError, OverflowError):
        raise HTTPException(422, "无法比对，请检查本地及平台目录格式")


_enqueue_lock = Lock()


@books_router.post("/{book_id}/repair", status_code=201)
def repair_book(book_id: str, body: RepairRequest, request: Request):
    container = get_container(request)
    plan = compare_library_book(book_id, request, body.source, body.album_id)
    try:
        rows = selected_rows(plan, [s.model_dump() for s in body.selection])
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    params = default_rate_limit(body.source, len(rows), profile="conservative",
                                qq_daily_limit=int(container.config.get_settings().get("qq_daily_limit") or 1500)).to_dict()
    params.update(selection=rows, repair_mode=plan["mode"], cdn_workers=1)
    with _enqueue_lock:
        book, folder = _book_path(container, book_id)
        if container.db.book_busy(book_id, str(folder)):
            raise HTTPException(409, "本书已有进行中或暂停的任务，请先处理原任务")
        task = container.db.create_task(task_type="repair", source=body.source, album_id=body.album_id,
                                        book_id=book_id, title=book["title"], narrator=book.get("narrator") or "",
                                        output_dir=str(folder), profile="conservative", params=params)
        container.scheduler.enqueue(task["id"])
    return {"task_id": task["id"], "count": len(rows)}


@books_router.get("/{book_id}/listen/{index}")
def listen_issue(book_id: str, index: int, request: Request):
    _, folder = _book_path(get_container(request), book_id)
    try:
        candidates = [r for r in audit_book(folder)["issues"] if r["index"] == index
                      and r["kind"] in ("short", "size") and r.get("folder", ".") == "."]
        names = {r["file"] for r in candidates if valid_name(r.get("file"))}
        if len(names) == 1:
            file = folder / names.pop()
            if (file.suffix.lower() in AUDIO_EXTS and not file.is_symlink() and file.is_file()
                    and file.resolve().parent == folder and not file.name.startswith(".")):
                return FileResponse(file, headers={"Cache-Control": "private, no-store",
                                                   "X-Content-Type-Options": "nosniff"})
    except (ValueError, KeyError, OSError, TypeError, OverflowError):
        pass
    raise HTTPException(404, "没有可唯一定位的异常音频，请重新体检")
