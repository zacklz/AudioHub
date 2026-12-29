from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import Callable, Optional

from app.adapters.legacy_audioget import audioget as legacy


@dataclass
class TranscodeResult:
    final_path: str
    file_size: int
    duration_sec: Optional[float]
    transcoded: bool
    ffmpeg_missing: bool = False
    target_kbps: Optional[int] = None
    warning: str = ""


def detect_ffmpeg() -> Optional[str]:
    return legacy.find_ffmpeg()


def sniff_ext(path: str) -> Optional[str]:
    return legacy.sniff_ext(path)


def probe_duration(path: str) -> Optional[float]:
    return legacy.probe_duration(path)


def compute_target_kbps(
    source_kbps: Optional[int],
    file_size: int,
    duration_sec: Optional[float],
    max_kbps: int = 320,
) -> int:
    """Adaptive bitrate policy (PRD §5.5): never hard-press to 64k!
    - source >= max_kbps -> cap at max_kbps (default 320)
    - source < max_kbps -> preserve source bitrate (only change container/codec)
    """
    kbps = source_kbps
    if not kbps and duration_sec and duration_sec > 0 and file_size > 0:
        kbps = max(8, round(file_size * 8 / duration_sec / 1000))
    if kbps:
        return min(int(kbps), int(max_kbps))
    return int(max_kbps)


def process_audio_file(
    src_path: str,
    *,
    source_bit_hint: str = "",
    max_kbps: int = 320,
    enable_transcode: bool = True,
    ffmpeg_finder: Callable[[], Optional[str]] = detect_ffmpeg,
    duration_prober: Callable[[str], Optional[float]] = probe_duration,
    transcode_runner: Optional[Callable[[str, str, int], bool]] = None,
) -> TranscodeResult:
    """Sniff true container extension, adaptively transcode non-MP3 to MP3, delete FLAC intermediate."""
    path = src_path
    sniffed = sniff_ext(path)
    if sniffed and sniffed != os.path.splitext(path)[1].lower():
        renamed = os.path.splitext(path)[0] + sniffed
        os.replace(path, renamed)
        path = renamed

    ext = os.path.splitext(path)[1].lower()
    size = os.path.getsize(path)
    if not enable_transcode or ext == ".mp3":
        dur = duration_prober(path)
        return TranscodeResult(
            final_path=path,
            file_size=size,
            duration_sec=dur,
            transcoded=False,
        )

    ffmpeg_bin = ffmpeg_finder()
    if not ffmpeg_bin:
        # Must NOT silently skip (PRD §5.5)
        return TranscodeResult(
            final_path=path,
            file_size=size,
            duration_sec=None,
            transcoded=False,
            ffmpeg_missing=True,
            warning="未检测到 ffmpeg，已降级保留原始音频格式（请安装 ffmpeg 后自动启用转码）",
        )

    bit_int: Optional[int] = None
    try:
        bit_int = int(str(source_bit_hint).strip()) or None
    except (TypeError, ValueError):
        bit_int = None

    dur0 = duration_prober(path) if not bit_int else None
    target_kbps = compute_target_kbps(bit_int, size, dur0, max_kbps=max_kbps)
    dst = os.path.splitext(path)[0] + ".mp3"

    if transcode_runner is not None:
        ok = transcode_runner(path, dst, target_kbps)
    else:
        r = subprocess.run(
            [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-i", path, "-vn", "-codec:a", "libmp3lame", "-b:a", f"{target_kbps}k", dst],
            capture_output=True,
        )
        ok = r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0

    if ok and os.path.exists(dst) and os.path.getsize(dst) > 0:
        if os.path.exists(path) and path != dst:
            os.remove(path)  # Remove lossless/intermediate file immediately
        final_size = os.path.getsize(dst)
        final_dur = duration_prober(dst)
        return TranscodeResult(
            final_path=dst,
            file_size=final_size,
            duration_sec=final_dur,
            transcoded=True,
            target_kbps=target_kbps,
        )

    if os.path.exists(dst) and dst != path:
        os.remove(dst)
    return TranscodeResult(
        final_path=path,
        file_size=size,
        duration_sec=dur0,
        transcoded=False,
        warning=f"ffmpeg 转码失败，已保留原格式 {ext}",
    )
