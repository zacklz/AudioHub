from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from app.adapters.base import SourceAdapter
from app.engine.naming import clean_book_title, extract_author_hint
from app.engine.transcode import detect_ffmpeg

logger = logging.getLogger("audiohub.metadata")

_SOURCE_PUBLISHER = {
    "xima": "喜马拉雅",
    "qqvip": "QQ音乐",
    "kw": "酷我音乐",
}


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def fetch_and_write_book_metadata(
    *,
    adapter: Optional[SourceAdapter],
    source: str,
    album_id: str,
    output_dir: Path,
    book_title: str,
    narrator: str = "",
    raw_title: str = "",
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Fetch album detail best-effort and write cover.jpg, description.txt, and ABS metadata.json."""
    output_dir.mkdir(parents=True, exist_ok=True)
    detail: Dict[str, Any] = {}
    detail_fn = getattr(adapter, "album_detail", None) if adapter else None
    if callable(detail_fn):
        try:
            detail = detail_fn(album_id) or {}
        except Exception as ex:
            logger.debug("album_detail failed for %s:%s: %s", source, album_id, ex)

    cover_url = str(detail.get("cover_url") or "").strip()
    intro = str(detail.get("intro") or "").strip()
    pub_date = str(detail.get("publish_date") or "").strip()[:10]
    pub_year = pub_date[:4] if len(pub_date) >= 4 and pub_date[:4].isdigit() else None
    tags_raw = detail.get("tags") or []
    tags: List[str] = [str(t).strip() for t in tags_raw if str(t).strip()]

    effective_narrator = str(narrator or detail.get("narrator") or "").strip()
    effective_title = str(book_title or clean_book_title(detail.get("title") or "") or album_id).strip()
    author = extract_author_hint(raw_title or str(detail.get("title") or ""), intro)

    cover_path = output_dir / "cover.jpg"
    if cover_url and (overwrite or not cover_path.exists() or cover_path.stat().st_size == 0):
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                resp = client.get(cover_url, headers={"User-Agent": "Mozilla/5.0"})
                if resp.status_code == 200 and len(resp.content) > 512:
                    tmp_cov = output_dir / "cover.jpg.tmp"
                    tmp_cov.write_bytes(resp.content)
                    os.replace(tmp_cov, cover_path)
        except Exception as ex:
            logger.debug("cover download failed (%s): %s", cover_url, ex)

    desc_path = output_dir / "description.txt"
    if intro and (overwrite or not desc_path.exists() or desc_path.stat().st_size == 0):
        _atomic_write_text(desc_path, intro + "\n")

    meta_path = output_dir / "metadata.json"
    if overwrite or not meta_path.exists():
        abs_meta: Dict[str, Any] = {
            "tags": tags,
            "title": effective_title,
            "subtitle": f"{effective_narrator}演播" if effective_narrator and not effective_narrator.endswith("演播") else effective_narrator,
            "authors": [author] if author else [],
            "narrators": [effective_narrator] if effective_narrator else [],
            "series": [],
            "genres": ["有声图书"],
            "publishedYear": pub_year,
            "publishedDate": pub_date or None,
            "publisher": _SOURCE_PUBLISHER.get(source, source),
            "description": intro or None,
            "isbn": None,
            "asin": None,
            "language": "中文",
            "explicit": False,
            "abridged": False,
        }
        _atomic_write_text(meta_path, json.dumps(abs_meta, ensure_ascii=False, indent=2) + "\n")

    return {
        "title": effective_title,
        "narrator": effective_narrator,
        "author": author,
        "pub_year": pub_year or "",
        "cover_path": str(cover_path) if cover_path.is_file() else "",
        "description": intro,
    }


def embed_audio_metadata(
    audio_path: str,
    *,
    title: str,
    album: str,
    artist: str = "",
    album_artist: str = "",
    track: str = "",
    date: str = "",
    cover_path: Optional[str] = None,
    ffmpeg_bin: Optional[str] = None,
) -> bool:
    """Losslessly embed ID3/MP4 tags and optional cover art via ffmpeg (-c copy)."""
    src = Path(audio_path)
    if not src.is_file():
        return False
    ext = src.suffix.lower()
    if ext not in (".mp3", ".m4a", ".flac", ".ogg"):
        return False
    ff = ffmpeg_bin or detect_ffmpeg()
    if not ff:
        return False

    meta_args: List[str] = ["-metadata", f"title={title}", "-metadata", f"album={album}", "-metadata", "genre=Audiobook"]
    if artist:
        meta_args += ["-metadata", f"artist={artist}"]
    if album_artist or artist:
        meta_args += ["-metadata", f"album_artist={album_artist or artist}"]
    if track:
        meta_args += ["-metadata", f"track={track}"]
    if date:
        meta_args += ["-metadata", f"date={date}"]

    has_cover = bool(cover_path and Path(cover_path).is_file()) and ext in (".mp3", ".m4a")
    tmp = src.with_name(f".{src.stem}.tagtmp{ext}")

    def _run(with_cover: bool) -> bool:
        cmd: List[str] = [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src)]
        if with_cover and cover_path:
            cmd += ["-i", str(cover_path), "-map", "0:a", "-map", "1:v", "-c:a", "copy", "-c:v", "copy"]
            cmd += ["-disposition:v:0", "attached_pic"]
            if ext == ".mp3":
                cmd += ["-id3v2_version", "3", "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"]
        else:
            cmd += ["-map", "0:a", "-c:a", "copy"]
            if ext == ".mp3":
                cmd += ["-id3v2_version", "3"]
        cmd += meta_args + [str(tmp)]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=30)
            return r.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0
        except Exception:
            return False

    ok = False
    if has_cover:
        ok = _run(True)
    if not ok:
        tmp.unlink(missing_ok=True)
        ok = _run(False)

    if ok and tmp.is_file() and tmp.stat().st_size > 0:
        os.replace(tmp, src)
        return True
    tmp.unlink(missing_ok=True)
    return False
