from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
from fastapi.testclient import TestClient

from app.adapters.base import (
    AccountHealth,
    AlbumSummary,
    LoginExpired,
    ProbeResult,
    RiskSignalError,
    SourceAdapter,
    TrackDownloadInfo,
    TrackInfo,
)
from app.adapters.qqvip import QqvipAdapter
from app.adapters.xima import XimalayaAdapter
from app.api.auth import _LOGIN_LIMITER
from app.engine.manifest import load_manifest
from app.engine.runner import TaskRunner
from app.engine.scheduler import TaskScheduler
from app.engine.transcode import TranscodeResult
from app.engine.trial import run_trial_download
from app.main import AppContainer, create_app, install_log_redactor
from app.security import hash_password


class DummySource(SourceAdapter):
    def __init__(self, name: str = "kw", count: int = 5, fail_on_episodes: bool = False) -> None:
        self.name = name
        self.display_name = name
        self.count = count
        self.fail_on_episodes = fail_on_episodes

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        return [AlbumSummary(id="A1", source=self.name, title=f"{keyword} 专辑", narrator="演播者A", episode_count=self.count)]

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        if self.fail_on_episodes:
            raise RuntimeError("boom episodes")
        return (
            "命名测试专辑",
            [TrackInfo(id=f"t_{i}", index=i, title=f"第{i}集 标题", duration_sec=600.0) for i in range(1, self.count + 1)],
        )

    def probe(self, album_id: str, sample_n: int = 20) -> ProbeResult:
        return ProbeResult(self.name, album_id, 3, 3, 1.0, "可取 3/3")

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        return TrackDownloadInfo(url=f"https://example/{track_id}.mp3", media_type="mp3", size=0, duration_sec=600.0)

    def account_status(self) -> AccountHealth:
        return AccountHealth(self.name, "ok", "ok")


def test_max_per_run_auto_resume_and_pending_not_counted_as_failed(tmp_env):
    cfg, db, pg, _ = tmp_env
    runner = TaskRunner(
        db=db,
        path_guard=pg,
        config=cfg,
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"a" * 4096), 4096)[1],
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=4096, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
    )
    out_dir = pg.staging_root / "续跑测试"
    task = db.create_task(
        task_type="download",
        source="kw",
        album_id="A1",
        title="续跑测试",
        narrator="",
        output_dir=str(out_dir),
        profile="conservative",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 2, "max_per_run_pause_min": 5},
    )
    adapter = DummySource("kw", count=4)
    res = runner.run(task["id"], adapter)
    assert res["status"] == "paused"
    assert res["pause_reason"] == "max_per_run"
    assert res["next_resume_at"] is not None
    # Fix #6: pending episodes MUST NOT be counted as failed
    assert res["done_episodes"] == 2
    assert res["failed_episodes"] == 0

    # Simulate time reached -> scheduler picks up max_per_run task and finishes remaining 2 episodes
    with db._lock:
        db._conn.execute("UPDATE tasks SET next_resume_at = '2000-01-01 00:00:00' WHERE id = ?", (task["id"],))
        db._conn.commit()
    due = db.list_due_auto_resume_tasks("2099-01-01 00:00:00")
    assert any(t["id"] == task["id"] for t in due)

    sched = TaskScheduler(config=cfg, db=db, adapters={"kw": adapter}, runner=runner)
    resumed = sched.resume_due_paused_tasks()
    assert task["id"] in resumed
    sched.shutdown()


def test_xima_expired_cookie_raises_login_expired_not_risk(tmp_env, monkeypatch):
    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"ximalaya": {"cookie": "1&_token=expired_token_123456"}})
    adapter = XimalayaAdapter(cfg)
    monkeypatch.setattr("app.adapters.xima.legacy.xm_sign", lambda _dev: "test-signature")

    monkeypatch.setattr(
        "app.adapters.xima.legacy.http_get_json",
        lambda *a, **kw: {"ret": 1001, "msg": "token invalid"},
    )
    monkeypatch.setattr(adapter, "_is_cookie_alive", lambda: False)
    with pytest.raises(LoginExpired):
        adapter.track_url("12345")

    monkeypatch.setattr(adapter, "_is_cookie_alive", lambda: True)
    with pytest.raises(RiskSignalError):
        adapter.track_url("12345")


def test_xima_account_status_and_qr_distinguish_risk_from_expired(tmp_env, monkeypatch):
    from app.adapters.xima import XIMA_VIP_TEST_TRACK_ID

    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"ximalaya": {"cookie": "valid_token_999999"}})
    adapter = XimalayaAdapter(cfg)
    monkeypatch.setattr("app.adapters.xima.legacy.xm_sign", lambda _dev: "test-signature")

    monkeypatch.setattr(
        "app.adapters.xima.legacy.http_get_json",
        lambda *a, **kw: {"ret": 1001, "msg": "系统繁忙，请稍后再试!"},
    )
    monkeypatch.setattr(adapter, "_is_cookie_alive", lambda: True)
    health_rl = adapter.account_status()
    assert health_rl.status == "risk_limited"
    assert "无需重复扫码" in health_rl.message

    monkeypatch.setattr(adapter, "_is_cookie_alive", lambda: False)
    health_exp = adapter.account_status()
    assert health_exp.status == "expired"


def test_xima_free_track_falls_back_to_anon_mobile_on_account_1001(tmp_env, monkeypatch):
    from app.adapters.xima import UA_XIMA_MOBILE, XIMA_VIP_TEST_TRACK_ID

    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"ximalaya": {"cookie": "valid_token_999999"}})
    adapter = XimalayaAdapter(cfg)
    monkeypatch.setattr(adapter, "_is_cookie_alive", lambda: True)
    monkeypatch.setattr("app.adapters.xima.legacy.xm_sign", lambda _dev: "sig")

    seen_calls = []

    def fake_get_json(url, headers, **kw):
        seen_calls.append((headers.get("Cookie", ""), headers.get("User-Agent", "")))
        if headers.get("Cookie"):
            return {"ret": 1001, "msg": "系统繁忙，请稍后再试!"}
        assert headers.get("User-Agent") == UA_XIMA_MOBILE
        if XIMA_VIP_TEST_TRACK_ID in url:
            return {"ret": 0, "trackInfo": {"isPaid": True, "isAuthorized": True, "playUrlList": [{"type": "M4A_64", "fileSize": 100, "url": "https://a.xmcdn.com/vip.m4a"}]}}
        if "paid_only" in url:
            return {"ret": 50, "msg": "未登陆"}
        return {
            "ret": 0,
            "trackInfo": {
                "isPaid": False,
                "isAuthorized": True,
                "duration": 519,
                "playUrlList": [{"type": "M4A_64", "fileSize": 2000, "url": "https://a.xmcdn.com/free.m4a"}],
            },
        }

    monkeypatch.setattr("app.adapters.xima.legacy.http_get_json", fake_get_json)

    # Free track falls back to anonymous mobile UA and succeeds
    info = adapter.track_url("207054460")
    assert info.url == "https://a.xmcdn.com/free.m4a"
    assert len(seen_calls) == 2

    # Paid track cannot bypass via anonymous mobile UA and raises RiskSignalError
    with pytest.raises(RiskSignalError):
        adapter.track_url("paid_only")

    # Health check test track must NOT fallback to anonymous so account cooldown stays visible
    with pytest.raises(RiskSignalError):
        adapter.track_url(XIMA_VIP_TEST_TRACK_ID)


def test_xima_revision_play_fallback_and_qqvip_ensure_catalog(tmp_env, monkeypatch):
    from app.engine.manifest import init_manifest, save_manifest
    from app.engine.runner import TaskRunner

    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"ximalaya": {"cookie": "valid_token_999999"}})
    adapter = XimalayaAdapter(cfg)
    monkeypatch.setattr(adapter, "_is_cookie_alive", lambda: True)
    monkeypatch.setattr("app.adapters.xima.legacy.xm_sign", lambda _dev: "sig")

    def fake_get(url, headers, **kw):
        if "revision/play/tracks" in url:
            return {
                "ret": 200,
                "data": {
                    "tracksForAudioPlay": [
                        {
                            "trackId": 207054460,
                            "isPaid": False,
                            "albumIsSample": False,
                            "canPlay": True,
                            "duration": 519,
                            "src": "http://aod.cos.tx.xmcdn.com/free_rev.m4a",
                        }
                    ]
                },
            }
        if headers.get("Cookie"):
            return {"ret": 1001, "msg": "系统繁忙，请稍后再试!"}
        return {"ret": 50, "msg": "未登陆"}

    monkeypatch.setattr("app.adapters.xima.legacy.http_get_json", fake_get)
    info = adapter.track_url("207054460")
    assert info.url == "http://aod.cos.tx.xmcdn.com/free_rev.m4a"
    assert info.size == 0

    # QQ Music resume with existing manifest on disk must warm _catalog via ensure_catalog
    cfg.update_secrets({"qqvip": {"musicid": "1001", "musickey": "valid_key_123", "loginType": "1"}})
    calls = {"album": 0}

    def fake_musicu(body):
        if "AlbumSongList" in body:
            calls["album"] += 1
            return {
                "AlbumSongList": {
                    "data": {
                        "totalNum": 1,
                        "songList": [
                            {
                                "songInfo": {
                                    "mid": "MID_RESUME_1",
                                    "index_album": 1,
                                    "name": "第1集",
                                    "interval": 300,
                                    "pay": {"pay_play": 1},
                                    "action": {"alert": 50, "msgid": 0},
                                    "file": {"size_128mp3": 20000},
                                    "album": {"name": "第九特区"},
                                }
                            }
                        ],
                    }
                }
            }
        return {
            "music.vkey.GetVkey.UrlGetVkey": {
                "code": 0,
                "data": {
                    "sip": ["https://cdn.example/"],
                    "midurlinfo": [{"songmid": "MID_RESUME_1", "purl": "resumed.mp3"}],
                },
            }
        }

    qq = QqvipAdapter(cfg, musicu_fn=fake_musicu)
    out_dir = pg.staging_root / "第九特区 - 头陀渊工作室"
    manifest = init_manifest(
        source="qqvip",
        album_id="ALB_QQ",
        title="第九特区",
        episodes=[{"id": "MID_RESUME_1", "index": 1, "title": "第1集"}],
    )
    save_manifest(out_dir, manifest)
    task = db.create_task(
        task_type="download",
        source="qqvip",
        album_id="ALB_QQ",
        title="第九特区",
        narrator="头陀渊工作室",
        output_dir=str(out_dir),
        profile="standard",
        params={"sleep_sec": 0.0, "batch_size": 10, "batch_pause_sec": 0.0, "max_per_run": 100},
    )

    def dl(url: str, dest: str) -> int:
        Path(dest).write_bytes(b"a" * 20000)
        return 20000

    runner = TaskRunner(db=db, path_guard=pg, adapters={"qqvip": qq}, download_fn=dl)
    res = runner.run(task["id"], qq)
    assert res["status"] == "done"
    assert res["done_episodes"] == 1
    assert calls["album"] == 1


def test_system_about_and_check_update_endpoints(tmp_env, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import AppContainer, create_app

    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "api_key": "about_test_key_123456"}})
    monkeypatch.setenv("AUDIOHUB_COMMIT", "abc1234567")

    c = AppContainer(
        config=cfg,
        adapters={"xima": DummySource("xima", 1), "qqvip": DummySource("qqvip", 1), "kw": DummySource("kw", 1)},
        enable_cron=False,
    )
    app = create_app(container=c)
    hdrs = {"Authorization": "Bearer about_test_key_123456"}

    def fake_gh(url, timeout=8):
        if url.endswith("/releases/latest"):
            return {"tag_name": "v0.9.0", "name": "v0.9.0", "body": "新增功能", "html_url": "https://github.com/zacklz/AudioHub/releases/tag/v0.9.0"}
        return {"sha": "def567890", "commit": {"message": "feat: update", "committer": {"date": "2026-12-23T07:00:00Z"}}}

    monkeypatch.setattr("app.api.system._fetch_github_json", fake_gh)

    from app.main import APP_VERSION

    with TestClient(app) as client:
        r_about = client.get("/api/system/about", headers=hdrs)
        assert r_about.status_code == 200
        j_about = r_about.json()
        assert j_about["version"] == APP_VERSION
        assert j_about["commit"] == "abc1234"
        assert j_about["hot_update_supported"] is False
        assert "github.com/zacklz/AudioHub" in j_about["repo_url"]

        r_upd = client.get("/api/system/check-update", headers=hdrs)
        assert r_upd.status_code == 200
        j_upd = r_upd.json()
        assert j_upd["latest_version"] == "0.9.0"
        assert j_upd["has_release_update"] is True
        assert j_upd["has_commit_update"] is True
        assert j_upd["update_available"] is True

        # Network error fallback returns check_error cleanly without HTTP 500
        monkeypatch.setattr("app.api.system._fetch_github_json", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("timeout")))
        r_err = client.get("/api/system/check-update", headers=hdrs)
        assert r_err.status_code == 200
        assert r_err.json()["check_error"]


def test_qqvip_probe_ignores_alert50_when_msgid0(tmp_env):
    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"qqvip": {"musicid": "123456", "musickey": "valid_key_123456", "loginType": "1"}})

    def fake_musicu(body: Dict[str, Any]) -> Dict[str, Any]:
        if "AlbumSongList" in body:
            songs = [
                {
                    "songInfo": {
                        "mid": f"ok_{i:02d}",
                        "index_album": i,
                        "name": f"第{i}集",
                        "interval": 360,
                        "pay": {"pay_play": 1},
                        "action": {"alert": 50, "msgid": 0},
                        "file": {"size_128mp3": 50000},
                        "album": {"name": "正常付费专辑"},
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
                    "midurlinfo": [{"songmid": m, "purl": f"{m}.mp3"} for m in mids],
                },
            }
        }

    adapter = QqvipAdapter(cfg, musicu_fn=fake_musicu)
    res = adapter.probe("QQ_OK", sample_n=20)
    assert res.ok_count == 20
    assert res.rate == 1.0
    assert res.ximalaya_exclusive_suspected is False


def test_naming_template_single_retry_manifest_reset_and_auto_finalize(tmp_env):
    cfg, db, pg, _ = tmp_env
    cfg.update_settings({"naming_template": "{index:04d} - {title}", "auto_finalize": True})
    out_dir = pg.staging_root / "命名测试 - 演播者A"
    task = db.create_task(
        task_type="download",
        source="kw",
        album_id="A1",
        title="命名测试专辑",
        narrator="演播者A",
        output_dir=str(out_dir),
        profile="standard",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 100},
    )
    counter = {"n": 0}

    def dl(url: str, dest: str) -> int:
        counter["n"] += 1
        data = f"v{counter['n']}-".encode() * 2000
        Path(dest).write_bytes(data)
        return len(data)

    runner = TaskRunner(
        db=db,
        path_guard=pg,
        config=cfg,
        download_fn=dl,
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=Path(src).stat().st_size, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
    )
    adapter = DummySource("kw", count=2)
    res = runner.run(task["id"], adapter)
    assert res["status"] == "done"
    # Unified download & library root: files are written directly into library_root and registered in books
    final_dir = pg.library_root / "命名测试 - 演播者A"
    assert final_dir.is_dir()
    assert db.get_book_by_dir(str(final_dir)) is not None
    f1 = final_dir / "0001 - 第1集 标题.mp3"
    assert f1.is_file()
    old_bytes = f1.read_bytes()

    # Now test Fix #3 directly via runner after API retry resets manifest
    # Put it back into staging task to test re-download on done episode
    cfg.update_settings({"auto_finalize": False})
    retry_dir = pg.staging_root / "重下测试 - 演播者A"
    task2 = db.create_task(
        task_type="download",
        source="kw",
        album_id="A1",
        title="重下测试",
        narrator="演播者A",
        output_dir=str(retry_dir),
        profile="standard",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 100},
    )
    runner.run(task2["id"], adapter)
    target_ep1 = retry_dir / "0001 - 第1集 标题.mp3"
    first_content = target_ep1.read_bytes()

    container = AppContainer(
        config=cfg,
        adapters={"kw": adapter, "xima": DummySource("xima", 2), "qqvip": DummySource("qqvip", 2)},
        download_fn=dl,
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=Path(src).stat().st_size, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    # Authenticate via test client and trigger single-episode retry on ep 1
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        # Wait/pause background run via monkeypatching enqueue so we inspect manifest reset synchronously
        queued: List[str] = []
        container.scheduler.enqueue = lambda tid: queued.append(tid)  # type: ignore[method-assign]
        rr = client.post(f"/api/tasks/{task2['id']}/retry", json={"episodes": [1]})
        assert rr.status_code == 200
        m_after = load_manifest(retry_dir)
        assert m_after is not None
        ep_map = {int(e["index"]): e for e in m_after["episodes"]}
        assert ep_map[1]["done"] is False
        assert ep_map[2]["done"] is True
        assert task2["id"] in queued

    runner.run(task2["id"], adapter)
    assert target_ep1.read_bytes() != first_content
    assert old_bytes != target_ep1.read_bytes()


def test_trial_cleans_up_temp_dir_and_stale_cleanup(tmp_env):
    cfg, db, _, _ = tmp_env
    trial_dir = cfg.trials_dir / "t1"
    res = run_trial_download(
        adapter=DummySource("kw", count=3),
        album_id="A1",
        trial_dir=trial_dir,
        sample_count=3,
        min_duration_sec=180,
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"x" * 4096), 4096)[1],
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=4096, duration_sec=600.0, transcoded=False),
    )
    assert res["passed"] is True
    assert not trial_dir.exists()

    # Stale orphan folder older than TTL is removed by scheduler
    stale = cfg.trials_dir / "orphan_trial"
    stale.mkdir(parents=True)
    (stale / "temp.mp3").write_bytes(b"abc")
    old_ts = time.time() - 7200
    os.utime(stale, (old_ts, old_ts))
    sched = TaskScheduler(config=cfg, db=db, adapters={"kw": DummySource("kw")}, runner=None)  # type: ignore[arg-type]
    removed = sched.cleanup_stale_trials(max_age_sec=600)
    assert removed == 1
    assert not stale.exists()
    sched.shutdown()


def test_auth_setup_credentials_rate_limit_disk_library_discover_and_trial_guard(tmp_env, monkeypatch):
    cfg, _, pg, _ = tmp_env
    _LOGIN_LIMITER._failures.clear()
    _LOGIN_LIMITER._locked_until.clear()

    # Put 2 physical folders in library_root without DB entries (Fix #9)
    (pg.library_root / "书目一 - 播音").mkdir(parents=True)
    (pg.library_root / "书目二 - 播音").mkdir(parents=True)

    # Mock Ximalaya discover JSON
    monkeypatch.setattr(
        "app.api.search.legacy.http_get_json",
        lambda *a, **kw: {
            "data": {
                "total": 1,
                "albums": [
                    {
                        "albumId": 888,
                        "title": "书目一",
                        "coverPath": "//img.example/c.jpg",
                        "anchorName": "播音",
                        "playCount": 123456,
                        "trackCount": 120,
                        "isPaid": True,
                        "isFinished": 2,
                        "link": "/album/888",
                    }
                ],
            }
        },
    )

    container = AppContainer(
        config=cfg,
        adapters={
            "xima": DummySource("xima", count=3),
            "qqvip": DummySource("qqvip", count=3),
            "kw": DummySource("kw", count=3, fail_on_episodes=True),
        },
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"z" * 4096), 4096)[1],
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=4096, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    app = create_app(container)

    with TestClient(app) as client:
        # Opt #1: First-time setup status
        st = client.get("/api/auth/status").json()
        assert st["needs_setup"] is True

        # Login before setup returns 409
        assert client.post("/api/auth/login", json={"username": "admin", "password": "abc"}).status_code == 409

        # Setup custom account
        su = client.post("/api/auth/setup", json={"username": "zack", "password": "MyPassword1"})
        assert su.status_code == 200
        assert su.json()["user"] == "zack"

        # Second setup blocked (403)
        assert client.post("/api/auth/setup", json={"username": "other", "password": "MyPassword2"}).status_code == 403

        # Update username/password in settings
        cred = client.post(
            "/api/auth/credentials",
            json={"current_password": "MyPassword1", "new_username": "zack_admin", "new_password": "MyPassword2"},
        )
        assert cred.status_code == 200
        assert cred.json()["user"] == "zack_admin"

        # Fix #9 + Opt #4: dashboard disk library_count & /api/downloads alias
        dash = client.get("/api/dashboard").json()
        assert dash["library_count"] == 2
        assert client.get("/api/downloads").status_code == 200

        # Opt #2 + album detail synopsis
        disc = client.get("/api/discover?tab=hot").json()
        assert len(disc["items"]) == 1
        assert disc["items"][0]["cover_url"] == "https://img.example/c.jpg"
        assert disc["items"][0]["in_library"] is True
        det = client.get("/api/albums/xima/888/detail")
        assert det.status_code == 200
        assert det.json()["album_id"] == "888"

        # QQ Music discover topId=75
        monkeypatch.setattr(
            container.adapters["qqvip"],
            "_musicu",
            lambda body: {
                "req": {
                    "data": {
                        "data": {
                            "song": [
                                {"rank": 1, "albumMid": "001A", "title": "宝宝睡前故事", "singerName": "宝宝巴士", "cover": ""},
                                {"rank": 2, "albumMid": "002B", "title": "诡秘之主", "singerName": "播音员B", "cover": "https://img/2.jpg"},
                            ]
                        }
                    }
                }
            },
            raising=False,
        )
        qq_disc = client.get("/api/discover?source=qqvip&tab=novel").json()
        assert len(qq_disc["items"]) == 1
        assert qq_disc["items"][0]["id"] == "002B"

        # Fix #13: Trial exception marks trial failed rather than leaving status='probing'
        tr_fail = client.post(
            "/api/tasks",
            json={"task_type": "trial", "source": "kw", "album_id": "BAD", "title": "异常书", "sample_count": 3},
        )
        assert tr_fail.status_code == 502
        tasks_list = client.get("/api/tasks").json()["tasks"]
        assert tasks_list[0]["status"] == "failed"

        # Fix #11: Brute-force protection (5 fails -> 429 lockout)
        client.post("/api/auth/logout")
        for _ in range(4):
            resp = client.post("/api/auth/login", json={"username": "zack_admin", "password": "wrong"})
            assert resp.status_code == 401
        locked_resp = client.post("/api/auth/login", json={"username": "zack_admin", "password": "wrong"})
        assert locked_resp.status_code == 429
        # Even valid password rejected while IP locked
        assert client.post("/api/auth/login", json={"username": "zack_admin", "password": "MyPassword2"}).status_code == 429

        _LOGIN_LIMITER.reset("testclient")
        assert client.post("/api/auth/login", json={"username": "zack_admin", "password": "MyPassword2"}).status_code == 200

        # Wrong current_password returns 400 (not 401 so UI does not bounce user to /login)
        bad_cred = client.post(
            "/api/auth/credentials",
            json={"current_password": "wrong_current", "new_password": "MyPassword3"},
        )
        assert bad_cred.status_code == 400

        # Update username/password with non-ASCII Chinese username + password
        cred_zh = client.post(
            "/api/auth/credentials",
            json={"current_password": "MyPassword2", "new_username": "测试用户.中文", "new_password": "密码测试123"},
        )
        assert cred_zh.status_code == 200
        assert cred_zh.json()["user"] == "测试用户.中文"
        assert client.get("/api/auth/me").json()["username"] == "测试用户.中文"
        client.post("/api/auth/logout")
        assert (
            client.post("/api/auth/login", json={"username": "测试用户.中文", "password": "密码测试123"}).status_code
            == 200
        )
        assert client.get("/api/auth/me").json()["username"] == "测试用户.中文"


def test_log_redactor_filters_handler_and_uvicorn_child_logger(tmp_env, caplog):
    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"wecom": {"corpsecret": "SUPER_SECRET_CORP_123456"}})
    install_log_redactor(cfg.collect_secret_values)
    child = logging.getLogger("uvicorn.error")
    with caplog.at_level(logging.INFO):
        child.info("leaked token: %s", "SUPER_SECRET_CORP_123456")
    # caplog attaches its own handler; verify the filter on root/uvicorn works via direct emit
    lg = logging.getLogger("uvicorn.error")
    rec = lg.makeRecord("uvicorn.error", logging.INFO, __file__, 1, "token=%s", ("SUPER_SECRET_CORP_123456",), None)
    for f in lg.filters:
        f.filter(rec)
    assert "SUPER_SECRET_CORP_123456" not in rec.getMessage()
    assert "***" in rec.getMessage()


class PartialFailSource(SourceAdapter):
    def __init__(self, name: str, fail_indices: Optional[set] = None) -> None:
        self.name = name
        self.display_name = name
        self.fail_indices = fail_indices or set()

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        return []

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        return (
            "多源切换专辑",
            [TrackInfo(id=f"{self.name}_{i}", index=i, title=f"第{i}集 章节{i}", duration_sec=600.0) for i in range(1, 4)],
        )

    def probe(self, album_id: str, sample_n: int = 20) -> ProbeResult:
        return ProbeResult(self.name, album_id, 3, 3, 1.0, "ok")

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        idx = int(track_id.split("_")[-1])
        if idx in self.fail_indices:
            raise RuntimeError("track unavailable on primary")
        return TrackDownloadInfo(url=f"https://example/{track_id}.mp3", media_type="mp3", size=0, duration_sec=600.0)

    def account_status(self) -> AccountHealth:
        return AccountHealth(self.name, "ok", "ok")


def test_cross_source_episode_fallback_and_batch_delete(tmp_env):
    cfg, db, pg, _ = tmp_env
    primary = PartialFailSource("xima", fail_indices={2})
    backup = PartialFailSource("kw", fail_indices=set())
    dl_urls: List[str] = []

    def fake_dl(url: str, dest: str) -> int:
        dl_urls.append(url)
        Path(dest).write_bytes(b"audio" * 1200)
        return 6000

    runner = TaskRunner(
        db=db,
        path_guard=pg,
        config=cfg,
        adapters={"xima": primary, "kw": backup},
        download_fn=fake_dl,
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=6000, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
    )
    out_dir = pg.staging_root / "多源切换专辑 - 演播"
    task = db.create_task(
        task_type="download",
        source="xima",
        album_id="X1",
        title="多源切换专辑",
        narrator="演播",
        output_dir=str(out_dir),
        profile="standard",
        params={
            "sleep_sec": 0.0,
            "batch_size": 30,
            "batch_pause_sec": 0.0,
            "max_per_run": 100,
            "fallback_sources": [{"source": "kw", "album_id": "K1", "title": "多源切换专辑"}],
        },
    )
    res = runner.run(task["id"], primary)
    assert res["status"] == "done"
    assert res["done_episodes"] == 3
    assert res["failed_episodes"] == 0
    # Ep 2 came from kw backup!
    assert any("kw_2" in u for u in dl_urls)
    assert any("xima_1" in u for u in dl_urls)
    assert any("xima_3" in u for u in dl_urls)

    # Batch cancel & delete API
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})
    container = AppContainer(
        config=cfg,
        adapters={"xima": primary, "kw": backup, "qqvip": DummySource("qqvip", 3)},
        download_fn=fake_dl,
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=6000, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    t_b = db.create_task(
        task_type="download",
        source="kw",
        album_id="K2",
        title="批量删测试",
        narrator="",
        output_dir=str(pg.staging_root / "批量删测试"),
        profile="standard",
        params={},
        status="paused",
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        bc = client.post("/api/tasks/batch", json={"action": "cancel", "task_ids": [t_b["id"]]})
        assert bc.status_code == 200
        assert client.get(f"/api/tasks/{t_b['id']}").json()["status"] == "cancelled"

        bd = client.post("/api/tasks/batch", json={"action": "delete", "task_ids": [task["id"], t_b["id"]], "delete_files": True})
        assert bd.status_code == 200
        assert bd.json()["ok"] == 2
        assert client.get(f"/api/tasks/{task['id']}").status_code == 404
        assert not out_dir.exists()

        # Downloaded local directory delete + path safety checks
        dl_dir = pg.staging_root / "待删本地目录"
        dl_dir.mkdir(parents=True, exist_ok=True)
        (dl_dir / "0001 - test.mp3").write_bytes(b"mp3" * 2000)
        # Path traversal blocked (400/404)
        assert client.post("/api/downloads/delete", json={"names": ["../听书"]}).status_code == 400
        # Active running task blocks deletion (409)
        running_t = db.create_task(
            task_type="download",
            source="kw",
            album_id="K3",
            title="运行保护",
            narrator="",
            output_dir=str(dl_dir),
            profile="standard",
            params={},
            status="running",
        )
        assert client.post("/api/downloads/delete", json={"names": ["待删本地目录"]}).status_code == 409
        db.update_task(running_t["id"], status="done")
        # Idle folder deletes cleanly
        ok_del = client.post("/api/downloads/delete", json={"names": ["待删本地目录"]})
        assert ok_del.status_code == 200
        assert ok_del.json()["count"] == 1
        assert not dl_dir.exists()
        assert pg.library_root.exists()


def test_same_source_concurrency_toggle_and_dispatch(tmp_env):
    import threading

    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    entered = threading.Event()
    second_entered = threading.Event()
    release = threading.Event()

    def slow_dl(url: str, dest: str) -> int:
        if "A1" in url or not entered.is_set():
            entered.set()
            release.wait(timeout=5.0)
        else:
            second_entered.set()
        Path(dest).write_bytes(b"z" * 4096)
        return 4096

    container = AppContainer(
        config=cfg,
        adapters={"kw": DummySource("kw", count=1), "xima": DummySource("xima", count=1), "qqvip": DummySource("qqvip", count=1)},
        download_fn=slow_dl,
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=4096, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    t1 = db.create_task(
        task_type="download",
        source="kw",
        album_id="K1",
        title="同源并发1",
        narrator="",
        output_dir=str(pg.staging_root / "同源并发1"),
        profile="standard",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 10},
        status="created",
    )
    t2 = db.create_task(
        task_type="download",
        source="kw",
        album_id="K2",
        title="同源并发2",
        narrator="",
        output_dir=str(pg.staging_root / "同源并发2"),
        profile="standard",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 10},
        status="created",
    )
    try:
        with TestClient(create_app(container)) as client:
            assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
            container.scheduler.enqueue(t1["id"])
            assert entered.wait(timeout=2.0)
            container.scheduler.enqueue(t2["id"])
            # Serial by default -> second same-source task stays queued
            time.sleep(0.1)
            assert not second_entered.is_set()
            res0 = client.get("/api/tasks").json()
            assert res0["concurrency"]["allow_same_source"] is False

            # Unlock same-source concurrency -> waiting task dispatches immediately
            put_res = client.put("/api/settings", json={"settings": {"allow_same_source_concurrency": True}})
            assert put_res.status_code == 200
            assert put_res.json()["settings"]["allow_same_source_concurrency"] is True
            assert second_entered.wait(timeout=2.0)
            res1 = client.get("/api/tasks").json()
            assert res1["concurrency"]["allow_same_source"] is True
    finally:
        release.set()
        container.scheduler.shutdown(wait_timeout=2.0)


def test_recover_running_tasks_includes_queued_created_tasks(tmp_env):
    cfg, db, pg, _ = tmp_env
    t_created = db.create_task(
        task_type="download",
        source="kw",
        album_id="K9",
        title="重启排队恢复",
        narrator="",
        output_dir=str(pg.staging_root / "重启排队恢复"),
        profile="standard",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 10},
        status="created",
    )
    runner = TaskRunner(
        db=db,
        path_guard=pg,
        config=cfg,
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"z" * 6000), 6000)[1],
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=6000, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
    )
    sched = TaskScheduler(config=cfg, db=db, adapters={"kw": DummySource("kw", count=1)}, runner=runner)
    try:
        ids = sched.recover_running_tasks()
        assert t_created["id"] in ids
        deadline = time.time() + 3.0
        while time.time() < deadline:
            cur = db.get_task(t_created["id"])
            if cur and cur["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert db.get_task(t_created["id"])["status"] == "done"
    finally:
        sched.shutdown(wait_timeout=2.0)


def test_search_interleaves_sources_and_sorts_by_metrics(tmp_env):
    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    class MetricSource(DummySource):
        def __init__(self, name: str, items: List[AlbumSummary]) -> None:
            super().__init__(name=name, count=1)
            self._items = items

        def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
            return self._items

    xima_s = MetricSource(
        "xima",
        [
            AlbumSummary(id="x1", source="xima", title="第九特区 片花", episode_count=2, play_count=500),
            AlbumSummary(id="x2", source="xima", title="第九特区 精校版", episode_count=500, play_count=1_000_000, score=8.9),
        ],
    )
    qq_s = MetricSource(
        "qqvip",
        [
            AlbumSummary(id="q1", source="qqvip", title="第九特区", episode_count=1753, play_count=None, publish_date="2024-05-01"),
        ],
    )
    kw_s = MetricSource(
        "kw",
        [
            AlbumSummary(id="k1", source="kw", title="第九特区", episode_count=1200, play_count=8_000_000),
        ],
    )
    container = AppContainer(
        config=cfg,
        adapters={"xima": xima_s, "qqvip": qq_s, "kw": kw_s},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        res_smart = client.get("/api/search?src=all&sort=smart&q=第九特区").json()
        srcs_smart = [r["source"] for r in res_smart["results"]]
        # Must NOT dump xima(2) -> qqvip -> kw; full exact-title kw & qqvip outrank xima clip
        assert srcs_smart[-1] == "xima"
        assert res_smart["results"][-1]["id"] == "x1"
        assert res_smart["results"][0]["source"] in ("kw", "qqvip")

        res_play = client.get("/api/search?src=all&sort=play_count&q=第九特区").json()
        assert [r["id"] for r in res_play["results"][:2]] == ["k1", "x2"]

        res_ep = client.get("/api/search?src=all&sort=episode_count&q=第九特区").json()
        assert res_ep["results"][0]["id"] == "q1"


def test_local_status_annotation_library_staging_and_downloading(tmp_env):
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    (pg.library_root / "第九特区 - 头陀渊").mkdir(parents=True, exist_ok=True)
    (pg.staging_root / "凡人修仙传 - 桑梓").mkdir(parents=True, exist_ok=True)
    (pg.staging_root / "王的女人谁敢动 - 一刀苏苏").mkdir(parents=True, exist_ok=True)
    class StatusSource(DummySource):
        def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
            return [
                AlbumSummary(id="101", source="xima", title="第九特区丨头陀渊演播丨VIP免费", narrator="头陀渊讲故事", episode_count=2813),
                AlbumSummary(id="102", source="xima", title="第九特区丨粤语版", narrator="鸿达以太", episode_count=1391),
                AlbumSummary(id="103", source="xima", title="第九特区外传", narrator="某人", episode_count=100),
                AlbumSummary(id="201", source="xima", title="凡人修仙传丨桑梓演播", narrator="桑梓", episode_count=1000),
                AlbumSummary(id="555", source="xima", title="王的女人谁敢动", narrator="一刀苏苏", episode_count=1887),
            ]

    container = AppContainer(
        config=cfg,
        adapters={"xima": StatusSource("xima", 1), "qqvip": DummySource("qqvip", 1), "kw": DummySource("kw", 1)},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        # Seed after startup so crash recovery cannot launch the fixture as a real download.
        db.create_task(
            task_type="download",
            source="xima",
            album_id="555",
            title="王的女人谁敢动｜爆笑古言",
            narrator="一刀苏苏",
            output_dir=str(pg.staging_root / "王的女人谁敢动 - 一刀苏苏"),
            profile="conservative",
            params={},
            status="running",
        )

        res = client.get("/api/search?src=xima&q=测试").json()["results"]
        by_id = {r["id"]: r for r in res}
        assert by_id["101"]["in_library"] is True
        assert by_id["101"]["local_label"] == "已在库"
        assert by_id["102"]["in_library"] is True
        assert by_id["102"]["local_label"] == "同名在库"
        assert by_id["103"]["in_library"] is False
        assert by_id["103"]["local_status"] is None
        assert by_id["201"]["local_status"] == "library"
        assert by_id["201"]["local_label"] == "已在库"
        assert by_id["555"]["local_status"] == "downloading"
        assert by_id["555"]["local_label"] == "下载中"


def test_naming_cleanup_presets_and_book_metadata_generation(tmp_env):
    import json
    from app.engine.manifest import load_manifest, save_manifest
    from app.engine.metadata import fetch_and_write_book_metadata
    from app.engine.naming import clean_book_title, clean_episode_title, render_episode_base, render_folder_name

    # Real sample cleaning
    assert clean_book_title("王的女人谁敢动｜爆笑古言｜一刀苏苏演播｜双播精品有声剧｜穿越") == "王的女人谁敢动"
    assert clean_book_title("第九特区丨头陀渊演播丨搞笑热血都市丨伪戒丨VIP免费多人有声剧") == "第九特区"

    assert clean_episode_title("《王的女人谁敢动》片花+001-胆敢，给本王下药！（V：yidaosusu_22）", book_title="王的女人谁敢动") == "胆敢，给本王下药！"
    assert clean_episode_title("《王的女人谁敢动》003-你是不是又想脱衣服了？（《催妆》上线，欢迎订阅收听分享~）", book_title="王的女人谁敢动") == "你是不是又想脱衣服了？"
    assert clean_episode_title("第九特区 第1集 初来乍到（请订阅，转发，五星好评哦～）", book_title="第九特区") == "第1集 初来乍到"
    assert clean_episode_title("(加更1，求五星好评，求转发！)第九特区 第36集 买人", book_title="第九特区") == "第36集 买人"
    # Non-promo parentheses MUST be preserved
    assert clean_episode_title("第九特区 第10集 真相（上）", book_title="第九特区") == "第10集 真相（上）"

    # Configurable presets (e.g. narrator-first vs title-first, album prefix)
    assert render_folder_name("{narrator} - {title}", title="第九特区", narrator="头陀渊讲故事", auto_clean=True) == "头陀渊讲故事 - 第九特区"
    assert render_episode_base("{album} - {index:04d} - {title}", index=4, title="第1集 初来乍到", album="第九特区") == "第九特区 - 0004 - 第1集 初来乍到"

    # Book metadata + organize endpoint test
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    class RichMetaSource(DummySource):
        def album_detail(self, album_id: str) -> Dict[str, Any]:
            return {
                "title": "第九特区丨头陀渊演播",
                "narrator": "头陀渊讲故事",
                "cover_url": "",
                "intro": "作者：伪戒\n灾变过后，大地满目疮痍。",
                "publish_date": "2023-09-01",
                "tags": ["都市", "末世"],
            }

    meta_out = fetch_and_write_book_metadata(
        adapter=RichMetaSource("xima", 1),
        source="xima",
        album_id="77855794",
        output_dir=pg.staging_root / "raw_dir",
        book_title="第九特区",
        narrator="头陀渊讲故事",
        raw_title="第九特区丨头陀渊演播",
        overwrite=True,
    )
    assert meta_out["author"] == "伪戒"
    assert meta_out["pub_year"] == "2023"
    assert (pg.staging_root / "raw_dir" / "description.txt").is_file()
    abs_meta = json.loads((pg.staging_root / "raw_dir" / "metadata.json").read_text(encoding="utf-8"))
    assert abs_meta["title"] == "第九特区"
    assert abs_meta["subtitle"] == "头陀渊讲故事演播"
    assert abs_meta["authors"] == ["伪戒"]
    assert abs_meta["publishedYear"] == "2023"

    # Test /api/downloads/organize renames legacy folder & episode cleanly and syncs manifest
    legacy_dir = pg.staging_root / "第九特区丨头陀渊演播 - 头陀渊讲故事"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    ep_file = legacy_dir / "0001 - 第九特区 第1集 初来乍到（请订阅，转发，五星好评哦～）.mp3"
    ep_file.write_bytes(b"mp3" * 2000)
    save_manifest(
        legacy_dir,
        {
            "source": "xima",
            "album_id": "77855794",
            "title": "第九特区丨头陀渊演播",
            "total": 1,
            "episodes": [
                {"id": "1", "index": 1, "title": "第九特区 第1集 初来乍到（请订阅，转发，五星好评哦～）", "file": ep_file.name, "size": ep_file.stat().st_size, "done": True}
            ],
        },
    )
    container = AppContainer(
        config=cfg,
        adapters={"xima": RichMetaSource("xima", 1), "qqvip": DummySource("qqvip", 1), "kw": DummySource("kw", 1)},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        org = client.post("/api/downloads/organize", json={"names": [legacy_dir.name], "embed_tags": False})
        assert org.status_code == 200
        r = org.json()["results"][0]
        assert r["new_name"] == "第九特区 - 头陀渊讲故事"
        assert r["renamed_files"] == 1
        new_dir = pg.staging_root / "第九特区 - 头陀渊讲故事"
        assert (new_dir / "0001 - 第1集 初来乍到.mp3").is_file()
        assert (new_dir / "metadata.json").is_file()
        m_after = load_manifest(new_dir)
        assert m_after and m_after["episodes"][0]["file"] == "0001 - 第1集 初来乍到.mp3"


def test_resume_while_running_does_not_clobber_status_and_clean_notifications(tmp_env):
    import threading
    from app.notifications.dispatcher import _format_event_text

    # 1. Human-friendly notifications without raw codes or "续跑"
    _, msg_round = _format_event_text(
        "task.paused",
        {
            "title": "第九特区丨头陀渊演播丨搞笑热血都市",
            "source": "xima",
            "done": 658,
            "total": 2813,
            "reason": "max_per_run",
            "next_resume_at": "2026-12-23 01:45:36",
        },
    )
    assert "《第九特区》" in msg_round
    assert "喜马拉雅" in msg_round
    assert "阶段自动休息" in msg_round
    assert "下次继续：2026-12-23 01:45:36" in msg_round
    assert "续跑" not in msg_round
    assert "max_per_run" not in msg_round

    _, msg_risk = _format_event_text(
        "task.paused",
        {
            "title": "王的女人谁敢动｜爆笑古言",
            "source": "xima",
            "done": 285,
            "total": 1887,
            "reason": "risk_cooldown",
            "message": "baseInfo ret=1001 msg=系统繁忙，请稍后再试！",
        },
    )
    assert "《王的女人谁敢动》" in msg_risk
    assert "触发平台限流风控" in msg_risk
    assert "限流繁忙" in msg_risk

    # 2. Resume while running must NOT overwrite status='created'
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})
    started = threading.Event()
    release = threading.Event()

    def slow_dl(url: str, dest: str) -> int:
        started.set()
        release.wait(timeout=5.0)
        Path(dest).write_bytes(b"z" * 6000)
        return 6000

    container = AppContainer(
        config=cfg,
        adapters={"kw": DummySource("kw", count=1), "xima": DummySource("xima", count=1), "qqvip": DummySource("qqvip", count=1)},
        download_fn=slow_dl,
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=6000, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    t = db.create_task(
        task_type="download",
        source="kw",
        album_id="K10",
        title="运行中重按继续测试",
        narrator="",
        output_dir=str(pg.staging_root / "运行中重按继续测试"),
        profile="standard",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 10},
        status="created",
    )
    try:
        with TestClient(create_app(container)) as client:
            assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
            container.scheduler.enqueue(t["id"])
            assert started.wait(timeout=2.0)
            r1 = client.post(f"/api/tasks/{t['id']}/resume")
            assert r1.status_code == 200
            assert r1.json()["task"]["status"] == "running"
            r2 = client.post("/api/tasks/batch", json={"action": "resume", "task_ids": [t["id"]]})
            assert r2.status_code == 200
            assert client.get(f"/api/tasks/{t['id']}").json()["status"] == "running"
    finally:
        release.set()
        container.scheduler.shutdown(wait_timeout=2.0)


def test_fast_profile_defaults_and_qqvip_standard():
    from app.engine.risk import default_rate_limit

    p_qq_fast = default_rate_limit("qqvip", 3000, profile="fast")
    assert p_qq_fast.sleep_sec == 0.2
    assert p_qq_fast.cdn_workers == 4
    assert p_qq_fast.batch_size == 100
    assert p_qq_fast.daily_limit == 1500
    assert p_qq_fast.max_per_run == 1500

    p_qq_high = default_rate_limit("qqvip", 3000, profile="fast", qq_daily_limit=3000)
    assert p_qq_high.daily_limit == 3000
    assert p_qq_high.max_per_run == 3000

    p_xima_fast = default_rate_limit("xima", 1800, profile="fast")
    assert p_xima_fast.sleep_sec == 0.6
    assert p_xima_fast.cdn_workers == 3
    assert p_xima_fast.max_per_run == 500

    p_qq_std = default_rate_limit("qqvip", 3000, profile="standard")
    assert p_qq_std.cdn_workers == 3
    assert p_qq_std.sleep_sec == 0.8

    p_custom = default_rate_limit("kw", 500, profile="custom", overrides={"cdn_workers": 99})
    assert p_custom.cdn_workers == 6


def test_xima_plan_free_batch_cache_and_force_refresh(tmp_env, monkeypatch):
    from app.adapters import xima as xima_mod
    from app.adapters.xima import XimalayaAdapter

    cfg, _, _, _ = tmp_env
    adapter = XimalayaAdapter(cfg)
    calls: List[str] = []

    def fake_get_json(url: str, headers=None):
        calls.append(url)
        return {
            "ret": 200,
            "data": {
                "tracksForAudioPlay": [
                    {"trackId": 101, "isPaid": False, "albumIsSample": False, "canPlay": True, "src": "//cdn/101.m4a", "duration": 300},
                    {"trackId": 102, "isPaid": False, "albumIsSample": False, "canPlay": True, "src": "https://cdn/102.mp3", "duration": 320},
                ]
            },
        }

    monkeypatch.setattr(xima_mod.legacy, "http_get_json", fake_get_json)
    base_calls: List[str] = []
    monkeypatch.setattr(
        adapter,
        "_fetch_base_info",
        lambda tid, use_auth=False, mobile_ua=False: (
            base_calls.append(tid),
            {"ret": 0, "data": {"trackInfo": {"playUrlList": []}}},
        )[1],
    )

    loaded = adapter.plan_free(["101", "102", "101"])
    assert loaded == 2
    assert len(calls) == 1
    assert "trackIds=101,102" in calls[0]

    info1 = adapter.track_url("101")
    info2 = adapter.track_url("102")
    assert info1.url == "https://cdn/101.m4a"
    assert info2.media_type == "mp3"
    assert base_calls == []

    # force_refresh invalidates cached track and hits _fetch_base_info
    with pytest.raises(RuntimeError):
        adapter.track_url("101", force_refresh=True)
    assert base_calls == ["101"]


def test_runner_concurrent_cdn_batch_and_patch_speed_api(tmp_env):
    import threading

    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    lock = threading.Lock()
    state = {"active": 0, "max_active": 0}
    barrier = threading.Barrier(3, timeout=3.0)

    def parallel_dl(url: str, dest: str) -> int:
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        try:
            barrier.wait()
        except Exception:
            pass
        Path(dest).write_bytes(b"mp3" * 2048)
        with lock:
            state["active"] -= 1
        return 6144

    runner = TaskRunner(
        db=db,
        path_guard=pg,
        config=cfg,
        download_fn=parallel_dl,
        transcode_fn=lambda src, **kw: TranscodeResult(final_path=src, file_size=6144, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
    )
    adapter = DummySource("qqvip", count=6)
    task = db.create_task(
        task_type="download",
        source="qqvip",
        album_id="Q_FAST",
        title="并发测试书",
        narrator="演播",
        output_dir=str(pg.staging_root / "并发测试书"),
        profile="fast",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 100, "cdn_workers": 3},
    )
    res = runner.run(task["id"], adapter)
    assert res["status"] == "done"
    assert res["done_episodes"] == 6
    assert state["max_active"] >= 2

    # PATCH /api/tasks/{id}/speed endpoint
    container = AppContainer(
        config=cfg,
        adapters={"kw": DummySource("kw", count=1), "xima": DummySource("xima", count=1), "qqvip": DummySource("qqvip", count=1)},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    t_slow = db.create_task(
        task_type="download",
        source="qqvip",
        album_id="Q_SPEED",
        title="在线提速测试",
        narrator="演播",
        output_dir=str(pg.staging_root / "在线提速测试"),
        profile="conservative",
        params={"sleep_sec": 4.0, "cdn_workers": 1, "skip": [1, 2], "raw_title": "原始标题"},
        status="paused",
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        resp = client.patch(f"/api/tasks/{t_slow['id']}/speed", json={"profile": "fast"})
        assert resp.status_code == 200
        updated = resp.json()["task"]
        assert updated["profile"] == "fast"
        assert updated["params"]["cdn_workers"] == 4
        assert updated["params"]["sleep_sec"] == 0.2
        assert updated["params"]["skip"] == [1, 2]
        assert updated["params"]["raw_title"] == "原始标题"

        # PUT /api/settings clamps qq_daily_limit to [500, 3000] and syncs non-finished qqvip tasks
        assert client.put("/api/settings", json={"settings": {"qq_daily_limit": 200}}).json()["settings"]["qq_daily_limit"] == 500
        assert client.put("/api/settings", json={"settings": {"qq_daily_limit": 9999}}).json()["settings"]["qq_daily_limit"] == 3000
        synced = client.get(f"/api/tasks/{t_slow['id']}").json()
        assert synced["params"]["daily_limit"] == 3000
        assert synced["params"]["max_per_run"] == 3000
        assert client.put("/api/settings", json={"settings": {"qq_daily_limit": 1500}}).json()["settings"]["qq_daily_limit"] == 1500
