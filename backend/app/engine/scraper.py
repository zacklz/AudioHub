from __future__ import annotations

import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.engine.library import AUDIO_EXTS
from app.engine.metadata import embed_audio_metadata
from app.engine.naming import (
    clean_book_title,
    clean_episode_title,
    extract_author_hint,
    render_episode_base,
    render_folder_name,
)
from app.engine.path_guard import PathGuard, PathSecurityError
from app.engine.transcode import probe_duration, sniff_ext

logger = logging.getLogger("audiohub.scraper")

_SKIP_HINT_RE = re.compile(
    r"(片花|预告|宣传|花絮|广告|试听|主题曲|片尾曲|片头曲|插曲|推广|福利|招募|发刊词|前言简介)",
    re.IGNORECASE,
)
_COVER_NAMES = ("cover.jpg", "cover.jpeg", "cover.png", "folder.jpg", "folder.png", "poster.jpg")


def _natural_sort_key(text: str) -> List[Any]:
    parts = re.split(r"(\d+)", str(text or ""))
    return [int(p) if p.isdigit() else p.lower() for p in parts]


def _count_audio_quick(directory: Path, max_depth: int = 2) -> Tuple[int, int, bool]:
    """Return (audio_count, total_bytes, has_subdirs) within max_depth."""
    audio_cnt = 0
    total_bytes = 0
    has_subdirs = False

    def _walk(cur: Path, depth: int) -> None:
        nonlocal audio_cnt, total_bytes, has_subdirs
        try:
            entries = list(cur.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(".") or entry.name.startswith("._"):
                continue
            try:
                if entry.is_dir():
                    if depth == 0:
                        has_subdirs = True
                    if depth < max_depth:
                        _walk(entry, depth + 1)
                elif entry.is_file():
                    sz = entry.stat().st_size
                    total_bytes += sz
                    if entry.suffix.lower() in AUDIO_EXTS:
                        audio_cnt += 1
            except OSError:
                continue

    _walk(directory, 0)
    return audio_cnt, total_bytes, has_subdirs


def _guess_title_narrator(folder_name: str) -> Tuple[str, str]:
    raw = str(folder_name or "").strip()
    # Common patterns: "书名 - 演播", "书名_演播", "书名（演播播讲）"
    if " - " in raw:
        left, right = raw.rsplit(" - ", 1)
        return clean_book_title(left) or left.strip(), right.strip()
    m = re.match(r"^(.+?)[（(]([^()（）]{1,20})(?:播讲|演播)[）)]$", raw)
    if m:
        return clean_book_title(m.group(1)) or m.group(1).strip(), m.group(2).strip()
    return clean_book_title(raw) or raw, ""


def browse_media_dir(path_guard: PathGuard, rel_path: str = "") -> Dict[str, Any]:
    """Browse directories inside media_root safely for local scraping & organizing."""
    clean_rel = str(rel_path or "").strip().lstrip("/")
    target = path_guard.media_root / clean_rel if clean_rel else path_guard.media_root
    safe_dir = path_guard.assert_readable_media(target)
    if not safe_dir.is_dir():
        raise FileNotFoundError(f"目录不存在：{clean_rel or '/'}")

    same_fs_cur = path_guard.same_filesystem(safe_dir, path_guard.library_root)
    cur_rel = "" if safe_dir == path_guard.media_root else str(safe_dir.relative_to(path_guard.media_root))
    parent_rel: Optional[str] = None
    if cur_rel:
        p = Path(cur_rel).parent
        parent_rel = "" if str(p) == "." else str(p)

    shortcuts: List[Dict[str, Any]] = []
    for label, p in (
        ("PT 有声书目录", path_guard.pt_root),
        ("下载暂存目录", path_guard.staging_root),
        ("媒体根目录", path_guard.media_root),
    ):
        if p.is_dir():
            rel = "" if p == path_guard.media_root else str(p.relative_to(path_guard.media_root))
            shortcuts.append(
                {
                    "label": label,
                    "rel_path": rel,
                    "is_pt_protected": path_guard.is_pt_path(p),
                }
            )

    entries: List[Dict[str, Any]] = []
    for entry in sorted(safe_dir.iterdir(), key=lambda p: _natural_sort_key(p.name)):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        is_lib = entry.resolve() == path_guard.library_root.resolve()
        is_pt = path_guard.is_pt_path(entry)
        rel = str(entry.relative_to(path_guard.media_root))
        audio_cnt, total_bytes, has_subdirs = _count_audio_quick(entry, max_depth=2)
        entries.append(
            {
                "name": entry.name,
                "rel_path": rel,
                "audio_count": audio_cnt,
                "size_bytes": total_bytes,
                "has_subdirs": has_subdirs,
                "is_pt_protected": is_pt,
                "is_library_root": is_lib,
                "same_fs_as_library": path_guard.same_filesystem(entry, path_guard.library_root),
            }
        )

    cur_audio_cnt, cur_bytes, _ = _count_audio_quick(safe_dir, max_depth=1)
    return {
        "media_root": str(path_guard.media_root),
        "library_root": str(path_guard.library_root),
        "current_rel": cur_rel,
        "parent_rel": parent_rel,
        "current_audio_count": cur_audio_cnt,
        "current_size_bytes": cur_bytes,
        "is_pt_protected": path_guard.is_pt_path(safe_dir),
        "same_fs_as_library": same_fs_cur,
        "shortcuts": shortcuts,
        "entries": entries,
    }


def scan_source_dir(
    path_guard: PathGuard,
    rel_path: str,
    *,
    probe_durations: bool = False,
) -> Dict[str, Any]:
    """Scan a local folder for audio files, natural-sort them, and prepare organization preview."""
    clean_rel = str(rel_path or "").strip().lstrip("/")
    if not clean_rel:
        raise ValueError("请选择具体的有声书目录，不能直接选择媒体根目录")
    safe_dir = path_guard.assert_readable_media(path_guard.media_root / clean_rel)
    if not safe_dir.is_dir():
        raise FileNotFoundError(f"源目录不存在：{clean_rel}")
    if safe_dir.resolve() == path_guard.library_root.resolve():
        raise PathSecurityError("不能直接把正式听书库根目录作为整理源")

    is_pt = path_guard.is_pt_path(safe_dir)
    same_fs = path_guard.same_filesystem(safe_dir, path_guard.library_root)

    guessed_title, guessed_narrator = _guess_title_narrator(safe_dir.name)
    # Reuse existing metadata.json / description.txt if present in source folder
    existing_intro = ""
    existing_author = ""
    existing_year = ""
    existing_cover = ""
    meta_file = safe_dir / "metadata.json"
    if meta_file.is_file():
        try:
            m = json.loads(meta_file.read_text(encoding="utf-8"))
            if m.get("title"):
                guessed_title = str(m["title"]).strip()
            if m.get("narrators"):
                guessed_narrator = str(m["narrators"][0]).strip()
            if m.get("authors"):
                existing_author = str(m["authors"][0]).strip()
            if m.get("publishedYear"):
                existing_year = str(m["publishedYear"]).strip()
            if m.get("description"):
                existing_intro = str(m["description"]).strip()
        except Exception:
            pass
    if not existing_intro and (safe_dir / "description.txt").is_file():
        try:
            existing_intro = (safe_dir / "description.txt").read_text(encoding="utf-8", errors="ignore").strip()
        except Exception:
            pass
    for cname in _COVER_NAMES:
        if (safe_dir / cname).is_file():
            existing_cover = cname
            break

    audio_paths: List[Path] = []
    for f in safe_dir.rglob("*"):
        if f.is_file() and not f.name.startswith(".") and not f.name.startswith("._"):
            if f.suffix.lower() in AUDIO_EXTS:
                audio_paths.append(f)

    audio_paths.sort(key=lambda p: _natural_sort_key(str(p.relative_to(safe_dir))))

    files: List[Dict[str, Any]] = []
    total_bytes = 0
    for idx, fp in enumerate(audio_paths, start=1):
        rel = str(fp.relative_to(safe_dir))
        sz = fp.stat().st_size
        total_bytes += sz
        stem = fp.stem
        cleaned = clean_episode_title(stem, book_title=guessed_title, index=idx)
        dur = probe_duration(str(fp)) if (probe_durations and len(audio_paths) <= 100) else None
        skip_hint = bool(_SKIP_HINT_RE.search(stem)) or (dur is not None and dur < 120)
        files.append(
            {
                "index": idx,
                "rel_path": rel,
                "name": fp.name,
                "ext": fp.suffix.lower(),
                "size_bytes": sz,
                "duration_sec": dur,
                "clean_title": cleaned,
                "skip_candidate": skip_hint,
                "selected": not skip_hint,
            }
        )

    allowed_modes: List[str] = []
    if same_fs:
        allowed_modes.append("hardlink")
    if not is_pt:
        allowed_modes.append("move")
    allowed_modes.append("copy")

    return {
        "source_rel": str(safe_dir.relative_to(path_guard.media_root)),
        "source_abs": str(safe_dir),
        "folder_name": safe_dir.name,
        "is_pt_protected": is_pt,
        "same_fs_as_library": same_fs,
        "allowed_modes": allowed_modes,
        "default_mode": "hardlink" if (is_pt and same_fs) else ("copy" if is_pt else ("hardlink" if same_fs else "copy")),
        "guessed_title": guessed_title,
        "guessed_narrator": guessed_narrator,
        "existing_author": existing_author,
        "existing_year": existing_year,
        "existing_intro": existing_intro,
        "existing_cover": existing_cover,
        "total_files": len(files),
        "total_bytes": total_bytes,
        "files": files,
    }


def execute_scrape_organize(
    *,
    path_guard: PathGuard,
    db: Any,
    settings: Dict[str, Any],
    source_rel: str,
    mode: str,
    title: str,
    narrator: str = "",
    author: str = "",
    pub_year: str = "",
    intro: str = "",
    cover_url: str = "",
    tags: Optional[List[str]] = None,
    source: str = "local",
    album_id: str = "",
    selected_files: List[Dict[str, Any]],
    embed_tags: bool = False,
    target_folder_override: str = "",
) -> Dict[str, Any]:
    """Organize a local audiobook folder into library_root via hardlink, move, or copy with scraped metadata."""
    mode = str(mode or "").strip().lower()
    if mode not in ("hardlink", "move", "copy"):
        raise ValueError(f"不支持的整理模式：{mode}（仅支持 hardlink / move / copy）")

    clean_rel = str(source_rel or "").strip().lstrip("/")
    if not clean_rel:
        raise ValueError("源目录不能为空")
    src_dir = path_guard.assert_readable_media(path_guard.media_root / clean_rel)
    if not src_dir.is_dir():
        raise FileNotFoundError(f"源目录不存在：{clean_rel}")
    if src_dir.resolve() == path_guard.library_root.resolve():
        raise PathSecurityError("禁止将听书库根目录作为源目录")

    is_pt = path_guard.is_pt_path(src_dir)
    if is_pt and mode == "move":
        raise PathSecurityError("PT 目录受只读保种保护，禁止「移动」源文件，请改用「硬链接」或「复制」模式")

    same_fs = path_guard.same_filesystem(src_dir, path_guard.library_root)
    if mode == "hardlink" and not same_fs:
        raise RuntimeError("源目录与正式听书库不在同一文件系统，无法创建硬链接，请改用「复制」或「移动」模式")

    if not selected_files:
        raise ValueError("请至少保留 1 个音频文件进行整理")

    # Never embed ID3/MP4 tags in-place on hardlinked files — it would mutate source inode and break PT seeding!
    effective_embed = bool(embed_tags) and (mode != "hardlink")

    auto_clean = bool(settings.get("auto_clean_names", True))
    folder_tmpl = str(settings.get("folder_template") or "{title} - {narrator}")
    naming_tmpl = str(settings.get("naming_template") or "{index:04d} - {title}")

    book_title = str(title or "").strip()
    if not book_title:
        book_title, _ = _guess_title_narrator(src_dir.name)
    narrator_clean = str(narrator or "").strip()
    author_clean = str(author or "").strip() or extract_author_hint(book_title, intro)
    year_clean = str(pub_year or "").strip()[:4]

    if target_folder_override and target_folder_override.strip():
        tf = target_folder_override.strip()
        if "/" in tf or "\\" in tf or tf in (".", ".."):
            raise ValueError(f"非法目标目录名：{tf}")
        target_folder = tf
    else:
        target_folder = render_folder_name(
            folder_tmpl,
            title=book_title,
            narrator=narrator_clean,
            source=source if source != "local" else "",
            album_id=album_id,
            auto_clean=False,
        )

    dst_dir = path_guard.assert_writable(path_guard.library_root / target_folder, zone="library")
    if dst_dir.exists():
        raise FileExistsError(f"正式听书库已存在同名目录，已阻止覆盖：{dst_dir.name}")

    # Pre-validate all source files resolve strictly inside src_dir before touching disk
    resolved_items: List[Tuple[Path, str]] = []
    total_needed_bytes = 0
    for item in selected_files:
        f_rel = str(item.get("rel_path") or "").strip().lstrip("/")
        if not f_rel:
            continue
        fp = Path(os.path.realpath(str(src_dir / f_rel)))
        # Ensure file stays inside src_dir
        try:
            fp.relative_to(src_dir)
        except ValueError:
            raise PathSecurityError(f"非法文件路径（越出源目录）：{f_rel}")
        if not fp.is_file():
            raise FileNotFoundError(f"源文件不存在：{f_rel}")
        if is_pt and mode == "move":
            raise PathSecurityError("PT 目录禁止移动")
        ep_title = str(item.get("title") or item.get("clean_title") or fp.stem).strip()
        resolved_items.append((fp, ep_title))
        total_needed_bytes += fp.stat().st_size

    if not resolved_items:
        raise ValueError("没有可处理的有效音频文件")

    # Free-space check when copying or cross-fs moving
    if mode == "copy" or (mode == "move" and not same_fs):
        free_bytes = shutil.disk_usage(str(path_guard.library_root)).free
        if free_bytes < total_needed_bytes * 1.05:
            raise RuntimeError("听书库所在磁盘剩余空间不足，已阻止执行")

    dst_dir.mkdir(parents=True, exist_ok=False)

    # Write cover.jpg (prefer cover_url; fallback to source folder cover image)
    cover_dst = dst_dir / "cover.jpg"
    cover_written = False
    if cover_url and str(cover_url).strip().startswith(("http://", "https://")):
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                resp = client.get(str(cover_url).strip(), headers={"User-Agent": "Mozilla/5.0"})
                if resp.status_code == 200 and len(resp.content) > 512:
                    cover_dst.write_bytes(resp.content)
                    cover_written = True
        except Exception as ex:
            logger.warning("[scraper] cover download failed: %s", ex)
    if not cover_written:
        for cname in _COVER_NAMES:
            cand = src_dir / cname
            if cand.is_file():
                try:
                    shutil.copy2(cand, cover_dst)
                    cover_written = True
                    break
                except OSError:
                    pass

    # Write description.txt & ABS metadata.json
    intro_clean = str(intro or "").strip()
    if intro_clean:
        (dst_dir / "description.txt").write_text(intro_clean + "\n", encoding="utf-8")

    clean_tags = [str(t).strip() for t in (tags or []) if str(t).strip()]
    publisher_map = {"xima": "喜马拉雅", "qqvip": "QQ音乐", "kw": "酷我音乐", "local": "本地整理"}
    abs_meta = {
        "tags": clean_tags,
        "title": book_title,
        "subtitle": f"{narrator_clean}演播" if narrator_clean and not narrator_clean.endswith("演播") else narrator_clean,
        "authors": [author_clean] if author_clean else [],
        "narrators": [narrator_clean] if narrator_clean else [],
        "series": [],
        "genres": ["有声图书"],
        "publishedYear": year_clean or None,
        "publishedDate": None,
        "publisher": publisher_map.get(source, source or "本地整理"),
        "description": intro_clean or None,
        "isbn": None,
        "asin": None,
        "language": "中文",
        "explicit": False,
        "abridged": False,
    }
    (dst_dir / "metadata.json").write_text(json.dumps(abs_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Transfer audio files sequentially with rendered naming template
    processed = 0
    tagged = 0
    total_cnt = len(resolved_items)
    used_names: set = set()
    for idx, (src_fp, raw_ep_title) in enumerate(resolved_items, start=1):
        ep_display = (
            clean_episode_title(raw_ep_title, book_title=book_title, index=idx)
            if auto_clean
            else raw_ep_title
        )
        base = render_episode_base(
            naming_tmpl,
            index=idx,
            title=ep_display,
            album=book_title,
            narrator=narrator_clean,
            auto_clean=False,
        )
        ext = src_fp.suffix.lower()
        cand_name = base + ext
        suffix_n = 2
        while cand_name in used_names or (dst_dir / cand_name).exists():
            cand_name = f"{base}_{suffix_n}{ext}"
            suffix_n += 1
        used_names.add(cand_name)
        dst_fp = dst_dir / cand_name

        if mode == "hardlink":
            os.link(str(src_fp), str(dst_fp))
        elif mode == "move":
            if same_fs:
                os.rename(str(src_fp), str(dst_fp))
            else:
                shutil.move(str(src_fp), str(dst_fp))
        else:
            shutil.copy2(str(src_fp), str(dst_fp))

        processed += 1
        if effective_embed and sniff_ext(str(dst_fp)) is not None:
            ok_tag = embed_audio_metadata(
                str(dst_fp),
                title=ep_display or base,
                album=book_title,
                artist=narrator_clean,
                album_artist=narrator_clean,
                track=f"{idx}/{total_cnt}",
                date=year_clean,
                cover_path=str(cover_dst) if cover_dst.is_file() else None,
            )
            if ok_tag:
                tagged += 1

    # Register in books table
    eff_source = source if source in ("xima", "qqvip", "kw") else "local"
    book = db.upsert_book(
        title=book_title,
        narrator=narrator_clean,
        source=eff_source,
        album_id=str(album_id or ""),
        library_dir=str(dst_dir),
        manifest_linked=False,
        naming_template=naming_tmpl,
        is_subscribed=False,
    )
    book = db.update_book(book["id"], last_ep_count=processed)

    logger.info(
        "[scraper] organized '%s' -> '%s' mode=%s files=%d tagged=%d",
        clean_rel,
        dst_dir.name,
        mode,
        processed,
        tagged,
    )
    return {
        "ok": True,
        "mode": mode,
        "source_rel": clean_rel,
        "target_dir": str(dst_dir),
        "target_folder": dst_dir.name,
        "processed_count": processed,
        "tagged_count": tagged,
        "tags_skipped_for_hardlink": bool(embed_tags) and mode == "hardlink",
        "cover_written": cover_written,
        "book": book,
    }
