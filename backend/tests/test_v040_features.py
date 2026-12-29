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

        # 4. Retry on finalized library task is blocked (protects library files from deletion)
        lib_book = pg.library_root / "已入库保护书 - 演播"
        lib_book.mkdir(parents=True, exist_ok=True)
        ep_f = lib_book / "0001 - 第一集.mp3"
        ep_f.write_bytes(b"mp3" * 2048)
        save_manifest(
            lib_book,
            {
                "source": "xima",
                "album_id": "100",
                "title": "已入库保护书",
                "total": 1,
                "episodes": [{"id": "1", "index": 1, "title": "第一集", "file": ep_f.name, "size": ep_f.stat().st_size, "done": True}],
            },
        )
        t_lib = db.create_task(
            task_type="download",
            source="xima",
            album_id="100",
            title="已入库保护书",
            narrator="演播",
            output_dir=str(lib_book),
            profile="conservative",
            params={},
            status="done",
        )
        r_retry = client1.post(f"/api/tasks/{t_lib['id']}/retry", json={"episodes": [1]})
        assert r_retry.status_code == 400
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

        # 1. Import existing library (read-only, idempotent)
        imp = client.post("/api/books/import").json()
        assert imp["scanned"] == 1
        assert imp["imported"] == 1
        book_id = imp["books"][0]["id"]
        assert imp["books"][0]["source"] == "xima"
        assert imp["books"][0]["album_id"] == "ALB_QS"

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

        # 2. Manual finalize from staging -> library
        fin = client.post("/api/downloads/手动入库书 - 演播/finalize")
        assert fin.status_code == 200
        assert (pg.library_root / "手动入库书 - 演播" / "0001 - 第一集.mp3").is_file()
        assert not stg_dir.exists()


def test_local_scraper_hardlink_move_copy_and_pt_protection(tmp_env):
    cfg, db, pg, _ = tmp_env
    cfg.update_secrets({"auth": {"username": "admin", "password_hash": hash_password("pass123456"), "initialized_by_user": True}})

    # Prepare a PT audiobook directory (MUST be read-only for move, hardlink allowed without mutating inode)
    pt_book = pg.pt_root / "剑来 - 大斌播讲"
    pt_book.mkdir(parents=True, exist_ok=True)
    f1 = pt_book / "02_第二集.mp3"
    f2 = pt_book / "10_第十集.mp3"
    f3 = pt_book / "00_片花预告.mp3"
    for f in (f1, f2, f3):
        f.write_bytes(b"pt-audio-data" * 512)

    # Prepare a non-PT local folder (move & copy both allowed)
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

        # Browse root & PT dir
        br = client.get("/api/scraper/browse").json()
        assert any(s["label"] == "PT 有声书目录" for s in br["shortcuts"])

        # Scan PT dir -> natural sort puts 00_片花, 02_第二集, 10_第十集; move NOT in allowed_modes
        sc = client.post("/api/scraper/scan", json={"path": "PT下载/有声书/剑来 - 大斌播讲"}).json()
        assert sc["is_pt_protected"] is True
        assert "move" not in sc["allowed_modes"]
        assert "hardlink" in sc["allowed_modes"]
        assert [f["name"] for f in sc["files"]] == ["00_片花预告.mp3", "02_第二集.mp3", "10_第十集.mp3"]
        assert sc["files"][0]["skip_candidate"] is True

        # Online metadata match
        mt = client.post("/api/scraper/match", json={"keyword": "剑来", "src": "xima"}).json()
        assert len(mt["candidates"]) == 1
        md = client.get("/api/scraper/match-detail/xima/ALB_99").json()
        assert md["title"] == "剑来"
        assert md["author"] == "烽火戏诸侯"

        # Attempting MOVE on PT directory MUST fail 403!
        bad_move = client.post(
            "/api/scraper/execute",
            json={
                "source_rel": "PT下载/有声书/剑来 - 大斌播讲",
                "mode": "move",
                "title": "剑来",
                "narrator": "大斌",
                "selected_files": [{"rel_path": "02_第二集.mp3", "title": "第二集"}],
            },
        )
        assert bad_move.status_code == 403

        # Hardlink organize PT directory -> same inode, original PT files intact, metadata.json written, embed_tags skipped!
        hl = client.post(
            "/api/scraper/execute",
            json={
                "source_rel": "PT下载/有声书/剑来 - 大斌播讲",
                "mode": "hardlink",
                "title": "剑来",
                "narrator": "大斌",
                "author": "烽火戏诸侯",
                "pub_year": "2024",
                "intro": "大千世界，无奇不有。",
                "source": "xima",
                "album_id": "ALB_99",
                "selected_files": [
                    {"rel_path": "02_第二集.mp3", "title": "第二集"},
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
        dst_ep1 = dst_pt / "0001 - 第二集.mp3"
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
