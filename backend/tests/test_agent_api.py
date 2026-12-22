from __future__ import annotations

import time
from pathlib import Path
from typing import List, Tuple

from fastapi.testclient import TestClient

from app.adapters.base import AccountHealth, AlbumSummary, ProbeResult, SourceAdapter, TrackDownloadInfo, TrackInfo
from app.engine.manifest import init_manifest, save_manifest
from app.engine.transcode import TranscodeResult
from app.main import AppContainer, create_app


class FakeAgentAdapter(SourceAdapter):
    def __init__(self, name: str, dur: float = 600.0, alert: int = 0, probe_rate: float = 1.0) -> None:
        self.name = name
        self.display_name = name
        self.dur = dur
        self.alert = alert
        self.probe_rate = probe_rate

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        return [AlbumSummary(id="AG1", source=self.name, title=keyword, narrator="演播甲", episode_count=3)]

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        return (
            "Agent测试书",
            [
                TrackInfo(id=f"{self.name}_1", index=1, title="片花", duration_sec=45.0, action_alert=self.alert),
                TrackInfo(id=f"{self.name}_2", index=2, title="第1集 正文", duration_sec=self.dur, action_alert=self.alert),
                TrackInfo(id=f"{self.name}_3", index=3, title="第2集 正文", duration_sec=self.dur, action_alert=self.alert),
            ],
        )

    def probe(self, album_id: str, sample_n: int = 20) -> ProbeResult:
        xm = self.alert == 50
        return ProbeResult(
            self.name,
            album_id,
            3,
            int(3 * self.probe_rate),
            self.probe_rate,
            "喜马拉雅独占" if xm else "可取",
            ximalaya_exclusive_suspected=xm,
        )

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        return TrackDownloadInfo(url=f"https://example/{track_id}.mp3", media_type="mp3", size=8192, duration_sec=self.dur)

    def account_status(self) -> AccountHealth:
        return AccountHealth(self.name, "ok", "ok")


def test_bearer_auth_and_api_key_rotation(tmp_env):
    cfg, _, _, _ = tmp_env
    old_key = cfg.get_secrets()["auth"]["api_key"]
    container = AppContainer(
        config=cfg,
        adapters={"xima": FakeAgentAdapter("xima"), "qqvip": FakeAgentAdapter("qqvip"), "kw": FakeAgentAdapter("kw")},
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"a" * 8192), 8192)[1],
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=8192, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    app = create_app(container)
    with TestClient(app) as client:
        assert client.get("/api/agent/overview", headers={"Authorization": f"Bearer {old_key}"}).status_code == 200
        assert client.get("/api/agent/capabilities", headers={"X-API-Key": old_key}).status_code == 200

        rot = client.post("/api/auth/api-key/rotate", headers={"Authorization": f"Bearer {old_key}"})
        assert rot.status_code == 200
        new_key = rot.json()["api_key"]
        assert new_key != old_key

        # Old key immediately revoked; new key works
        assert client.get("/api/agent/overview", headers={"Authorization": f"Bearer {old_key}"}).status_code == 401
        assert client.get("/api/agent/overview", headers={"Authorization": f"Bearer {new_key}"}).status_code == 200


def test_agent_library_and_quick_order_flows(tmp_env):
    cfg, _, pg, _ = tmp_env
    api_key = cfg.get_secrets()["auth"]["api_key"]

    # Seed two library folders: one with manifest, one without
    b1 = pg.library_root / "灵境行者 - 头陀渊"
    b1.mkdir(parents=True)
    (b1 / "0001_第1集.mp3").write_bytes(b"x" * 5000)
    save_manifest(b1, init_manifest("qqvip", "001A8NQL0VqmWQ", "灵境行者", [{"id": "1", "index": 1, "title": "第1集"}]))

    b2 = pg.library_root / "老书无清单 - 某演播"
    b2.mkdir(parents=True)
    (b2 / "0001 - 第1集.mp3").write_bytes(b"y" * 6000)

    container = AppContainer(
        config=cfg,
        adapters={
            "xima": FakeAgentAdapter("xima", dur=600.0),
            "qqvip": FakeAgentAdapter("qqvip", dur=600.0, alert=50, probe_rate=0.0),
            "kw": FakeAgentAdapter("kw", dur=60.0),  # preview!
        },
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"b" * 8192), 8192)[1],
        transcode_fn=lambda src, **kw: TranscodeResult(
            final_path=src,
            file_size=8192,
            duration_sec=(60.0 if "kw_" in url_or_src(src) else 600.0),
            transcoded=False,
        ),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )

    def _tr(src, **kw):
        dur = 60.0 if "kw" in str(src) else 600.0
        return TranscodeResult(final_path=src, file_size=8192, duration_sec=dur, transcoded=False)

    container.runner.transcode_fn = _tr
    # Override kw trial duration directly via adapter tracks (trial uses adapter dur when transcode returns None)
    container.runner.transcode_fn = lambda src, **kw: TranscodeResult(
        final_path=src, file_size=8192, duration_sec=None, transcoded=False
    )

    app = create_app(container)
    headers = {"Authorization": f"Bearer {api_key}"}
    with TestClient(app) as client:
        # 1) Read-only library scan
        lib = client.get("/api/agent/library", headers=headers)
        assert lib.status_code == 200
        lj = lib.json()
        assert lj["book_count"] == 2
        assert lj["manifest_count"] == 1

        # 2) dry_run returns candidates and probe info without creating task
        dr = client.post(
            "/api/agent/quick-order",
            headers=headers,
            json={"source": "xima", "album_id": "AG1", "title": "新书", "dry_run": True},
        )
        assert dr.status_code == 200
        assert dr.json()["status"] == "dry_run"
        assert len(dr.json()["skip_candidates"]) >= 1
        assert client.get("/api/tasks", headers=headers).json()["tasks"] == []

        # 3) blocked_by_probe on Ximalaya-exclusive QQ album
        bp = client.post(
            "/api/agent/quick-order",
            headers=headers,
            json={"source": "qqvip", "album_id": "XM_EXCL", "dry_run": False},
        )
        assert bp.status_code == 200
        assert bp.json()["status"] == "blocked_by_probe"

        # 4) blocked_by_trial on short preview kw album
        bt = client.post(
            "/api/agent/quick-order",
            headers=headers,
            json={"source": "kw", "album_id": "KW_PREV", "dry_run": False},
        )
        assert bt.status_code == 200
        assert bt.json()["status"] == "blocked_by_trial"

        # 5) normal xima album passes trial and completes with explicit skip=[1]
        ok = client.post(
            "/api/agent/quick-order",
            headers=headers,
            json={"source": "xima", "album_id": "AG_OK", "title": "新书", "skip": [1], "dry_run": False},
        )
        assert ok.status_code == 200
        oj = ok.json()
        assert oj["status"] == "queued"
        tid = oj["task_id"]

        for _ in range(50):
            t = client.get(f"/api/tasks/{tid}", headers=headers).json()
            if t["status"] in ("done", "partial", "failed"):
                break
            time.sleep(0.05)
        assert t["status"] == "done"
        assert t["done_episodes"] == 2
        assert t["total_episodes"] == 2


def url_or_src(s: str) -> str:
    return str(s)
