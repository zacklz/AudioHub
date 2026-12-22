from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app.adapters.base import SourceAdapter, TrackDownloadInfo
from app.adapters.legacy_audioget import audioget as legacy
from app.engine.transcode import process_audio_file


def default_download_fn(url: str, dest: str, timeout: int = 60) -> int:
    return legacy.download_to_file(url, dest, timeout=timeout)


def evaluate_trial_durations(
    durations: List[Optional[float]],
    min_duration_sec: int = 180,
) -> Dict[str, Any]:
    """Judge whether sampled tracks look like preview/cut versions (PRD §5.4)."""
    valid = [d for d in durations if d is not None]
    if not valid:
        return {
            "passed": False,
            "short_count": 0,
            "total_measured": 0,
            "avg_duration_sec": None,
            "blocked_reason": "未能探测到试水音轨时长（请检查 ffprobe 或音频完整性）",
        }
    short_count = sum(1 for d in valid if d < min_duration_sec)
    avg_dur = sum(valid) / len(valid)
    blocked = (short_count * 2 >= len(valid)) or (avg_dur < min_duration_sec)
    if blocked:
        return {
            "passed": False,
            "short_count": short_count,
            "total_measured": len(valid),
            "avg_duration_sec": round(avg_dur, 2),
            "blocked_reason": f"疑似试听/切割版（{short_count}/{len(valid)} 集时长 <{min_duration_sec}s，均值 {avg_dur:.1f}s），已阻断正式批量下载，建议换源",
        }
    return {
        "passed": True,
        "short_count": short_count,
        "total_measured": len(valid),
        "avg_duration_sec": round(avg_dur, 2),
        "blocked_reason": "",
    }


def run_trial_download(
    *,
    adapter: SourceAdapter,
    album_id: str,
    trial_dir: Path,
    sample_indices: Optional[List[int]] = None,
    sample_count: int = 3,
    min_duration_sec: int = 180,
    max_kbps: int = 320,
    download_fn: Callable[[str, str], int] = default_download_fn,
    transcode_fn: Callable[..., Any] = process_audio_file,
    cleanup: bool = True,
) -> Dict[str, Any]:
    """Execute isolated trial download into trial_dir (NEVER touches formal staging or manifest; cleans temp files)."""
    trial_dir.mkdir(parents=True, exist_ok=True)
    try:
        title, eps = adapter.episodes(album_id)
        if not eps:
            return {
                "album_title": title,
                "passed": False,
                "blocked_reason": "专辑无可用曲目",
                "episodes": [],
            }

        if sample_indices:
            want = set(int(i) for i in sample_indices)
            chosen = [e for e in eps if e.index in want]
        else:
            n = min(max(1, sample_count), len(eps))
            if n == len(eps):
                chosen = eps
            else:
                step = (len(eps) - 1) / float(n - 1) if n > 1 else 0.0
                idxs = sorted({min(len(eps) - 1, round(i * step)) for i in range(n)})
                chosen = [eps[i] for i in idxs]

        plan_fn = getattr(adapter, "plan", None)
        if plan_fn:
            plan_fn([e.id for e in chosen])

        results: List[Dict[str, Any]] = []
        durations: List[Optional[float]] = []
        ffmpeg_missing = False
        for ep in chosen:
            row: Dict[str, Any] = {
                "id": ep.id,
                "index": ep.index,
                "title": ep.title,
                "is_paid": ep.is_paid,
                "done": False,
                "size": 0,
                "duration": None,
                "file": None,
                "error": None,
            }
            try:
                info: TrackDownloadInfo = adapter.track_url(ep.id)
                ext = legacy.EXT_BY_TYPE.get(info.media_type, "." + (info.media_type or "bin"))
                dest = str(trial_dir / f"{ep.index:04d}_{legacy.safe_name(ep.title)}{ext}")
                got = download_fn(info.url, dest)
                if got < 1024:
                    if os.path.exists(dest):
                        os.remove(dest)
                    raise RuntimeError(f"文件过小({got}B)")
                adapter.verify_file(dest, info)
                tr = transcode_fn(
                    dest,
                    source_bit_hint=info.bit,
                    max_kbps=max_kbps,
                    enable_transcode=True,
                )
                if tr.ffmpeg_missing:
                    ffmpeg_missing = True
                dur = tr.duration_sec if tr.duration_sec is not None else info.duration_sec
                if dur is None and ep.duration_sec is not None:
                    dur = ep.duration_sec
                durations.append(dur)
                row.update(
                    done=True,
                    size=tr.file_size,
                    duration=dur,
                    file=os.path.basename(tr.final_path),
                    short_warn=bool(dur is not None and dur < min_duration_sec),
                )
            except Exception as ex:
                row["error"] = str(ex)
            results.append(row)

        verdict = evaluate_trial_durations(durations, min_duration_sec=min_duration_sec)
        verdict.update(
            {
                "album_title": title,
                "episodes": results,
                "ffmpeg_missing": ffmpeg_missing,
            }
        )
        return verdict
    finally:
        if cleanup and trial_dir.exists():
            shutil.rmtree(trial_dir, ignore_errors=True)
