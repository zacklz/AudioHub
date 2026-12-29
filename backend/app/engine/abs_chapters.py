from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger("audiohub.abs")
SH_TZ = timezone(timedelta(hours=8))


def _clean_chapter_title(audio_file: Dict[str, Any], index: int) -> str:
    meta = audio_file.get("metaTags") or {}
    title = str(meta.get("tagTitle") or "").strip()
    if title:
        return title
    fname = str((audio_file.get("metadata") or {}).get("filename") or "")
    stem = Path(fname).stem if fname else ""
    stem = re.sub(r"^\d{3,5}\s*[-_.]\s*", "", stem).strip()
    return stem or f"第{index + 1}集"


def test_abs_connection(
    url: str,
    token: str,
    *,
    http_client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    base = str(url or "").strip().rstrip("/")
    tok = str(token or "").strip()
    if not base or not tok:
        raise ValueError("请先填写 ABS 服务地址与 API Token")
    headers = {"Authorization": f"Bearer {tok}"}
    own = http_client is None
    client = http_client or httpx.Client(timeout=12.0, follow_redirects=True)
    try:
        resp = client.get(f"{base}/api/libraries", headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"ABS 接口返回 HTTP {resp.status_code}")
        data = resp.json()
        libs = data.get("libraries") if isinstance(data, dict) else []
        return {
            "ok": True,
            "libraries": [
                {"id": lb.get("id"), "name": lb.get("name"), "mediaType": lb.get("mediaType")}
                for lb in (libs or [])
                if isinstance(lb, dict)
            ],
        }
    finally:
        if own:
            client.close()


def find_abs_item(
    url: str,
    token: str,
    *,
    title: str,
    library_dir: str = "",
    http_client: Optional[httpx.Client] = None,
) -> Optional[str]:
    """Locate Audiobookshelf library item ID by matching folder name or book title."""
    base = str(url or "").strip().rstrip("/")
    tok = str(token or "").strip()
    if not base or not tok:
        return None
    headers = {"Authorization": f"Bearer {tok}"}
    folder_name = Path(library_dir).name if library_dir else ""
    own = http_client is None
    client = http_client or httpx.Client(timeout=15.0, follow_redirects=True)
    try:
        libs_resp = client.get(f"{base}/api/libraries", headers=headers)
        if libs_resp.status_code != 200:
            return None
        libs = (libs_resp.json() or {}).get("libraries") or []
        for lb in libs:
            lid = lb.get("id")
            if not lid or lb.get("mediaType") not in ("book", None):
                continue
            q = folder_name or title
            sr = client.get(f"{base}/api/libraries/{lid}/search", params={"q": q, "limit": 20}, headers=headers)
            if sr.status_code != 200:
                continue
            books = (sr.json() or {}).get("book") or []
            for entry in books:
                li = entry.get("libraryItem") or entry
                item_id = str(li.get("id") or "")
                rel_path = str(li.get("relPath") or "")
                full_path = str(li.get("path") or "")
                meta_title = str(((li.get("media") or {}).get("metadata") or {}).get("title") or "")
                if folder_name and (rel_path == folder_name or full_path.endswith("/" + folder_name)):
                    return item_id
                if title and meta_title and meta_title.strip().lower() == title.strip().lower():
                    return item_id
        return None
    except Exception as ex:
        logger.warning("find_abs_item failed for %s: %s", title, ex)
        return None
    finally:
        if own:
            client.close()


def append_abs_chapters(
    url: str,
    token: str,
    item_id: str,
    *,
    backup_dir: Path,
    http_client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """Safely append missing chapters in Audiobookshelf without touching old chapters or triggering library scan (PRD §8)."""
    base = str(url or "").strip().rstrip("/")
    tok = str(token or "").strip()
    if not base or not tok:
        raise ValueError("ABS 未配置 URL 或 Token")
    if not item_id:
        raise ValueError("缺少 ABS Item ID")

    headers = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
    own = http_client is None
    client = http_client or httpx.Client(timeout=20.0, follow_redirects=True)
    try:
        resp = client.get(f"{base}/api/items/{item_id}", headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"获取 ABS 条目失败：HTTP {resp.status_code}")
        item = resp.json() or {}
        media = item.get("media") or {}
        old_chapters: List[Dict[str, Any]] = list(media.get("chapters") or [])
        audio_files: List[Dict[str, Any]] = list(media.get("audioFiles") or [])
        audio_files.sort(key=lambda a: (int(a.get("index") or 0), str((a.get("metadata") or {}).get("filename") or "")))

        if not audio_files:
            return {"ok": True, "updated": False, "old_count": len(old_chapters), "new_count": len(old_chapters), "message": "ABS 中暂无音轨"}
        if len(audio_files) <= len(old_chapters):
            return {
                "ok": True,
                "updated": False,
                "old_count": len(old_chapters),
                "new_count": len(old_chapters),
                "added": 0,
                "message": f"章节数已是最新（{len(old_chapters)} 章）",
            }

        # Mandatory pre-write backup of old chapters JSON (PRD §8)
        backup_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(SH_TZ).strftime("%Y%m%d-%H%M%S")
        bak_path = backup_dir / f"{item_id}_{ts}.json"
        bak_path.write_text(json.dumps(old_chapters, ensure_ascii=False, indent=2), encoding="utf-8")

        merged: List[Dict[str, Any]] = [dict(c) for c in old_chapters]
        cursor = float(merged[-1].get("end") or 0.0) if merged else 0.0
        added = 0
        for idx in range(len(old_chapters), len(audio_files)):
            af = audio_files[idx]
            dur = max(0.0, float(af.get("duration") or 0.0))
            start_t = round(cursor, 3)
            end_t = round(cursor + dur, 3)
            merged.append(
                {
                    "id": idx,
                    "start": start_t,
                    "end": end_t,
                    "title": _clean_chapter_title(af, idx),
                }
            )
            cursor = end_t
            added += 1

        # Write chapters back; NEVER trigger ABS library rescan (rescan overwrites custom chapters)
        wresp = client.post(
            f"{base}/api/items/{item_id}/chapters",
            headers=headers,
            json={"chapters": merged},
        )
        if wresp.status_code not in (200, 204):
            raise RuntimeError(f"回写 ABS 章节失败：HTTP {wresp.status_code}")

        return {
            "ok": True,
            "updated": True,
            "old_count": len(old_chapters),
            "new_count": len(merged),
            "added": added,
            "backup_file": str(bak_path),
            "message": f"已安全追加 {added} 章（{len(old_chapters)} → {len(merged)}），旧章节已备份且未触发重扫",
        }
    finally:
        if own:
            client.close()
