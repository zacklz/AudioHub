from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.engine.manifest import load_manifest
from app.engine.path_guard import PathGuard

AUDIO_EXTS = {".mp3", ".m4a", ".flac", ".ogg", ".wav", ".aac", ".opus"}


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


def finalize_book_dir(
    path_guard: PathGuard,
    staging_dir: Path,
    target_folder_name: Optional[str] = None,
) -> Path:
    """Safely move completed book directory from staging into library_root (same-volume atomic mv)."""
    src = path_guard.assert_writable(staging_dir, zone="staging")
    if not src.is_dir():
        raise FileNotFoundError(f"下载目录不存在：{src}")
    folder = target_folder_name or src.name
    dst = path_guard.assert_writable(path_guard.library_root / folder, zone="library")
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
