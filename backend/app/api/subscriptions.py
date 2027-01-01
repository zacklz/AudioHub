from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from app.api.deps import get_container, require_auth
from app.engine.abs_chapters import append_abs_chapters, find_abs_item
from app.engine.book_audit import audit_book
from app.engine.library import import_existing_library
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
