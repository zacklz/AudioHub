from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

from app.adapters.base import AccountHealth, AlbumSummary, ProbeResult, SourceAdapter, TrackDownloadInfo, TrackInfo
from app.engine.transcode import compute_target_kbps, process_audio_file
from app.engine.trial import evaluate_trial_durations, run_trial_download


class PreviewKwAdapter(SourceAdapter):
    name = "kw"
    display_name = "酷我"

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        return []

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        return (
            "试听版",
            [TrackInfo(id=f"k{i}", index=i, title=f"第{i}集", duration_sec=60.0) for i in range(1, 5)],
        )

    def probe(self, album_id: str, sample_n: int = 10) -> ProbeResult:
        return ProbeResult("kw", album_id, 3, 3, 1.0, "preview", suspected_preview=True)

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        return TrackDownloadInfo(url=f"https://example/{track_id}.mp3", media_type="mp3", size=4096, duration_sec=60.0)

    def account_status(self) -> AccountHealth:
        return AccountHealth("kw", "anonymous_ok")


def test_trial_runs_isolated_and_blocks_preview_version(tmp_env):
    cfg, _, pg, _ = tmp_env
    trial_dir = cfg.trials_dir / "t-preview"
    res = run_trial_download(
        adapter=PreviewKwAdapter(),
        album_id="16150041",
        trial_dir=trial_dir,
        sample_count=3,
        min_duration_sec=180,
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"a" * 4096), 4096)[1],
        transcode_fn=lambda src, **kw: type("R", (), {"final_path": src, "file_size": 4096, "duration_sec": 60.0, "ffmpeg_missing": False})(),
    )
    assert res["passed"] is False
    assert "疑似试听" in res["blocked_reason"]
    # Must NEVER write .manifest.json to formal staging directory
    assert list(pg.staging_root.rglob(".manifest.json")) == []
    assert not (trial_dir / ".manifest.json").exists()


def test_evaluate_trial_durations_pass_and_block():
    ok = evaluate_trial_durations([600.0, 720.0, 540.0], min_duration_sec=180)
    assert ok["passed"] is True
    bad = evaluate_trial_durations([45.0, 60.0, 600.0], min_duration_sec=180)
    assert bad["passed"] is False


def test_adaptive_bitrate_policy():
    # Source >= 320k -> cap at 320k
    assert compute_target_kbps(1411, 10_000_000, 60.0, max_kbps=320) == 320
    # Source < 320k -> keep source bitrate (never hard-press to 64k!)
    assert compute_target_kbps(128, 1_000_000, 60.0, max_kbps=320) == 128
    assert compute_target_kbps(None, 960_000, 60.0, max_kbps=320) == 128


def test_transcode_missing_ffmpeg_warns_explicitly(tmp_path: Path):
    flac = tmp_path / "0001_test.flac"
    flac.write_bytes(b"fLaC" + b"\x00" * 5000)
    res = process_audio_file(
        str(flac),
        max_kbps=320,
        enable_transcode=True,
        ffmpeg_finder=lambda: None,
        duration_prober=lambda p: 300.0,
    )
    assert res.ffmpeg_missing is True
    assert "ffmpeg" in res.warning
    assert res.transcoded is False
