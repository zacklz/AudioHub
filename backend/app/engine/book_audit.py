"""Read-only, local checks. No writes, platform requests, decodes or repair jobs."""
from collections import defaultdict
import os
from pathlib import Path
import re
from typing import Any, Dict

from app.engine.episode_files import EpisodeFiles
from app.engine.library import AUDIO_EXTS
from app.engine.manifest import load_manifest, manifest_path


# Parse only an explicit episode marker or a leading number with a delimiter.
_NUMBER = re.compile(r"^\s*(?:第\s*([0-9]{1,7})\s*[集章回话]|([0-9]{1,7})(?=$|[\s._、:：—-]|[集章回话]))")
_LOOKUP_MESSAGES = {
    "invalid_path": "文件名无效",
    "symlink": "跳过软链接",
    "missing": "音频文件缺失",
    "ambiguous": "同名候选或清单记录不唯一",
    "unconfirmed": "找到相似文件，但大小无法核实",
}


def _gaps(indices, skipped=()):
    if len(indices) < 2:
        return
    start, end = min(indices), max(indices)
    ordered = sorted(indices | {i for i in skipped if start < i < end})
    for left, right in zip(ordered, ordered[1:]):
        if right > left + 1:
            yield left + 1, right - 1


def _raise_walk_error(error):
    raise error


def _audit_filenames(directory: Path, skipped) -> Dict[str, Any]:
    """Use independent numbering per directory. Never assume the first/last episode."""
    checked = numbered = folders = 0
    issues = []
    for root, dirs, names in os.walk(directory, onerror=_raise_walk_error, followlinks=False):
        base = Path(root)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (base / d).is_symlink())
        label = base.relative_to(directory).as_posix()
        numbers = defaultdict(list)
        for name in sorted(names):
            path = base / name
            if (name.startswith(".") or path.suffix.lower() not in AUDIO_EXTS
                    or path.is_symlink() or not path.is_file()):
                continue
            checked += 1
            match = _NUMBER.match(path.stem.lstrip("\ufeff\u200b"))
            index = int(match.group(1) or match.group(2)) if match else None
            if index:
                numbers[index].append(name)
                numbered += 1
            if path.stat().st_size <= 4096:
                issues.append(dict(index=index, kind="size", message="音频文件过小", folder=label, file=name))
        if not numbers:
            continue
        folders += 1
        for index, files in sorted(numbers.items()):
            if len(files) > 1:
                issues.append(dict(index=index, kind="duplicate", message="同一目录内集号重复",
                                   folder=label, files=files))
        for first, last in _gaps(set(numbers), skipped):
            issues.append(dict(index=first, end=last, kind="gap", message="文件编号不连续，可能缺集", folder=label))
    if not checked:
        return {"status": "unverified", "mode": "filenames", "checked": 0,
                "issues": [], "reason": "没有可检查的本地音频文件"}
    return {"status": "review" if issues else "partial", "mode": "filenames",
            "checked": checked, "numbered": numbered, "folders": folders, "issues": issues,
            "reason": "无章节清单，仅检查文件大小及各目录内的编号，无法确认首尾或未编号章节是否齐全"}


def audit_book(directory: Path) -> Dict[str, Any]:
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("书目目录不可用")
    if manifest_path(directory).is_symlink():
        raise ValueError("清单为软链接，已跳过")
    manifest = load_manifest(directory)
    if manifest is None:
        return _audit_filenames(directory, ())
    if not isinstance(manifest, dict) or not isinstance(manifest.get("episodes"), list):
        raise ValueError("清单结构异常")
    rows = manifest["episodes"]
    skipped = {int(i) for i in manifest.get("skipped", [])}
    if not rows:
        return _audit_filenames(directory, skipped)

    issues, matches = [], []
    indices, ids, files = set(), set(), set()
    lookup = EpisodeFiles(directory, rows)
    previous = 0

    def issue(index, kind, message, **extra):
        issues.append({"index": index, "kind": kind, "message": message, **extra})

    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("章节格式异常")
        idx = int(row["index"])
        eid = str(row.get("id") or "").strip()
        if idx < 1 or not eid:
            issue(idx, "invalid", "章节编号或标识无效")
        if idx in indices or eid in ids:
            issue(idx, "duplicate", "集号或章节标识重复")
        if idx < previous:
            issue(idx, "order", "清单顺序异常")
        previous = idx
        indices.add(idx)
        ids.add(eid)
        if not row.get("done"):
            issue(idx, "pending", "清单标记为未完成")
            continue
        name = row.get("file")
        recorded = int(row.get("size") or 0)
        target, reason = lookup.lookup(name, recorded)
        if target is None:
            issue(idx, reason, _LOOKUP_MESSAGES[reason], **({"file": name} if reason != "invalid_path" else {}))
            continue
        if reason == "normalized":
            matches.append({"index": idx, "expected": name, "actual": target.name, "size": recorded})
        if target.name in files:
            issue(idx, "shared_file", "多集指向同一文件", file=target.name)
        files.add(target.name)
        size = target.stat().st_size
        if size <= 4096 or (recorded > 0 and size != recorded):
            issue(idx, "size", "文件过小或大小与清单不符", file=target.name, size=size, expected_size=recorded)
        duration = float(row.get("duration") or 0)
        if 0 < duration <= 10:
            issue(idx, "short", f"清单时长 {duration:.2f} 秒", file=target.name)

    for first, last in _gaps(indices, skipped):
        issue(first, "gap", "清单缺少章节", end=last)
    result = {"status": "review" if issues else "ok", "checked": len(rows), "issues": issues}
    if matches:
        result["matches"] = matches
    return result
