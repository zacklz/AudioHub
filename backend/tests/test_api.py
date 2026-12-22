from __future__ import annotations

import os
import time
from pathlib import Path
from typing import List, Tuple

from fastapi.testclient import TestClient

from app.adapters.base import AccountHealth, AlbumSummary, ProbeResult, SourceAdapter, TrackDownloadInfo, TrackInfo
from app.engine.transcode import TranscodeResult
from app.main import AppContainer, create_app


class MockSourceAdapter(SourceAdapter):
    def __init__(self, name: str, dur: float = 600.0) -> None:
        self.name = name
        self.display_name = name
        self.dur = dur

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        return [AlbumSummary(id="A1", source=self.name, title=f"{keyword} 精品剧", narrator="头陀渊", episode_count=3)]

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        return (
            "测试专辑",
            [TrackInfo(id=f"{self.name}_{i}", index=i, title=f"第{i}集", duration_sec=self.dur) for i in range(1, 4)],
        )

    def probe(self, album_id: str, sample_n: int = 20) -> ProbeResult:
        return ProbeResult(self.name, album_id, 3, 3, 1.0, "可取 3/3")

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        return TrackDownloadInfo(url=f"https://example/{track_id}.mp3", media_type="mp3", size=8192, duration_sec=self.dur)

    def account_status(self) -> AccountHealth:
        return AccountHealth(self.name, "ok", "ok")


def test_api_auth_docs_trial_gate_and_task_lifecycle(tmp_env, monkeypatch):
    cfg, _, _, _ = tmp_env
    monkeypatch.setenv("AUDIOHUB_ADMIN_PASSWORD", "testpass123")
    # Re-bootstrap password hash deterministically
    from app.security import hash_password
    cfg.update_secrets({"auth": {"password_hash": hash_password("testpass123")}})

    container = AppContainer(
        config=cfg,
        adapters={
            "xima": MockSourceAdapter("xima", dur=600.0),
            "qqvip": MockSourceAdapter("qqvip", dur=600.0),
            "kw": MockSourceAdapter("kw", dur=60.0),  # preview length!
        },
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"z" * 8192), 8192)[1],
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=8192, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    app = create_app(container)

    with TestClient(app) as client:
        # Public health & OpenAPI docs
        assert client.get("/api/health").status_code == 200
        assert client.get("/openapi.json").status_code == 200
        assert client.get("/docs").status_code == 200

        # Unauthorized rejected
        assert client.get("/api/sources").status_code == 401

        # Login with password
        r = client.post("/api/auth/login", json={"password": "testpass123"})
        assert r.status_code == 200

        # Sources & Search
        src_resp = client.get("/api/sources?check=true")
        assert src_resp.status_code == 200
        assert len(src_resp.json()["sources"]) == 3

        s_resp = client.get("/api/search?src=all&q=灵境行者")
        assert s_resp.status_code == 200
        assert len(s_resp.json()["results"]) == 3

        # Settings redacted
        st_resp = client.get("/api/settings")
        assert st_resp.status_code == 200
        assert "testpass123" not in st_resp.text

        # Formal download WITHOUT trial_task_id works directly (trial is optional)
        direct_dl = client.post(
            "/api/tasks",
            json={"task_type": "download", "source": "qqvip", "album_id": "A1", "title": "直下测试书"},
        )
        assert direct_dl.status_code == 200
        direct_tid = direct_dl.json()["id"]
        for _ in range(50):
            t0 = client.get(f"/api/tasks/{direct_tid}").json()
            if t0["status"] in ("done", "partial", "failed"):
                break
            time.sleep(0.05)
        assert t0["status"] == "done"
        assert client.delete(f"/api/tasks/{direct_tid}?delete_files=true").status_code == 200

        # Trial passes on normal-length qqvip album
        tr = client.post(
            "/api/tasks",
            json={"task_type": "trial", "source": "qqvip", "album_id": "A1", "title": "测试书", "sample_count": 3},
        )
        assert tr.status_code == 200
        trial_id = tr.json()["id"]
        assert tr.json()["status"] == "done"

        # Formal download with passed trial runs to completion
        dl = client.post(
            "/api/tasks",
            json={
                "task_type": "download",
                "source": "qqvip",
                "album_id": "A1",
                "title": "测试书",
                "trial_task_id": trial_id,
            },
        )
        assert dl.status_code == 200
        tid = dl.json()["id"]

        for _ in range(50):
            t = client.get(f"/api/tasks/{tid}").json()
            if t["status"] in ("done", "partial", "failed"):
                break
            time.sleep(0.05)
        assert t["status"] == "done"
        assert t["done_episodes"] == 3

        # Logs, staging, events endpoints work
        assert len(client.get(f"/api/tasks/{tid}/logs").json()["logs"]) > 0
        assert len(client.get("/api/staging").json()["items"]) == 1
        assert len(client.get("/api/events").json()["events"]) > 0

        # Dashboard endpoint
        dash = client.get("/api/dashboard")
        assert dash.status_code == 200
        djson = dash.json()
        for key in ("active_tasks", "recent_completed", "sources", "disk", "alerts", "staging_count", "library_count"):
            assert key in djson
        assert djson["staging_count"] == 1
        assert len(djson["sources"]) == 3

        # PUT /api/settings MUST NOT overwrite real secret with redacted '***' placeholder or empty string
        cfg.update_secrets({"notifications": {"wecom_app": {"corpsecret": "real_corp_secret_123456"}}})
        put_res = client.put(
            "/api/settings",
            json={
                "secrets": {
                    "notifications": {
                        "wecom_app": {"corpsecret": "real_c***"},
                        "wecom_bot": {"webhook_url": ""},
                    }
                }
            },
        )
        assert put_res.status_code == 200
        assert cfg.get_secrets()["notifications"]["wecom_app"]["corpsecret"] == "real_corp_secret_123456"

        # SPA routes return HTML (200)
        root_r = client.get("/")
        assert root_r.status_code == 200
        assert "Audio Hub" in root_r.text
        search_spa = client.get("/search")
        assert search_spa.status_code == 200
        assert "text/html" in search_spa.headers.get("content-type", "")

        # API Key header works without cookies
        api_key = cfg.get_secrets()["auth"]["api_key"]
        client.cookies.clear()
        assert client.get("/api/sources", headers={"X-API-Key": api_key}).status_code == 200
