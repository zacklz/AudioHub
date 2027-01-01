from __future__ import annotations

import copy
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.adapters.base import SourceAdapter
from app.config import AppConfig
from app.db.repo import Database
from app.engine.manifest import count_completed, load_manifest, merge_new_episodes, validate_episode_mapping
from app.engine.path_guard import PathGuard
from app.engine.risk import default_rate_limit
from app.notifications.dispatcher import NotificationDispatcher

logger = logging.getLogger("audiohub.subscriptions")
SH_TZ = timezone(timedelta(hours=8))


def _now_str() -> str:
    return datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S")


def check_book_subscription(
    book: Dict[str, Any],
    *,
    db: Database,
    config: AppConfig,
    path_guard: PathGuard,
    adapters: Dict[str, SourceAdapter],
    scheduler: Any,
    notifier: Optional[NotificationDispatcher] = None,
) -> Dict[str, Any]:
    """Check one book for new platform episodes and enqueue an in-place incremental task if found."""
    book_id = book["id"]
    source = str(book.get("source") or "")
    album_id = str(book.get("album_id") or "")
    lib_dir_str = str(book.get("library_dir") or "")
    checked_at = _now_str()

    if source not in adapters or not album_id:
        msg = f"书目未绑定可续更的在线平台来源（source={source or '无'}）"
        db.update_book(book_id, last_checked_at=checked_at, last_check_error=msg)
        return {"book_id": book_id, "title": book.get("title"), "new_count": 0, "enqueued": False, "error": msg}

    lib_dir = Path(lib_dir_str)
    if not lib_dir_str or not lib_dir.is_dir():
        msg = f"书目本地目录不存在：{lib_dir_str}"
        db.update_book(book_id, last_checked_at=checked_at, last_check_error=msg)
        return {"book_id": book_id, "title": book.get("title"), "new_count": 0, "enqueued": False, "error": msg}

    # Ensure target dir is inside library_root or staging_root (never PT!)
    try:
        safe_dir = path_guard.assert_writable(lib_dir, zone="any_writable")
    except Exception as ex:
        msg = str(ex)
        db.update_book(book_id, last_checked_at=checked_at, last_check_error=msg)
        return {"book_id": book_id, "title": book.get("title"), "new_count": 0, "enqueued": False, "error": msg}

    adapter = adapters[source]
    try:
        _, ep_objs = adapter.episodes(album_id)
    except Exception as ex:
        msg = f"拉取平台曲目失败：{ex}"
        db.update_book(book_id, last_checked_at=checked_at, last_check_error=msg)
        return {"book_id": book_id, "title": book.get("title"), "new_count": 0, "enqueued": False, "error": msg}

    try:
        ep_dicts = [e.to_dict() for e in ep_objs]
        if not ep_dicts:
            raise ValueError("平台返回空目录，无法判断更新")
        manifest = load_manifest(safe_dir)
        if manifest is not None and (not isinstance(manifest, dict) or not isinstance(manifest.get("episodes"), list)):
            raise ValueError("本地章节清单格式异常")
        skip_set = {int(i) for i in (book.get("skip_indices") or [])}

        if manifest is not None:
            dry_manifest = copy.deepcopy(manifest)
            if skip_set:
                dry_manifest["skipped"] = sorted(set(dry_manifest.get("skipped") or []) | skip_set)
            _, added = merge_new_episodes(dry_manifest, ep_dicts)
            done_cnt, total_existing = count_completed(manifest)
            new_count = len(added)
            pending_existing = max(0, total_existing - done_cnt)
            total_platform = len(dry_manifest.get("episodes") or [])
        else:
            validate_episode_mapping([], ep_dicts, skip_set)
            existing_audio = sum(
                1 for f in safe_dir.iterdir()
                if f.is_file() and f.suffix.lower() in (".mp3", ".m4a", ".m4b", ".flac", ".aac", ".ogg")
            )
            eligible = [e for e in ep_dicts if int(e["index"]) not in skip_set]
            total_platform = len(eligible)
            new_count = max(0, total_platform - existing_audio)
            pending_existing = 0
    except (ValueError, TypeError, OSError, KeyError, AttributeError, OverflowError) as ex:
        msg = str(ex) if type(ex) is ValueError else "无法读取章节信息，请核对平台目录及本地清单"
        db.update_book(book_id, last_checked_at=checked_at, last_check_error=msg, last_new_count=0)
        return {"book_id": book_id, "title": book.get("title"), "new_count": 0, "enqueued": False, "error": msg}

    db.update_book(
        book_id,
        last_checked_at=checked_at,
        last_ep_count=total_platform,
        last_new_count=new_count,
        last_check_error=None,
    )

    if new_count <= 0 and pending_existing <= 0:
        return {
            "book_id": book_id,
            "title": book.get("title"),
            "source": source,
            "platform_total": total_platform,
            "new_count": 0,
            "enqueued": False,
            "task_id": None,
        }

    # Avoid duplicate active incremental task for the same book
    for t in db.list_tasks(limit=200):
        if (
            t.get("book_id") == book_id
            and t.get("task_type") in ("incremental", "repair")
            and t.get("status") in ("created", "running", "reconciling", "probing", "paused")
        ):
            return {
                "book_id": book_id,
                "title": book.get("title"),
                "source": source,
                "platform_total": total_platform,
                "new_count": new_count,
                "enqueued": False,
                "already_active": True,
                "task_id": t["id"],
            }

    settings = config.get_settings()
    qq_daily = int(settings.get("qq_daily_limit") or 1500)
    use_profile = str(settings.get("default_risk_profile") or "conservative")
    if source in ("qqvip", "kw") and use_profile == "conservative":
        use_profile = "fast"
    rate_params = default_rate_limit(
        source,
        total_episodes=max(1, new_count + pending_existing),
        profile=use_profile,
        qq_daily_limit=qq_daily,
    )
    params_dict = rate_params.to_dict()
    params_dict["skip"] = sorted(skip_set)
    params_dict["incremental_added"] = new_count

    task = db.create_task(
        task_type="incremental",
        source=source,
        album_id=album_id,
        book_id=book_id,
        title=str(book.get("title") or album_id),
        narrator=str(book.get("narrator") or ""),
        output_dir=str(safe_dir),
        profile=use_profile,
        params=params_dict,
        status="created",
    )
    scheduler.enqueue(task["id"])

    if notifier and new_count > 0:
        notifier.emit_event(
            "subscription.new_episodes",
            {
                "book_id": book_id,
                "task_id": task["id"],
                "title": book.get("title"),
                "source": source,
                "added": new_count,
                "total": total_platform,
                "message": f"检测到新增 +{new_count} 集（总计 {total_platform} 集），已创建原地增量续更任务",
            },
            task_id=task["id"],
            severity="info",
        )

    logger.info("[sub] book=%s source=%s +%d new episodes -> task=%s", book.get("title"), source, new_count, task["id"][:8])
    return {
        "book_id": book_id,
        "title": book.get("title"),
        "source": source,
        "platform_total": total_platform,
        "new_count": new_count,
        "enqueued": True,
        "task_id": task["id"],
    }


def check_all_subscriptions(
    *,
    db: Database,
    config: AppConfig,
    path_guard: PathGuard,
    adapters: Dict[str, SourceAdapter],
    scheduler: Any,
    notifier: Optional[NotificationDispatcher] = None,
) -> List[Dict[str, Any]]:
    books = db.list_books(subscribed_only=True)
    results: List[Dict[str, Any]] = []
    for b in books:
        results.append(
            check_book_subscription(
                b,
                db=db,
                config=config,
                path_guard=path_guard,
                adapters=adapters,
                scheduler=scheduler,
                notifier=notifier,
            )
        )
    return results
