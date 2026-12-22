from __future__ import annotations

from typing import Any, Dict, List

from app.adapters.qqvip import QqvipAdapter


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_qqvip_plan_and_batch_cache_under_fake_clock(tmp_env):
    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"qqvip": {"musicid": "123456", "musickey": "valid_key_123456", "loginType": "1"}})
    clock = FakeClock()
    requested_batches: List[List[str]] = []

    def fake_musicu(body: Dict[str, Any]) -> Dict[str, Any]:
        if "AlbumSongList" in body:
            songs = []
            for i in range(1, 121):
                songs.append(
                    {
                        "songInfo": {
                            "mid": f"mid_{i:04d}",
                            "index_album": i,
                            "name": f"第{i}集",
                            "interval": 400,
                            "pay": {"pay_play": 0},
                            "action": {"alert": 0, "msgid": 0},
                            "file": {"size_128mp3": 64000, "size_320mp3": 0},
                            "album": {"name": "长书测试"},
                        }
                    }
                )
            return {"AlbumSongList": {"data": {"songList": songs, "totalNum": 120}}}
        if "music.vkey.GetVkey.UrlGetVkey" in body:
            mids = body["music.vkey.GetVkey.UrlGetVkey"]["param"]["songmid"]
            requested_batches.append(list(mids))
            return {
                "music.vkey.GetVkey.UrlGetVkey": {
                    "code": 0,
                    "data": {
                        "sip": ["https://cdn.example/"],
                        "midurlinfo": [{"songmid": m, "purl": f"{m}.mp3?t={int(clock.t)}"} for m in mids],
                    },
                }
            }
        raise AssertionError(f"unexpected body: {body}")

    adapter = QqvipAdapter(cfg, clock=clock, musicu_fn=fake_musicu)
    title, eps = adapter.episodes("ALB_LONG")
    assert title == "长书测试"
    assert len(eps) == 120

    # Round 1: tracks 1..120, simulate slow long run past LINK_TTL (1800s)
    pending = [e.id for e in eps]
    adapter.plan(pending)
    for idx, mid in enumerate(pending):
        info = adapter.track_url(mid)
        assert mid in info.url
        # Advance 30s per track -> 120 * 30s = 3600s > 1800s TTL!
        clock.advance(30.0)
        # Re-plan at track 40 (old completed tracks MUST be evicted!)
        if idx == 39:
            adapter.plan(pending[40:])

    # No batch should contain already-completed tracks (mid_0001..mid_0040) after re-plan at idx 39!
    assert len(requested_batches) >= 3
    for b in requested_batches[1:]:
        assert "mid_0001" not in b
        assert "mid_0040" not in b
    assert all(len(b) <= adapter.LINK_BATCH for b in requested_batches)

    # Simulate 3 consecutive failures forcing single-track refresh
    refreshed_before = len(requested_batches)
    info_forced = adapter.track_url("mid_0120", force_refresh=True)
    assert "mid_0120" in info_forced.url
    assert len(requested_batches) == refreshed_before + 1
    assert requested_batches[-1] == ["mid_0120"]


def test_qqvip_probe_detects_ximalaya_exclusive(tmp_env):
    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"qqvip": {"musicid": "123456", "musickey": "valid_key_123456", "loginType": "1"}})

    def fake_musicu(body: Dict[str, Any]) -> Dict[str, Any]:
        if "AlbumSongList" in body:
            songs = [
                {
                    "songInfo": {
                        "mid": f"xm_{i:02d}",
                        "index_album": i,
                        "name": f"第{i}集",
                        "interval": 360,
                        "pay": {"pay_play": 0},
                        "action": {"alert": 50, "msgid": 34},
                        "file": {"size_128mp3": 50000},
                        "album": {"name": "独占测试"},
                    }
                }
                for i in range(1, 21)
            ]
            return {"AlbumSongList": {"data": {"songList": songs, "totalNum": 20}}}
        mids = body["music.vkey.GetVkey.UrlGetVkey"]["param"]["songmid"]
        return {
            "music.vkey.GetVkey.UrlGetVkey": {
                "code": 0,
                "data": {
                    "sip": ["https://cdn.example/"],
                    "midurlinfo": [{"songmid": m, "purl": "", "result": 104003} for m in mids],
                },
            }
        }

    adapter = QqvipAdapter(cfg, musicu_fn=fake_musicu)
    res = adapter.probe("XM_EXCL", sample_n=20)
    assert res.ximalaya_exclusive_suspected is True
    assert res.ok_count == 0
    assert "喜马拉雅" in res.verdict
