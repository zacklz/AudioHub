from __future__ import annotations

import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from app.engine.library import AUDIO_EXTS
from app.engine.manifest import load_manifest, save_manifest
from app.engine.metadata import embed_audio_metadata
from app.engine.naming import (
    clean_book_title,
    clean_episode_title,
    extract_author_hint,
    render_episode_base,
    render_folder_name,
)
from app.engine.path_guard import PathGuard, PathSecurityError
from app.engine.transcode import detect_ffmpeg, probe_duration, process_audio_file, sniff_ext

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
        ("听书目录", path_guard.library_root),
        ("媒体根目录", path_guard.media_root),
    ):
        if p.is_dir():
            rel = "" if p == path_guard.media_root else str(p.relative_to(path_guard.media_root))
            shortcuts.append(
                {
                    "label": label,
                    "rel_path": rel,
                }
            )

    entries: List[Dict[str, Any]] = []
    for entry in sorted(safe_dir.iterdir(), key=lambda p: _natural_sort_key(p.name)):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        is_lib = entry.resolve() == path_guard.library_root.resolve()
        rel = str(entry.relative_to(path_guard.media_root))
        audio_cnt, total_bytes, has_subdirs = _count_audio_quick(entry, max_depth=2)
        entries.append(
            {
                "name": entry.name,
                "rel_path": rel,
                "audio_count": audio_cnt,
                "size_bytes": total_bytes,
                "has_subdirs": has_subdirs,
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
        "same_fs_as_library": same_fs_cur,
        "shortcuts": shortcuts,
        "entries": entries,
    }


def _preview_field(meta: Dict[str, Any], key: str, warnings: List[str], *, person: bool = False) -> str:
    value = meta.get(key)
    if value is None:
        return ""
    if person and isinstance(value, list):
        if any(not isinstance(entry, str) for entry in value):
            warnings.append(f"metadata.json 的 {key} 含无效姓名，已跳过异常项。")
        return next((entry.strip() for entry in value if isinstance(entry, str) and entry.strip()), "")
    if isinstance(value, str):
        return value.strip()
    if key == "publishedYear" and type(value) is int:
        return str(value)
    warnings.append(f"metadata.json 的 {key} 格式异常，已忽略该字段。")
    return ""


def _read_preview_text(path: Path, warnings: List[str]) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8-sig").strip()
    except UnicodeDecodeError:
        warnings.append(f"{path.name} 不是有效的 UTF-8 文本，未载入。")
    except OSError:
        warnings.append(f"{path.name} 读取失败，请检查文件权限。")
    return None


def _read_preview_meta(path: Path, warnings: List[str]) -> Dict[str, Any]:
    raw = _read_preview_text(path, warnings)
    if raw is None:
        return {}
    try:
        meta = json.loads(raw)
    except (ValueError, RecursionError):
        warnings.append("metadata.json 解析失败，已使用目录信息。")
        return {}
    if not isinstance(meta, dict):
        warnings.append("metadata.json 顶层应为对象，已使用目录信息。")
        return {}
    return meta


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

    is_in_library = (
        path_guard.is_library_path(safe_dir)
        and safe_dir.resolve() != path_guard.library_root.resolve()
    )
    same_fs = path_guard.same_filesystem(safe_dir, path_guard.library_root)

    guessed_title, guessed_narrator = _guess_title_narrator(safe_dir.name)
    # Reuse existing metadata.json / description.txt / .manifest.json if present in source folder
    existing_intro = ""
    existing_author = ""
    existing_year = ""
    existing_cover = ""
    existing_source = "local"
    existing_album_id = ""
    existing_scrape_files: List[str] = []

    manifest = load_manifest(safe_dir)
    if manifest:
        msrc = str(manifest.get("source") or "").strip()
        if msrc == "qq":
            msrc = "qqvip"
        if msrc in ("xima", "qqvip", "kw"):
            existing_source = msrc
        existing_album_id = str(manifest.get("album_id") or "").strip()

    metadata_warnings: List[str] = []
    meta_file = safe_dir / "metadata.json"
    if meta_file.is_file():
        existing_scrape_files.append(meta_file.name)
        meta = _read_preview_meta(meta_file, metadata_warnings)
        guessed_title = _preview_field(meta, "title", metadata_warnings) or guessed_title
        narrator = _preview_field(meta, "narrators", metadata_warnings, person=True)
        guessed_narrator = narrator or guessed_narrator
        existing_author = _preview_field(meta, "authors", metadata_warnings, person=True)
        existing_year = _preview_field(meta, "publishedYear", metadata_warnings)
        existing_intro = _preview_field(meta, "description", metadata_warnings)
    description = safe_dir / "description.txt"
    if description.is_file():
        existing_scrape_files.append(description.name)
        if not existing_intro:
            existing_intro = _read_preview_text(description, metadata_warnings) or ""
    for cname in _COVER_NAMES:
        if (safe_dir / cname).is_file():
            existing_cover = cname
            existing_scrape_files.append(cname)
            break
    has_existing_scrape = bool(existing_scrape_files)

    audio_paths: List[Path] = []
    for f in safe_dir.rglob("*"):
        if f.is_file() and not f.name.startswith(".") and not f.name.startswith("._"):
            if f.suffix.lower() in AUDIO_EXTS:
                audio_paths.append(f)

    audio_paths.sort(key=lambda p: _natural_sort_key(str(p.relative_to(safe_dir))))

    files: List[Dict[str, Any]] = []
    total_bytes = 0
    has_hardlinks = False
    for idx, fp in enumerate(audio_paths, start=1):
        rel = str(fp.relative_to(safe_dir))
        st = fp.stat()
        sz = st.st_size
        if st.st_nlink > 1:
            has_hardlinks = True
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
                "selected": True if is_in_library else (not skip_hint),
            }
        )

    if is_in_library:
        allowed_modes = ["inplace"]
        default_mode = "inplace"
    else:
        allowed_modes = []
        if same_fs:
            allowed_modes.append("hardlink")
        allowed_modes.append("move")
        allowed_modes.append("copy")
        default_mode = "hardlink" if same_fs else "copy"

    non_mp3_count = sum(1 for fp in audio_paths if fp.suffix.lower() != ".mp3")
    return {
        "source_rel": str(safe_dir.relative_to(path_guard.media_root)),
        "source_abs": str(safe_dir),
        "folder_name": safe_dir.name,
        "is_in_library": is_in_library,
        "has_hardlinks": has_hardlinks,
        "has_manifest": manifest is not None,
        "has_existing_scrape": has_existing_scrape,
        "existing_scrape_files": existing_scrape_files,
        "metadata_warnings": metadata_warnings,
        "existing_source": existing_source,
        "existing_album_id": existing_album_id,
        "non_mp3_count": non_mp3_count,
        "ffmpeg_available": bool(detect_ffmpeg()),
        "same_fs_as_library": same_fs,
        "allowed_modes": allowed_modes,
        "default_mode": default_mode,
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


def preflight_scrape_organize(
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
    source: str = "local",
    album_id: str = "",
    selected_files: List[Dict[str, Any]],
    target_folder_override: str = "",
    overwrite: bool = False,
    transcode_mp3: bool = False,
) -> Dict[str, Any]:
    """Validate scraper inputs, permissions, overwrite guard and disk space before execution."""
    mode = str(mode or "").strip().lower()
    if mode not in ("hardlink", "move", "copy", "inplace"):
        raise ValueError(f"不支持的整理模式：{mode}（仅支持 hardlink / move / copy / inplace）")

    if transcode_mp3 and mode == "hardlink":
        raise ValueError("硬链接模式不支持转码，请切换为「复制」或「移动」模式")

    clean_rel = str(source_rel or "").strip().lstrip("/")
    if not clean_rel:
        raise ValueError("源目录不能为空")
    src_dir = path_guard.assert_readable_media(path_guard.media_root / clean_rel)
    if not src_dir.is_dir():
        raise FileNotFoundError(f"源目录不存在：{clean_rel}")
    if src_dir.resolve() == path_guard.library_root.resolve():
        raise PathSecurityError("禁止将听书库根目录作为源目录")

    is_in_library = path_guard.is_library_path(src_dir)
    if mode == "inplace" and not is_in_library:
        raise PathSecurityError("仅听书目录内的书籍支持原地重新刮削")

    same_fs = path_guard.same_filesystem(src_dir, path_guard.library_root)
    if mode == "hardlink" and not same_fs:
        raise RuntimeError("源目录与正式听书库不在同一文件系统，无法创建硬链接，请改用「复制」或「移动」模式")

    if not selected_files:
        raise ValueError("请至少保留 1 个音频文件进行整理")

    folder_tmpl = str(settings.get("folder_template") or "{title} - {narrator}")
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

    resolved_items: List[Tuple[Path, str]] = []
    total_needed_bytes = 0
    for item in selected_files:
        f_rel = str(item.get("rel_path") or "").strip().lstrip("/")
        if not f_rel:
            continue
        fp = Path(os.path.realpath(str(src_dir / f_rel)))
        try:
            fp.relative_to(src_dir)
        except ValueError:
            raise PathSecurityError(f"非法文件路径（越出源目录）：{f_rel}")
        if not fp.is_file():
            raise FileNotFoundError(f"源文件不存在：{f_rel}")
        ep_title = str(item.get("title") or item.get("clean_title") or fp.stem).strip()
        resolved_items.append((fp, ep_title))
        total_needed_bytes += fp.stat().st_size

    if not resolved_items:
        raise ValueError("没有可处理的有效音频文件")

    if mode == "inplace":
        has_existing_meta = (
            (src_dir / "metadata.json").is_file()
            or (src_dir / "description.txt").is_file()
            or any((src_dir / c).is_file() for c in _COVER_NAMES)
        )
        if has_existing_meta and not overwrite:
            raise FileExistsError("本地已有刮削数据，请确认覆盖后再重新刮削")
        if dst_dir.resolve() != src_dir.resolve() and dst_dir.exists():
            raise FileExistsError(f"听书目录已存在其他同名文件夹，已阻止合并覆盖：{dst_dir.name}")
        src_str = str(src_dir)
        for t in db.list_tasks(limit=200):
            if t.get("status") in ("running", "reconciling", "probing") and str(t.get("output_dir") or "") == src_str:
                raise RuntimeError(f"目录「{src_dir.name}」有正在运行的下载任务，请先暂停后再刮削整理")
    else:
        if dst_dir.exists():
            if not overwrite:
                raise FileExistsError(f"听书目录已存在同名书籍（可能已有刮削数据）：{dst_dir.name}")
            if dst_dir.resolve() == src_dir.resolve():
                raise ValueError("源目录与目标目录相同，请使用原地重新刮削模式")
        if mode == "copy" or (mode == "move" and not same_fs) or transcode_mp3:
            free_bytes = shutil.disk_usage(str(path_guard.library_root)).free
            if free_bytes < total_needed_bytes * 1.05:
                raise RuntimeError("听书库所在磁盘剩余空间不足，已阻止执行")

    return {
        "mode": mode,
        "clean_rel": clean_rel,
        "src_dir": src_dir,
        "dst_dir": dst_dir,
        "same_fs": same_fs,
        "book_title": book_title,
        "narrator_clean": narrator_clean,
        "author_clean": author_clean,
        "year_clean": year_clean,
        "resolved_items": resolved_items,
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
    overwrite: bool = False,
    transcode_mp3: bool = False,
    transcode_fn: Optional[Callable[..., Any]] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Organize a local audiobook folder into library_root via hardlink, move, copy, or in-place re-scrape."""
    pre = preflight_scrape_organize(
        path_guard=path_guard,
        db=db,
        settings=settings,
        source_rel=source_rel,
        mode=mode,
        title=title,
        narrator=narrator,
        author=author,
        pub_year=pub_year,
        intro=intro,
        source=source,
        album_id=album_id,
        selected_files=selected_files,
        target_folder_override=target_folder_override,
        overwrite=overwrite,
        transcode_mp3=transcode_mp3,
    )
    mode = pre["mode"]
    clean_rel = pre["clean_rel"]
    src_dir: Path = pre["src_dir"]
    dst_dir: Path = pre["dst_dir"]
    same_fs: bool = pre["same_fs"]
    book_title: str = pre["book_title"]
    narrator_clean: str = pre["narrator_clean"]
    author_clean: str = pre["author_clean"]
    year_clean: str = pre["year_clean"]
    resolved_items: List[Tuple[Path, str]] = pre["resolved_items"]

    # Never embed ID3/MP4 tags in-place on hardlinked files — it would mutate source inode and break PT seeding!
    effective_embed = bool(embed_tags) and (mode != "hardlink")
    auto_clean = bool(settings.get("auto_clean_names", True))
    naming_tmpl = str(settings.get("naming_template") or "{index:04d} - {title}")
    max_kbps = int(settings.get("transcode_max_kbps") or 320)
    tc_fn = transcode_fn or process_audio_file

    if mode == "inplace":
        work_dir = src_dir
    else:
        if dst_dir.exists():
            shutil.rmtree(dst_dir)
        dst_dir.mkdir(parents=True, exist_ok=False)
        work_dir = dst_dir

    # Write cover.jpg (prefer cover_url; fallback to existing cover image)
    cover_dst = work_dir / "cover.jpg"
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
        if mode == "inplace" and cover_dst.is_file():
            cover_written = True
        else:
            for cname in _COVER_NAMES:
                cand = src_dir / cname
                if cand.is_file():
                    try:
                        if cand.resolve() != cover_dst.resolve():
                            shutil.copy2(cand, cover_dst)
                        cover_written = True
                        break
                    except OSError:
                        pass

    # Write description.txt & ABS metadata.json
    intro_clean = str(intro or "").strip()
    if intro_clean:
        (work_dir / "description.txt").write_text(intro_clean + "\n", encoding="utf-8")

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
    (work_dir / "metadata.json").write_text(json.dumps(abs_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Transfer or in-place rename audio files sequentially with rendered naming template
    processed = 0
    tagged = 0
    transcoded_count = 0
    transcode_warning = ""
    hardlink_tags_skipped = False
    total_cnt = len(resolved_items)
    used_names: set = set()
    planned: List[Tuple[Path, str, str, int]] = []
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
        while cand_name in used_names or (mode != "inplace" and (work_dir / cand_name).exists()):
            cand_name = f"{base}_{suffix_n}{ext}"
            suffix_n += 1
        used_names.add(cand_name)
        planned.append((src_fp, cand_name, ep_display or base, idx))

    if mode == "inplace":
        # Two-pass rename inside work_dir prevents swap/overlap collisions
        staged_renames: List[Tuple[Path, Path, str, str, int]] = []
        old_to_new: Dict[str, str] = {}
        for src_fp, cand_name, ep_display, idx in planned:
            final_fp = work_dir / cand_name
            if src_fp.resolve() == final_fp.resolve():
                staged_renames.append((src_fp, final_fp, ep_display, src_fp.name, idx))
            else:
                tmp_fp = src_fp.parent / f".__ah_reorg_{idx}_{src_fp.name}"
                os.rename(str(src_fp), str(tmp_fp))
                staged_renames.append((tmp_fp, final_fp, ep_display, src_fp.name, idx))
        for cur_fp, final_fp, ep_display, old_name, idx in staged_renames:
            if cur_fp.resolve() != final_fp.resolve():
                if final_fp.exists():
                    # Avoid clobbering an unselected file that happens to share the name
                    stem = final_fp.stem
                    ext = final_fp.suffix
                    k = 2
                    while (work_dir / f"{stem}_{k}{ext}").exists():
                        k += 1
                    final_fp = work_dir / f"{stem}_{k}{ext}"
                os.rename(str(cur_fp), str(final_fp))
            if transcode_mp3 and final_fp.suffix.lower() != ".mp3":
                tc_res = tc_fn(str(final_fp), max_kbps=max_kbps, enable_transcode=True)
                final_fp = Path(tc_res.final_path)
                if tc_res.transcoded:
                    transcoded_count += 1
                if tc_res.warning and not transcode_warning:
                    transcode_warning = tc_res.warning
            old_to_new[old_name] = final_fp.name
            processed += 1
            if effective_embed and sniff_ext(str(final_fp)) is not None:
                # Never mutate inode of hardlinked PT seed files!
                if final_fp.stat().st_nlink > 1:
                    hardlink_tags_skipped = True
                else:
                    ok_tag = embed_audio_metadata(
                        str(final_fp),
                        title=ep_display,
                        album=book_title,
                        artist=narrator_clean,
                        album_artist=narrator_clean,
                        track=f"{idx}/{total_cnt}",
                        date=year_clean,
                        cover_path=str(cover_dst) if cover_dst.is_file() else None,
                    )
                    if ok_tag:
                        tagged += 1
            if progress_cb:
                progress_cb(processed, total_cnt, final_fp.name)

        # Keep .manifest.json filenames in sync if present
        manifest = load_manifest(work_dir)
        if manifest:
            manifest["title"] = book_title
            for ep in manifest.get("episodes") or []:
                old_fn = str(ep.get("file") or "")
                if old_fn in old_to_new:
                    ep["file"] = old_to_new[old_fn]
            save_manifest(work_dir, manifest)

        # Rename book folder if rendered target name changed
        final_dir = work_dir
        if dst_dir.resolve() != work_dir.resolve():
            os.rename(str(work_dir), str(dst_dir))
            final_dir = dst_dir
            for t in db.list_tasks(limit=200):
                if str(t.get("output_dir") or "") == str(work_dir):
                    db.update_task(t["id"], output_dir=str(final_dir))
    else:
        for src_fp, cand_name, ep_display, idx in planned:
            dst_fp = work_dir / cand_name
            if mode == "hardlink":
                os.link(str(src_fp), str(dst_fp))
            elif mode == "move":
                if same_fs:
                    os.rename(str(src_fp), str(dst_fp))
                else:
                    shutil.move(str(src_fp), str(dst_fp))
            else:
                shutil.copy2(str(src_fp), str(dst_fp))

            if transcode_mp3 and dst_fp.suffix.lower() != ".mp3":
                tc_res = tc_fn(str(dst_fp), max_kbps=max_kbps, enable_transcode=True)
                dst_fp = Path(tc_res.final_path)
                if tc_res.transcoded:
                    transcoded_count += 1
                if tc_res.warning and not transcode_warning:
                    transcode_warning = tc_res.warning

            processed += 1
            if effective_embed and sniff_ext(str(dst_fp)) is not None:
                ok_tag = embed_audio_metadata(
                    str(dst_fp),
                    title=ep_display,
                    album=book_title,
                    artist=narrator_clean,
                    album_artist=narrator_clean,
                    track=f"{idx}/{total_cnt}",
                    date=year_clean,
                    cover_path=str(cover_dst) if cover_dst.is_file() else None,
                )
                if ok_tag:
                    tagged += 1
            if progress_cb:
                progress_cb(processed, total_cnt, dst_fp.name)
        final_dir = work_dir

    # Register/update in books table preserving existing subscription & ABS linkage
    existing_bk = db.get_book_by_dir(str(src_dir)) or db.get_book_by_dir(str(final_dir))
    if not existing_bk and source in ("xima", "qqvip", "kw") and album_id:
        existing_bk = db.get_book_by_source_album(source, str(album_id))
    eff_source = source if source in ("xima", "qqvip", "kw") else (
        existing_bk["source"] if existing_bk else "local"
    )
    eff_album_id = str(album_id or "") or (str(existing_bk.get("album_id") or "") if existing_bk else "")
    has_mf = load_manifest(final_dir) is not None
    book = db.upsert_book(
        book_id=existing_bk["id"] if existing_bk else None,
        title=book_title,
        narrator=narrator_clean,
        source=eff_source,
        album_id=eff_album_id,
        library_dir=str(final_dir),
        manifest_linked=has_mf,
        skip_indices=(existing_bk.get("skip_indices") if existing_bk else []),
        naming_template=naming_tmpl,
        is_subscribed=bool(existing_bk.get("is_subscribed")) if existing_bk else False,
    )
    book = db.update_book(book["id"], last_ep_count=processed)

    logger.info(
        "[scraper] organized '%s' -> '%s' mode=%s files=%d tagged=%d overwrite=%s",
        clean_rel,
        final_dir.name,
        mode,
        processed,
        tagged,
        overwrite,
    )
    return {
        "ok": True,
        "mode": mode,
        "source_rel": clean_rel,
        "target_dir": str(final_dir),
        "target_folder": final_dir.name,
        "processed_count": processed,
        "tagged_count": tagged,
        "transcoded_count": transcoded_count,
        "transcode_warning": transcode_warning,
        "tags_skipped_for_hardlink": (bool(embed_tags) and mode == "hardlink") or hardlink_tags_skipped,
        "cover_written": cover_written,
        "book": book,
    }
