from __future__ import annotations

import json
import os
import time
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, Union

from app.engine.episode_files import EpisodeFiles

MANIFEST_FILENAME = ".manifest.json"


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def manifest_path(dirpath: Union[str, Path]) -> Path:
    return Path(dirpath) / MANIFEST_FILENAME


def init_manifest(
    source: str,
    album_id: str,
    title: str,
    episodes: List[Dict[str, Any]],
    skip_indices: Optional[Iterable[int]] = None,
) -> Dict[str, Any]:
    skip_set: Set[int] = {int(i) for i in (skip_indices or [])}
    ep_rows: List[Dict[str, Any]] = []
    for e in episodes:
        idx = int(e["index"])
        if idx in skip_set:
            continue
        ep_rows.append(
            {
                "id": str(e["id"]),
                "index": idx,
                "title": str(e.get("title") or ""),
                "file": None,
                "size": 0,
                "duration": None,
                "done": False,
                "attempts": 0,
            }
        )
    m: Dict[str, Any] = {
        "source": source,
        "album_id": str(album_id),
        "title": title,
        "total": len(ep_rows),
        "episodes": ep_rows,
        "updated_at": _now_str(),
    }
    if skip_set:
        m["skipped"] = sorted(skip_set)
    return m


def load_manifest(dirpath: Union[str, Path]) -> Optional[Dict[str, Any]]:
    p = manifest_path(dirpath)
    if not p.exists():
        return None
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def save_manifest(dirpath: Union[str, Path], manifest: Dict[str, Any]) -> Path:
    """Atomic save of .manifest.json compatible with audioget.py."""
    d = Path(dirpath)
    d.mkdir(parents=True, exist_ok=True)
    manifest["updated_at"] = _now_str()
    p = manifest_path(d)
    if p.is_symlink():
        raise ValueError("清单为软链接")
    f = tempfile.NamedTemporaryFile("w", dir=d, prefix=".manifest-", encoding="utf-8", delete=False)
    tmp = Path(f.name)
    try:
        with f:
            json.dump(manifest, f, ensure_ascii=False, indent=1)
        if p.exists():
            tmp.chmod(p.stat().st_mode & 0o777)
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)
    return p


def apply_skip_rules(manifest: Dict[str, Any], skip_indices: Iterable[int]) -> List[Dict[str, Any]]:
    """Permanently exclude episode indices and shrink manifest total accordingly."""
    new_skip = {int(i) for i in skip_indices}
    existing_skip = {int(i) for i in (manifest.get("skipped") or [])}
    merged_skip = sorted(existing_skip | new_skip)
    dropped = [e for e in manifest.get("episodes") or [] if int(e["index"]) in new_skip]
    manifest["episodes"] = [e for e in manifest.get("episodes") or [] if int(e["index"]) not in new_skip]
    manifest["total"] = len(manifest["episodes"])
    if merged_skip:
        manifest["skipped"] = merged_skip
    return dropped


def validate_episode_mapping(existing, incoming, skipped):
    """Reject ambiguous catalog changes before appending even one episode."""
    by_id, by_index = {}, {}
    for row in (*existing, *incoming):
        index = int(row["index"])
        if index in skipped:
            continue
        eid = str(row.get("id") or "").strip()
        if not eid or index < 1:
            raise ValueError("章节标识或集号无效，请核对目录")
        if by_id.setdefault(eid, index) != index or by_index.setdefault(index, eid) != eid:
            raise ValueError(f"第 {index} 集的章节标识与集号冲突，已暂停本次追更，请核对目录")


def merge_new_episodes(
    manifest: Dict[str, Any],
    platform_episodes: List[Dict[str, Any]],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """In-place incremental merge (PRD §5.6): append new platform episodes without losing existing progress.

    Returns (updated_manifest, newly_added_episodes).
    """
    existing_eps = manifest.setdefault("episodes", [])
    existing_ids = {str(e["id"]) for e in existing_eps}
    existing_indices = {int(e["index"]) for e in existing_eps}
    skip_set = {int(i) for i in (manifest.get("skipped") or [])}

    validate_episode_mapping(existing_eps, platform_episodes, skip_set)
    added: List[Dict[str, Any]] = []
    for pe in platform_episodes:
        pid = str(pe["id"])
        pidx = int(pe["index"])
        if pid in existing_ids or pidx in existing_indices:
            continue
        if pidx in skip_set:
            continue
        row = {
            "id": pid,
            "index": pidx,
            "title": str(pe.get("title") or ""),
            "file": None,
            "size": 0,
            "duration": None,
            "done": False,
            "attempts": 0,
        }
        existing_eps.append(row)
        existing_ids.add(pid)
        existing_indices.add(pidx)
        added.append(row)

    existing_eps.sort(key=lambda e: int(e["index"]))
    manifest["total"] = len(existing_eps)
    manifest["updated_at"] = _now_str()
    return manifest, added


def reconcile_disk(
    dirpath: Union[str, Path],
    manifest: Dict[str, Any],
    min_valid_bytes: int = 4096,
) -> int:
    """Disk-as-truth reconciliation (PRD §5.5): reset done=False if file is missing or corrupted/mismatched."""
    d = Path(dirpath)
    fixed = 0
    rows = manifest.get("episodes") or []
    files = EpisodeFiles(d, rows)
    for e in rows:
        if not e.get("done"):
            continue
        recorded_size = int(e.get("size") or 0)
        fp, _ = files.lookup(e.get("file"), recorded_size, min_valid_bytes)
        actual_size = fp.stat().st_size if fp is not None else 0
        if actual_size <= min_valid_bytes or (recorded_size > 0 and actual_size != recorded_size):
            e.update(done=False, file=None, size=0)
            fixed += 1
    return fixed


def count_completed(manifest: Dict[str, Any]) -> Tuple[int, int]:
    eps = manifest.get("episodes") or []
    done = sum(1 for e in eps if e.get("done"))
    return done, len(eps)


def reset_manifest_episodes(
    dirpath: Union[str, Path],
    ep_indices: Optional[Iterable[int]] = None,
    *,
    remove_files: bool = True,
) -> int:
    """Reset specified (or failed) episodes in .manifest.json so single-episode retry actually re-downloads."""
    d = Path(dirpath)
    m = load_manifest(d)
    if m is None:
        return 0
    target_set = {int(i) for i in ep_indices} if ep_indices else None
    reset_cnt = 0
    for e in m.get("episodes") or []:
        idx = int(e["index"])
        if target_set is not None:
            if idx not in target_set:
                continue
        else:
            if e.get("done"):
                continue
        old_file = e.get("file")
        if remove_files and old_file:
            fp = d / old_file
            if fp.is_file():
                try:
                    fp.unlink()
                except OSError:
                    pass
        e.update(done=False, attempts=0, file=None, size=0, duration=None)
        reset_cnt += 1
    if reset_cnt:
        save_manifest(d, m)
    return reset_cnt
