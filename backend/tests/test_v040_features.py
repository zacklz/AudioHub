from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.base import AccountHealth, AlbumSummary, ProbeResult, SourceAdapter, TrackDownloadInfo, TrackInfo
from app.adapters.kw import KuwoAdapter
from app.adapters.qqvip import QqvipAdapter
from app.api.auth import _LOGIN_LIMITER
from app.engine.abs_chapters import append_abs_chapters
from app.engine.library import import_existing_library
from app.engine.manifest import load_manifest, save_manifest
from app.engine.risk import is_risk_signal
from app.engine.transcode import TranscodeResult
from app.main import AppContainer, create_app
from app.security import hash_password


class GrowableSource(SourceAdapter):
    def __init__(self, name: str = "xima", count: int = 3) -> None:
        self.name = name
        self.display_name = name
        self.count = count

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        return [
            AlbumSummary(
                id="ALB_99",
                source=self.name,
                title=f"{keyword}｜演播精选",
                narrator="测试演播",
                episode_count=self.count,
                cover_url="",
            )
        ]

    def album_detail(self, album_id: str) -> Dict[str, Any]:
        return {
            "source": self.name,
            "album_id": album_id,
            "title": "剑来｜精品有声剧",
            "narrator": "大斌",
            "cover_url": "",
            "intro": "作者：烽火戏诸侯\n大千世界，无奇不有。",
            "publish_date": "2024-05-01",
            "tags": ["玄幻", "仙侠"],
        }

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        return (
            "连载测试书",
            [TrackInfo(id=f"ep_{i}", index=i, title=f"第{i}集 章节{i}", duration_sec=600.0) for i in range(1, self.count + 1)],
        )

    def probe(self, album_id: str, sample_n: int = 3) -> ProbeResult:
        return ProbeResult(self.name, album_id, self.count, self.count, 1.0, "ok")

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        return TrackDownloadInfo(url=f"https://example/{track_id}.mp3", media_type="mp3", size=0, duration_sec=600.0)

    def account_status(self) -> AccountHealth:
        return AccountHealth(self.name, "ok", "ok")


def test_p0_security_hardening_and_risk_keyword_and_kw_stub(tmp_env, monkeypatch):
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets(
        {
            "auth": {
                "username": "secret_owner",
                "password_hash": hash_password("InitPass123"),
                "initialized_by_user": True,
            }
        }
    )

    # 1. Risk keyword '1001' must NOT match file size 1001B, MUST match ret=1001
    assert not is_risk_signal("文件过小(1001B)")
    assert is_risk_signal("baseInfo ret=1001 msg=系统繁忙")

    # 2. Kuwo 6s placeholder audio check
    kw = KuwoAdapter(cfg)
    from app.adapters import kw as kw_mod

    monkeypatch.setattr(kw_mod.legacy, "probe_duration", lambda p: 6.1)
    with pytest.raises(RuntimeError, match="占位试听"):
        kw.verify_file("/tmp/fake.mp3", TrackDownloadInfo(url="http://x", media_type="mp3", duration_sec=600.0))

    # 3. Auth status does NOT leak username; credentials change rotates session_secret (old cookie invalidated)
    #    and spoofed X-Forwarded-For from non-proxy peer cannot bypass rate limiter
    container = AppContainer(
        config=cfg,
        adapters={"xima": GrowableSource("xima"), "qqvip": GrowableSource("qqvip"), "kw": GrowableSource("kw")},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    app = create_app(container)
    with TestClient(app) as client1, TestClient(app) as client2:
        st = client1.get("/api/auth/status").json()
        assert st["needs_setup"] is False
        assert st["username_hint"] == ""

        _LOGIN_LIMITER.reset("testclient")
        assert client1.post("/api/auth/login", json={"username": "secret_owner", "password": "InitPass123"}).status_code == 200
        assert client2.post("/api/auth/login", json={"username": "secret_owner", "password": "InitPass123"}).status_code == 200
        assert client2.get("/api/auth/me").status_code == 200

        # Change password on client1 -> rotates session_secret -> client2's old cookie MUST be 401!
        r_upd = client1.post(
            "/api/auth/credentials",
            json={"current_password": "InitPass123", "new_password": "NewPass456"},
        )
        assert r_upd.status_code == 200
        assert client1.get("/api/auth/me").status_code == 200
        assert client2.get("/api/auth/me").status_code == 401

        # Spoofed X-Forwarded-For from untrusted testclient still hits same rate-limit bucket
        _LOGIN_LIMITER.reset("testclient")
        for i in range(5):
            r = client2.post(
                "/api/auth/login",
                json={"username": "secret_owner", "password": "wrong"},
                headers={"X-Forwarded-For": f"203.0.113.{i + 1}"},
            )
            assert r.status_code in (401, 429)
        assert (
            client2.post(
                "/api/auth/login",
                json={"username": "secret_owner", "password": "NewPass456"},
                headers={"X-Forwarded-For": "198.51.100.99"},
            ).status_code
            == 429
        )
        _LOGIN_LIMITER.reset("testclient")

        # 4. Retry on path outside writable library_root is blocked (403)
        ext_book = pg.media_root / "外部目录" / "外部书 - 演播"
        ext_book.mkdir(parents=True, exist_ok=True)
        ep_f = ext_book / "0001 - 第一集.mp3"
        ep_f.write_bytes(b"mp3" * 2048)
        t_ext = db.create_task(
            task_type="download",
            source="xima",
            album_id="100",
            title="外部书",
            narrator="演播",
            output_dir=str(ext_book),
            profile="conservative",
            params={},
            status="done",
        )
        r_retry = client1.post(f"/api/tasks/{t_ext['id']}/retry", json={"episodes": [1]})
        assert r_retry.status_code == 403
        assert ep_f.is_file()  # File untouched!


def test_qqvip_catalog_merge_and_multi_callback_safe(tmp_env):
    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"qqvip": {"musicid": "123", "musickey": "abc", "loginType": "1"}})
    albums = {
        "A1": [{"songInfo": {"mid": "m1", "index_album": 1, "name": "ep1", "file": {"size_128mp3": 4096}}}],
        "A2": [{"songInfo": {"mid": "m2", "index_album": 1, "name": "ep2", "file": {"size_128mp3": 4096}}}],
    }

    def fake_musicu(body):
        if "AlbumSongList" in body:
            mid = body["AlbumSongList"]["param"]["albumMid"]
            return {"AlbumSongList": {"data": {"songList": albums[mid], "totalNum": 1}}}
        return {
            "music.vkey.GetVkey.UrlGetVkey": {
                "code": 0,
                "data": {"sip": ["https://cdn/"], "midurlinfo": [{"songmid": "m1", "purl": "m1.mp3"}]},
            }
        }

    qq = QqvipAdapter(cfg, musicu_fn=fake_musicu)
    qq.episodes("A1")
    qq.episodes("A2")
    # Loading A2 must NOT wipe A1 from _catalog!
    counts: List[int] = []
    cid1 = qq.add_fetch_callback(lambda n: counts.append(n))
    cid2 = qq.add_fetch_callback(lambda n: counts.append(n))
    qq.remove_fetch_callback(cid2)
    info = qq.track_url("m1")
    assert info.url == "https://cdn/m1.mp3"
    assert counts == [1]
    qq.remove_fetch_callback(cid1)


def test_p1_library_import_manual_finalize_and_subscription_incremental(tmp_env):
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    # Existing library book with 2 episodes in .manifest.json
    lib_dir = pg.library_root / "青山 - 测试演播"
    lib_dir.mkdir(parents=True, exist_ok=True)
    for i in (1, 2):
        (lib_dir / f"{i:04d} - 第{i}集 章节{i}.mp3").write_bytes(b"mp3" * 2048)
    save_manifest(
        lib_dir,
        {
            "source": "xima",
            "album_id": "ALB_QS",
            "title": "青山",
            "total": 2,
            "episodes": [
                {"id": "ep_1", "index": 1, "title": "第1集 章节1", "file": "0001 - 第1集 章节1.mp3", "size": 6144, "done": True, "attempts": 1},
                {"id": "ep_2", "index": 2, "title": "第2集 章节2", "file": "0002 - 第2集 章节2.mp3", "size": 6144, "done": True, "attempts": 1},
            ],
        },
    )

    # Staging book for manual finalize test
    stg_dir = pg.staging_root / "手动入库书 - 演播"
    stg_dir.mkdir(parents=True, exist_ok=True)
    (stg_dir / "0001 - 第一集.mp3").write_bytes(b"mp3" * 2048)
    save_manifest(
        stg_dir,
        {
            "source": "kw",
            "album_id": "KW_1",
            "title": "手动入库书",
            "total": 1,
            "episodes": [{"id": "k1", "index": 1, "title": "第一集", "file": "0001 - 第一集.mp3", "size": 6144, "done": True}],
        },
    )

    src = GrowableSource("xima", count=3)  # Platform now has 3 episodes (+1 new!)
    container = AppContainer(
        config=cfg,
        adapters={"xima": src, "qqvip": GrowableSource("qqvip"), "kw": GrowableSource("kw")},
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"mp3" * 2048), 6144)[1],
        transcode_fn=lambda s, **kw: TranscodeResult(final_path=s, file_size=6144, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200

        # 1. Import existing library (read-only, idempotent; both dirs live in unified /听书)
        imp = client.post("/api/books/import").json()
        assert imp["scanned"] == 2
        assert imp["imported"] == 2
        qs_book = next(b for b in imp["books"] if b["album_id"] == "ALB_QS")
        book_id = qs_book["id"]
        assert qs_book["source"] == "xima"
        assert qs_book["album_id"] == "ALB_QS"

        # Enable subscription & check for updates -> enqueues in-place incremental task
        assert client.patch(f"/api/books/{book_id}", json={"is_subscribed": True}).status_code == 200
        chk = client.post(f"/api/subscriptions/{book_id}/check").json()
        assert chk["new_count"] == 1
        assert chk["enqueued"] is True
        task_id = chk["task_id"]

        # Wait briefly for incremental task to finish in-place inside library_root
        import time

        for _ in range(60):
            t = client.get(f"/api/tasks/{task_id}").json()
            if t["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        t_final = client.get(f"/api/tasks/{task_id}").json()
        assert t_final["status"] == "done"
        assert t_final["done_episodes"] == 3
        assert (lib_dir / "0003 - 第3集 章节3.mp3").is_file()
        m_after = load_manifest(lib_dir)
        assert m_after and m_after["total"] == 3

        # 2. Manual finalize is idempotent in unified /听书 root and registers in books table
        fin = client.post("/api/downloads/手动入库书 - 演播/finalize")
        assert fin.status_code == 200
        assert (pg.library_root / "手动入库书 - 演播" / "0001 - 第一集.mp3").is_file()
        assert db.get_book_by_dir(str(pg.library_root / "手动入库书 - 演播")) is not None


def test_local_scraper_hardlink_move_copy_and_flv_support(tmp_env):
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    # Prepare an external audiobook directory (supports hardlink, move, copy; also test .flv recognition)
    ext_book = pg.media_root / "外部下载" / "剑来 - 大斌播讲"
    ext_book.mkdir(parents=True, exist_ok=True)
    f1 = ext_book / "02_第二集.flv"
    f2 = ext_book / "10_第十集.mp3"
    f3 = ext_book / "00_片花预告.mp3"
    for f in (f1, f2, f3):
        f.write_bytes(b"ext-audio-data" * 512)

    # Prepare another local folder for move & copy verification
    other_book = pg.media_root / "其他有声书" / "凡人修仙传"
    other_book.mkdir(parents=True, exist_ok=True)
    o1 = other_book / "ep01.mp3"
    o2 = other_book / "ep02.mp3"
    o1.write_bytes(b"other-audio-1" * 512)
    o2.write_bytes(b"other-audio-2" * 512)

    container = AppContainer(
        config=cfg,
        adapters={"xima": GrowableSource("xima"), "qqvip": GrowableSource("qqvip"), "kw": GrowableSource("kw")},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200

        # Browse root -> universal shortcuts only (听书目录, 媒体根目录)
        br = client.get("/api/scraper/browse").json()
        labels = [s["label"] for s in br["shortcuts"]]
        assert "听书目录" in labels and "媒体根目录" in labels
        assert not any("PT" in lb for lb in labels)

        # Scan external dir -> natural sort + .flv recognized + all modes allowed
        sc = client.post("/api/scraper/scan", json={"path": "外部下载/剑来 - 大斌播讲"}).json()
        assert "hardlink" in sc["allowed_modes"]
        assert "move" in sc["allowed_modes"]
        assert "copy" in sc["allowed_modes"]
        assert [f["name"] for f in sc["files"]] == ["00_片花预告.mp3", "02_第二集.flv", "10_第十集.mp3"]
        assert sc["non_mp3_count"] == 1
        assert sc["files"][0]["skip_candidate"] is True

        # Online metadata match
        mt = client.post("/api/scraper/match", json={"keyword": "剑来", "src": "xima"}).json()
        assert len(mt["candidates"]) == 1
        md = client.get("/api/scraper/match-detail/xima/ALB_99").json()
        assert md["title"] == "剑来"
        assert md["author"] == "烽火戏诸侯"

        # Hardlink organize -> same inode, original files intact, metadata.json written, embed_tags skipped!
        hl = client.post(
            "/api/scraper/execute",
            json={
                "source_rel": "外部下载/剑来 - 大斌播讲",
                "mode": "hardlink",
                "title": "剑来",
                "narrator": "大斌",
                "author": "烽火戏诸侯",
                "pub_year": "2024",
                "intro": "大千世界，无奇不有。",
                "source": "xima",
                "album_id": "ALB_99",
                "selected_files": [
                    {"rel_path": "02_第二集.flv", "title": "第二集"},
                    {"rel_path": "10_第十集.mp3", "title": "第十集"},
                ],
                "embed_tags": True,
            },
        )
        assert hl.status_code == 200
        hl_data = hl.json()
        assert hl_data["processed_count"] == 2
        assert hl_data["tags_skipped_for_hardlink"] is True
        dst_pt = pg.library_root / "剑来 - 大斌"
        dst_ep1 = dst_pt / "0001 - 第二集.flv"
        assert dst_ep1.is_file()
        assert os.stat(dst_ep1).st_ino == os.stat(f1).st_ino  # True hardlink!
        assert f1.is_file() and f2.is_file() and f3.is_file()  # PT untouched!
        assert (dst_pt / "metadata.json").is_file()
        assert (dst_pt / "description.txt").is_file()

        # Copy mode on non-PT directory preserves originals
        cp = client.post(
            "/api/scraper/execute",
            json={
                "source_rel": "其他有声书/凡人修仙传",
                "mode": "copy",
                "title": "凡人修仙传",
                "narrator": "桑梓",
                "selected_files": [{"rel_path": "ep01.mp3", "title": "第1集"}],
                "embed_tags": False,
            },
        )
        assert cp.status_code == 200
        assert (pg.library_root / "凡人修仙传 - 桑梓" / "0001 - 第1集.mp3").is_file()
        assert o1.is_file()

        # Move mode on non-PT directory moves file cleanly
        mv = client.post(
            "/api/scraper/execute",
            json={
                "source_rel": "其他有声书/凡人修仙传",
                "mode": "move",
                "title": "凡人修仙传搬迁版",
                "narrator": "桑梓",
                "selected_files": [{"rel_path": "ep02.mp3", "title": "第2集"}],
                "embed_tags": False,
            },
        )
        assert mv.status_code == 200
        assert (pg.library_root / "凡人修仙传搬迁版 - 桑梓" / "0001 - 第2集.mp3").is_file()
        assert not o2.exists()


def test_p3_abs_chapter_append_backs_up_and_never_rescans(tmp_path):
    calls: List[Tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url.path), request.content.decode("utf-8") if request.content else ""))
        if request.method == "GET" and request.url.path == "/api/items/li_123":
            return httpx.Response(
                200,
                json={
                    "id": "li_123",
                    "media": {
                        "chapters": [{"id": 0, "start": 0.0, "end": 300.0, "title": "旧第1章"}],
                        "audioFiles": [
                            {"index": 1, "duration": 300.0, "metadata": {"filename": "0001 - 第1集.mp3"}},
                            {"index": 2, "duration": 420.5, "metadata": {"filename": "0002 - 第2集 新章.mp3"}},
                            {"index": 3, "duration": 200.0, "metaTags": {"tagTitle": "第3集 标题"}},
                        ],
                    },
                },
            )
        if request.method == "POST" and request.url.path == "/api/items/li_123/chapters":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        res = append_abs_chapters(
            "http://abs.local:3030",
            "tok_secret",
            "li_123",
            backup_dir=tmp_path / "abs_backups",
            http_client=client,
        )
    assert res["updated"] is True
    assert res["old_count"] == 1
    assert res["new_count"] == 3
    assert res["added"] == 2
    assert Path(res["backup_file"]).is_file()
    # Verify NEVER triggered any library scan
    assert not any("scan" in path for _, path, _ in calls)
    posted = json.loads([body for m, p, body in calls if m == "POST" and p.endswith("/chapters")][0])
    assert posted["chapters"][0]["title"] == "旧第1章"
    assert posted["chapters"][1] == {"id": 1, "start": 300.0, "end": 720.5, "title": "第2集 新章"}
    assert posted["chapters"][2] == {"id": 2, "start": 720.5, "end": 920.5, "title": "第3集 标题"}


def test_account_health_auto_check_alerts_dedup_and_recovery(tmp_env):
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    class FlipHealthSource(GrowableSource):
        def __init__(self, name: str) -> None:
            super().__init__(name=name)
            self.cur_status = "ok"
            self.cur_msg = "正常"

        def account_status(self) -> AccountHealth:
            return AccountHealth(self.name, self.cur_status, self.cur_msg)

    xm = FlipHealthSource("xima")
    qq = FlipHealthSource("qqvip")
    kw = FlipHealthSource("kw")
    kw.cur_status = "anonymous_ok"

    container = AppContainer(
        config=cfg,
        adapters={"xima": xm, "qqvip": qq, "kw": kw},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )

    # 1. Initial healthy check -> no alerts
    r0 = container.scheduler.check_accounts_health(now_ts=1000.0)
    assert r0["alerts_sent"] == 0

    # 2. xima transitions ok -> expired -> emits account.expired alert
    xm.cur_status = "expired"
    xm.cur_msg = "cookie 已失效"
    r1 = container.scheduler.check_accounts_health(now_ts=2000.0)
    assert r1["alerts_sent"] == 1
    ev1 = db.list_events(limit=5, event_type="account.expired")
    assert len(ev1) == 1
    assert ev1[0]["payload"]["source"] == "xima"

    # 3. Repeated check 1 hour later while still expired -> deduped (no spam!)
    r2 = container.scheduler.check_accounts_health(now_ts=5600.0)
    assert r2["alerts_sent"] == 0

    # 4. 13 hours later still expired -> reminder alert fires
    r3 = container.scheduler.check_accounts_health(now_ts=2000.0 + 13 * 3600)
    assert r3["alerts_sent"] == 1

    # 5. Recovery expired -> ok -> emits account.recovered
    xm.cur_status = "ok"
    xm.cur_msg = "已恢复"
    r4 = container.scheduler.check_accounts_health(now_ts=2000.0 + 14 * 3600)
    assert r4["alerts_sent"] == 0
    ev_rec = db.list_events(limit=5, event_type="account.recovered")
    assert len(ev_rec) == 1

    # 6. Settings API clamps account_health_check_hours to [0, 168] and sources exposes it
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        assert client.put("/api/settings", json={"settings": {"account_health_check_hours": 3}}).json()["settings"]["account_health_check_hours"] == 3
        assert client.get("/api/sources").json()["health_check_hours"] == 3
        assert client.put("/api/settings", json={"settings": {"account_health_check_hours": 999}}).json()["settings"]["account_health_check_hours"] == 168
        assert client.put("/api/settings", json={"settings": {"account_health_check_hours": -5}}).json()["settings"]["account_health_check_hours"] == 0


def test_qqvip_audiobook_search_prefers_st15_and_falls_back_to_st2(tmp_env):
    cfg, _, _, _ = tmp_env
    cfg.update_secrets({"qqvip": {"musicid": "998877", "musickey": "Q_H_L_testkey", "loginType": "1"}})
    called: List[Tuple[str, int, str]] = []
    flaky_once = {"hit": False}

    def fake_musicu(body):
        method = body["req"]["method"]
        st = body["req"]["param"]["search_type"]
        authst = str((body.get("comm") or {}).get("authst") or "")
        called.append((method, st, authst))
        if body["req"]["param"]["query"] == "青山" and method == "DoSearchForQQMusicMobile" and st == 15:
            if not flaky_once["hit"]:
                flaky_once["hit"] = True
                return {"req": {"code": 2001, "data": {"body": {"item_audio": []}}}}
            return {
                "req": {
                    "code": 0,
                    "data": {
                        "body": {
                            "item_audio": [
                                {
                                    "albummid": "002Wzygm2S5YBb",
                                    "name": "<em>青山</em>丨头陀渊演播｜多人有声剧",
                                    "singer": "头陀渊讲故事",
                                    "song_num": 1400,
                                    "publish_date": "2025-10-20",
                                    "pic": "http://y.gtimg.cn/music/photo_new/T002R180x180M000002Wzygm2S5YBb_2.jpg",
                                    "audio_play": {"play_num": 8257606},
                                    "custom_info": {"audio_fav_cnt": "3806"},
                                }
                            ]
                        }
                    },
                }
            }
        if body["req"]["param"]["query"] == "纯音乐专辑" and method == "DoSearchForQQMusicDesktop" and st == 2:
            return {
                "req": {
                    "code": 0,
                    "data": {
                        "body": {
                            "album": {
                                "list": [
                                    {
                                        "albumMID": "00fallback",
                                        "albumName": "纯音乐专辑",
                                        "singerName": "歌手A",
                                        "song_count": 10,
                                    }
                                ]
                            }
                        }
                    },
                }
            }
        return {"req": {"code": 0, "data": {"body": {"item_audio": [], "album": {"list": []}}}}}

    qq = QqvipAdapter(cfg, musicu_fn=fake_musicu)
    res1 = qq.search("青山")
    assert len(res1) == 1
    assert res1[0].id == "002Wzygm2S5YBb"
    assert res1[0].title == "青山丨头陀渊演播｜多人有声剧"
    assert res1[0].episode_count == 1400
    assert res1[0].play_count == 8257606
    assert res1[0].cover_url.startswith("https://")
    # Retried code=2001 on mobile st=15 and sent logged-in authst
    assert called == [
        ("DoSearchForQQMusicMobile", 15, "Q_H_L_testkey"),
        ("DoSearchForQQMusicMobile", 15, "Q_H_L_testkey"),
    ]

    called.clear()
    res2 = qq.search("纯音乐专辑")
    assert len(res2) == 1
    assert res2[0].id == "00fallback"
    assert [(m, st) for m, st, _ in called] == [
        ("DoSearchForQQMusicMobile", 15),
        ("DoSearchForQQMusicDesktop", 15),
        ("DoSearchForQQMusicDesktop", 2),
    ]


def test_account_vip_info_parsing_and_persistence(tmp_env, monkeypatch):
    from app.adapters.legacy_audioget import audioget as legacy
    from app.adapters.xima import XimalayaAdapter

    cfg, db, _, _ = tmp_env
    cfg.update_secrets(
        {
            "auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True},
            "qqvip": {"musicid": "12345", "musickey": "Q_H_L_fake", "loginType": "1"},
            "ximalaya": {"cookie": "1&_token=fake_token_val"},
        }
    )

    def fake_qq_musicu(body):
        return {
            "req": {"code": 0, "data": {"info": {"nick": "小刘忙"}}},
            "vip": {
                "code": 0,
                "data": {
                    "svip": 1,
                    "send": "2027-07-07",
                    "identity": {
                        "vip": 1,
                        "level": 3,
                        "overdate": "2027-07-07 11:37:18",
                        "HugeVip": 1,
                        "HugeVipEnd": "2027-07-07 11:37:18",
                        "LMFlag": 1,
                        "LMEnd": "2027-07-07 11:37:18",
                    },
                },
            },
        }

    qq = QqvipAdapter(cfg, musicu_fn=fake_qq_musicu)
    qh = qq.account_status()
    assert qh.status == "ok"
    assert qh.extra["nickname"] == "小刘忙"
    assert qh.extra["is_vip"] is True
    assert qh.extra["vip_type"] == "超级会员 SVIP"
    assert qh.extra["vip_level"] == 3
    assert qh.extra["vip_expire_at"] == "2027-07-07"
    assert qh.extra["vip_tags"] == ["听书会员"]

    # Ximalaya non-VIP logged-in account should stay ok & report 普通用户 instead of falsely expired
    xm = XimalayaAdapter(cfg)
    monkeypatch.setattr(
        legacy,
        "http_get_json",
        lambda url, headers, timeout=15: {
            "ret": 200,
            "data": {"uid": 888, "nickname": "喜马测试号", "isVip": False},
        },
    )
    monkeypatch.setattr(xm, "track_url", lambda tid, force_refresh=False: (_ for _ in ()).throw(RuntimeError("playUrlList 为空")))
    xh = xm.account_status()
    assert xh.status == "ok"
    assert xh.extra["nickname"] == "喜马测试号"
    assert xh.extra["is_vip"] is False
    assert xh.extra["vip_type"] == "普通用户"

    # Persist via check_accounts_health and read back via GET /api/sources
    container = AppContainer(
        config=cfg,
        adapters={"xima": xm, "qqvip": qq, "kw": GrowableSource("kw")},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        assert client.post("/api/sources/check-health").status_code == 200
        sr = client.get("/api/sources").json()["sources"]
        by_name = {s["name"]: s for s in sr}
        assert by_name["qqvip"]["health"]["extra"]["vip_type"] == "超级会员 SVIP"
        assert by_name["qqvip"]["health"]["extra"]["vip_expire_at"] == "2027-07-07"
        assert by_name["xima"]["health"]["extra"]["nickname"] == "喜马测试号"
        assert by_name["xima"]["health"]["extra"]["vip_type"] == "普通用户"


def test_scraper_inplace_rescrape_requires_overwrite_confirm_and_syncs_manifest(tmp_env):
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    lib_book = pg.library_root / "余罪老名 - 旧演播"
    lib_book.mkdir(parents=True, exist_ok=True)
    (lib_book / "01_初遇.mp3").write_bytes(b"audio1" * 512)
    (lib_book / "02_卧底.mp3").write_bytes(b"audio2" * 512)
    (lib_book / "metadata.json").write_text(json.dumps({"title": "旧书名"}, ensure_ascii=False), encoding="utf-8")
    save_manifest(
        lib_book,
        {
            "source": "xima",
            "album_id": "OLD_1",
            "title": "旧书名",
            "total": 2,
            "episodes": [
                {"id": "1", "index": 1, "title": "初遇", "file": "01_初遇.mp3", "done": True},
                {"id": "2", "index": 2, "title": "卧底", "file": "02_卧底.mp3", "done": True},
            ],
        },
    )

    container = AppContainer(
        config=cfg,
        adapters={"xima": GrowableSource("xima"), "qqvip": GrowableSource("qqvip"), "kw": GrowableSource("kw")},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        scan = client.post("/api/scraper/scan", json={"path": "听书/余罪老名 - 旧演播"}).json()
        assert scan["is_in_library"] is True
        assert scan["has_existing_scrape"] is True
        assert "metadata.json" in scan["existing_scrape_files"]
        assert scan["allowed_modes"] == ["inplace"]
        assert scan["default_mode"] == "inplace"

        payload = {
            "source_rel": "听书/余罪老名 - 旧演播",
            "mode": "inplace",
            "title": "余罪",
            "narrator": "光合积木",
            "author": "常书欣",
            "pub_year": "2020",
            "intro": "刑侦经典",
            "source": "xima",
            "album_id": "NEW_99",
            "selected_files": [
                {"rel_path": "01_初遇.mp3", "title": "第1集 初遇"},
                {"rel_path": "02_卧底.mp3", "title": "第2集 卧底"},
            ],
            "embed_tags": False,
        }
        # Without overwrite=True -> 409 conflict requiring user confirmation
        r_block = client.post("/api/scraper/execute", json=payload)
        assert r_block.status_code == 409

        # With overwrite=True -> re-scrapes in place, renames folder/files, syncs manifest & metadata
        r_ok = client.post("/api/scraper/execute", json={**payload, "overwrite": True})
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["target_folder"] == "余罪 - 光合积木"
        assert body["processed_count"] == 2
        new_dir = pg.library_root / "余罪 - 光合积木"
        assert new_dir.is_dir()
        assert not lib_book.exists()
        meta_after = json.loads((new_dir / "metadata.json").read_text(encoding="utf-8"))
        assert meta_after["title"] == "余罪"
        assert meta_after["authors"] == ["常书欣"]
        mf_after = load_manifest(new_dir)
        assert mf_after and mf_after["episodes"][0]["file"].startswith("0001 - ")


def test_scraper_transcode_mp3_and_async_jobs(tmp_env):
    import time
    from app.engine.scraper import execute_scrape_organize

    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    src_dir = pg.media_root / "待转码书"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "01_第一集.m4a").write_bytes(b"m4a-data" * 512)
    (src_dir / "02_第二集.mp3").write_bytes(b"mp3-data" * 512)

    # 1. Hardlink + transcode_mp3 must be rejected (cannot hardlink & transcode)
    with pytest.raises(ValueError):
        execute_scrape_organize(
            path_guard=pg,
            db=db,
            settings=cfg.get_settings(),
            source_rel="待转码书",
            mode="hardlink",
            title="转码测试",
            selected_files=[{"rel_path": "01_第一集.m4a", "title": "第一集"}],
            transcode_mp3=True,
        )

    # 2. Copy + transcode_mp3 converts only non-MP3 (.m4a -> .mp3) and skips .mp3
    converted_inputs: List[str] = []

    def fake_tc(path: str, *, max_kbps: int = 320, enable_transcode: bool = True):
        converted_inputs.append(Path(path).name)
        dst = Path(path).with_suffix(".mp3")
        dst.write_bytes(b"converted-mp3" * 256)
        Path(path).unlink()
        return TranscodeResult(final_path=str(dst), file_size=dst.stat().st_size, duration_sec=300.0, transcoded=True)

    progress_events: List[Tuple[int, int]] = []
    res = execute_scrape_organize(
        path_guard=pg,
        db=db,
        settings=cfg.get_settings(),
        source_rel="待转码书",
        mode="copy",
        title="转码测试",
        narrator="演播甲",
        selected_files=[
            {"rel_path": "01_第一集.m4a", "title": "第一集"},
            {"rel_path": "02_第二集.mp3", "title": "第二集"},
        ],
        transcode_mp3=True,
        transcode_fn=fake_tc,
        progress_cb=lambda d, t, fn: progress_events.append((d, t)),
    )
    assert res["processed_count"] == 2
    assert res["transcoded_count"] == 1
    assert len(converted_inputs) == 1 and converted_inputs[0].endswith(".m4a")
    assert progress_events == [(1, 2), (2, 2)]
    out_dir = pg.library_root / "转码测试 - 演播甲"
    assert (out_dir / "0001 - 第一集.mp3").is_file()
    assert (out_dir / "0002 - 第二集.mp3").is_file()

    # 3. Async /api/scraper/jobs enforces synchronous 409 preflight & completes cleanly when overwrite=True
    container = AppContainer(
        config=cfg,
        adapters={"xima": GrowableSource("xima"), "qqvip": GrowableSource("qqvip"), "kw": GrowableSource("kw")},
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        job_payload = {
            "source_rel": "待转码书",
            "mode": "copy",
            "title": "转码测试",
            "narrator": "演播甲",
            "selected_files": [{"rel_path": "02_第二集.mp3", "title": "第二集"}],
            "transcode_mp3": False,
        }
        assert client.post("/api/scraper/jobs", json=job_payload).status_code == 409
        r_job = client.post("/api/scraper/jobs", json={**job_payload, "overwrite": True})
        assert r_job.status_code == 200
        jid = r_job.json()["job_id"]
        final_j = {}
        for _ in range(60):
            final_j = client.get(f"/api/scraper/jobs/{jid}").json()
            if final_j["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert final_j["status"] == "done"
        assert final_j["result"]["processed_count"] == 1


def test_create_task_with_auto_subscribe_registers_subscribed_book(tmp_env):
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    container = AppContainer(
        config=cfg,
        adapters={"xima": GrowableSource("xima", 2), "qqvip": GrowableSource("qqvip", 2), "kw": GrowableSource("kw", 2)},
        download_fn=lambda url, dest: (Path(dest).write_bytes(b"mp3" * 2048), 6144)[1],
        transcode_fn=lambda s, **kw: TranscodeResult(final_path=s, file_size=6144, duration_sec=600.0, transcoded=False),
        sleep_fn=lambda s: None,
        enable_cron=False,
    )
    with TestClient(create_app(container)) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "pass123456"}).status_code == 200
        # Hold scheduler dispatch so we can inspect immediate book registration
        container.scheduler.enqueue = lambda tid: None  # type: ignore[method-assign]
        res = client.post(
            "/api/tasks",
            json={
                "task_type": "download",
                "source": "qqvip",
                "album_id": "00HOTSERIAL1",
                "title": "热门连载大作",
                "narrator": "头陀渊",
                "profile": "fast",
                "auto_subscribe": True,
            },
        )
        assert res.status_code == 200
        t = res.json()
        assert t["book_id"]
        assert t["params"]["auto_subscribe"] is True
        bk = db.get_book(t["book_id"])
        assert bk is not None
        assert bk["is_subscribed"] is True
        assert bk["source"] == "qqvip"
        assert bk["album_id"] == "00HOTSERIAL1"





