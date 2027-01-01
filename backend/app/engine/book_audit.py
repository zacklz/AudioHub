"""Local book checks. Never rewrite a manifest or schedule a download."""
from pathlib import Path
from typing import Any, Dict

from app.engine.manifest import load_manifest, manifest_path


def audit_book(directory: Path) -> Dict[str, Any]:
    if not directory.is_dir():
        raise ValueError("书目目录不存在")
    if manifest_path(directory).is_symlink():
        raise ValueError("清单为软链接，已跳过")
    manifest = load_manifest(directory)
    if manifest is None:
        return {"status": "unverified", "checked": 0, "issues": [], "reason": "缺少清单，无法核对集数"}
    if not isinstance(manifest, dict) or not isinstance(manifest.get("episodes"), list):
        raise ValueError("清单结构异常")
    rows = manifest["episodes"]
    if not rows:
        return {"status": "unverified", "checked": 0, "issues": [], "reason": "清单中没有章节"}

    issues = []
    indices, ids, files = set(), set(), set()
    skipped = {int(i) for i in manifest.get("skipped", [])}
    previous = 0

    def issue(index, kind, message):
        issues.append({"index": index, "kind": kind, "message": message})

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
            issue(idx, "pending", "尚未完成")
            continue
        name = row.get("file")
        if not isinstance(name, str) or not name or name in (".", "..") or Path(name).name != name or "\\" in name:
            issue(idx, "invalid_path", "文件名无效")
            continue
        if name in files:
            issue(idx, "shared_file", "多集指向同一文件")
        files.add(name)
        target = directory / name
        if target.is_symlink():
            issue(idx, "symlink", "跳过软链接")
            continue
        if not target.is_file():
            issue(idx, "missing", "音频文件缺失")
            continue
        size = target.stat().st_size
        recorded = int(row.get("size") or 0)
        if size <= 4096 or (recorded > 0 and size != recorded):
            issue(idx, "size", "文件过小或大小与清单不符")
        duration = float(row.get("duration") or 0)
        if 0 < duration <= 10:
            issue(idx, "short", "清单时长不超过 10 秒，建议试听")

    # Report gaps between known chapters only. A book may start mid-series.
    start, end = min(indices), max(indices)
    ordered = sorted(indices | {i for i in skipped if start < i < end})
    for left, right in zip(ordered, ordered[1:]):
        if right > left + 1:
            issue(left + 1, "gap", f"清单缺少第 {left + 1} 至 {right - 1} 集" if right > left + 2 else f"清单缺少第 {left + 1} 集")
    return {"status": "review" if issues else "ok", "checked": len(rows), "issues": issues}
