from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.engine.manifest import count_completed, load_manifest
from app.engine.naming import clean_book_title
from app.engine.path_guard import PathGuard

AUDIO_EXTS = {".mp3", ".m4a", ".m4b", ".flac", ".ogg", ".wav", ".aac", ".opus", ".wma", ".flv"}


def scan_library_readonly(library_root: Path) -> List[Dict[str, Any]]:
    """Read-only scan of library_root (NEVER modifies files)."""
    if not library_root.is_dir():
        return []
    books: List[Dict[str, Any]] = []
    for entry in sorted(library_root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        audio_count = 0
        total_bytes = 0
        for f in entry.rglob("*"):
            if not f.is_file() or f.name.startswith("._"):
                continue
            total_bytes += f.stat().st_size
            if f.suffix.lower() in AUDIO_EXTS:
                audio_count += 1
        m = load_manifest(entry)
        item: Dict[str, Any] = {
            "folder": entry.name,
            "audio_files": audio_count,
            "size_bytes": total_bytes,
            "has_manifest": m is not None,
        }
        if m:
            item["manifest"] = {
                "source": m.get("source"),
                "album_id": str(m.get("album_id") or ""),
                "title": m.get("title"),
                "total": m.get("total"),
                "skipped": m.get("skipped") or [],
                "updated_at": m.get("updated_at"),
            }
        books.append(item)
    return books


def count_library_books(library_root: Path) -> int:
    if not library_root.is_dir():
        return 0
    return sum(1 for e in library_root.iterdir() if e.is_dir() and not e.name.startswith("."))


def import_existing_library(db: Any, library_root: Path) -> Dict[str, Any]:
    """Read-only scan of library_root and idempotent registration into books table (PRD §7).

    NEVER modifies any file inside library_root. Preserves existing is_subscribed / abs_item_id flags.
    """
    if not library_root.is_dir():
        return {"scanned": 0, "imported": 0, "updated": 0, "books": []}

    scanned = 0
    imported = 0
    updated = 0
    result_books: List[Dict[str, Any]] = []
    for entry in sorted(library_root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        scanned += 1
        dir_str = str(entry.resolve())
        m = load_manifest(entry)

        meta: Dict[str, Any] = {}
        meta_file = entry / "metadata.json"
        if meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                meta = {}

        audio_count = sum(
            1
            for f in entry.rglob("*")
            if f.is_file() and not f.name.startswith("._") and f.suffix.lower() in AUDIO_EXTS
        )

        # Infer source, album_id, title, narrator, skip_indices
        src = str((m or {}).get("source") or "local").strip()
        if src == "qq":
            src = "qqvip"
        album_id = str((m or {}).get("album_id") or "").strip()
        skip_indices = [int(i) for i in ((m or {}).get("skipped") or [])]

        folder_title = entry.name
        folder_narrator = ""
        if " - " in entry.name:
            parts = entry.name.rsplit(" - ", 1)
            folder_title = parts[0].strip()
            folder_narrator = parts[1].strip()

        meta_narrs = meta.get("narrators") or []
        narrator = str(meta_narrs[0] if meta_narrs else folder_narrator).strip()
        raw_title = str(meta.get("title") or (m or {}).get("title") or folder_title).strip()
        title = clean_book_title(raw_title) or raw_title

        ep_count = audio_count
        if m:
            done_cnt, total_cnt = count_completed(m)
            ep_count = max(audio_count, total_cnt, done_cnt)

        existing = db.get_book_by_dir(dir_str)
        if not existing and src in ("xima", "qqvip", "kw") and album_id:
            existing = db.get_book_by_source_album(src, album_id)

        if existing:
            book = db.update_book(
                existing["id"],
                title=title,
                narrator=narrator or existing.get("narrator") or "",
                source=src if src != "local" else (existing.get("source") or "local"),
                album_id=album_id or existing.get("album_id") or "",
                library_dir=dir_str,
                manifest_linked=bool(m is not None),
                skip_indices=skip_indices or existing.get("skip_indices") or [],
                last_ep_count=ep_count,
            )
            updated += 1
        else:
            book = db.upsert_book(
                title=title,
                narrator=narrator,
                source=src,
                album_id=album_id,
                library_dir=dir_str,
                manifest_linked=bool(m is not None),
                skip_indices=skip_indices,
                is_subscribed=False,
            )
            book = db.update_book(book["id"], last_ep_count=ep_count)
            imported += 1
        if book:
            result_books.append(book)

    return {
        "scanned": scanned,
        "imported": imported,
        "updated": updated,
        "books": result_books,
    }


def finalize_book_dir(
    path_guard: PathGuard,
    staging_dir: Path,
    target_folder_name: Optional[str] = None,
) -> Path:
    """Ensure completed book directory lives in library_root (no-op if already in place)."""
    src = path_guard.assert_writable(staging_dir, zone="any_writable")
    if not src.is_dir():
        raise FileNotFoundError(f"下载目录不存在：{src}")
    folder = target_folder_name or src.name
    dst = path_guard.assert_writable(path_guard.library_root / folder, zone="library")
    if src.resolve() == dst.resolve():
        return dst
    if dst.exists():
        raise FileExistsError(f"听书库已存在同名目录，已阻止覆盖：{dst.name}")

    # Check free space if cross-device (same-fs mv uses 0 extra space)
    total_size = sum(f.stat().st_size for f in src.rglob("*") if f.is_file())
    if not path_guard.same_filesystem(src, dst.parent):
        free_bytes = shutil.disk_usage(str(dst.parent)).free
        if free_bytes < total_size * 1.1:
            raise RuntimeError("听书库所在磁盘剩余空间不足，已阻止入库")

    dst.parent.mkdir(parents=True, exist_ok=True)
    if path_guard.same_filesystem(src, dst.parent):
        os.rename(str(src), str(dst))
    else:
        shutil.move(str(src), str(dst))
    return dst
