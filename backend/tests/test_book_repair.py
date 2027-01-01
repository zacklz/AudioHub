from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.adapters.base import TrackInfo, TrackDownloadInfo
from app.engine.manifest import init_manifest, load_manifest, save_manifest
from app.engine.transcode import TranscodeResult
from app.main import AppContainer, create_app


@pytest.fixture
def demo(tmp_env):
    cfg, db, guard, _ = tmp_env
    cfg.update_secrets({"auth": {"api_key": "test-only"}})
    folder = guard.library_root / "sample"
    folder.mkdir()
    book = db.upsert_book(title="sample", source="xima", album_id="42", library_dir=str(folder))
    base = "/api/books/" + book["id"]
    adapter = Mock(name="platform")
    eps = [TrackInfo(id=f"t{i}", index=i, title=f"故事第{i}章") for i in range(1, 6)]
    adapter.episodes.return_value = ("故事", eps)
    adapter.track_url.side_effect = lambda tid, **kw: TrackDownloadInfo(
        url=tid, media_type="mp3", size=8192, duration_sec=90)
    m = init_manifest("xima", "42", "故事", [e.to_dict() for e in eps], [5])
    for i in (1, 4):
        f = folder / f"000{i} - 故事第{i}章.mp3"
        f.write_bytes(b"a" * 8192)
        m["episodes"][i-1].update(done=True, file=f.name, duration=8 if i == 1 else 91, size=8192)
    save_manifest(folder, m)
    container = AppContainer(config=cfg, adapters={"xima": adapter}, enable_cron=False,
                             download_fn=lambda url, dest: Path(dest).write_bytes(b"b" * 8192),
                             transcode_fn=lambda src, **kw: TranscodeResult(src, 8192, 90, False),
                             sleep_fn=lambda sec: None)
    container.scheduler.enqueue = Mock()
    with TestClient(create_app(container)) as client:
        client.headers.update({"X-API-Key": "test-only"})
        yield client, container, folder, base


def preview(client, base):
    return client.get(base + "/compare?source=xima&album_id=42")


def submit(client, base, selection):
    return client.post(base + "/repair", json=dict(source="xima", album_id="42", selection=selection))


def test_preview_auth_and_local_audio(demo):
    client, c, folder, base = demo
    client.headers.pop("X-API-Key")
    assert preview(client, base).status_code == 401
    assert client.get(base + "/listen/1").status_code == 401
    client.headers.update({"X-API-Key": "test-only"})
    original = (folder / ".manifest.json").read_bytes()
    assert client.get(base + "/listen/1").content == b"a" * 8192
    assert client.get(base + "/listen/4").status_code == 404
    assert [e["index"] for e in preview(client, base).json()["candidates"]] == [2, 3]
    assert not c.db.list_tasks() and (folder / ".manifest.json").read_bytes() == original
    file = next(folder.glob("0001*"))
    file.unlink()
    file.symlink_to(folder / ".manifest.json")
    assert client.get(base + "/listen/1").status_code == 404
    assert preview(client, base).json()["blocked"]


@pytest.mark.parametrize("manifest", [True, False])
def test_only_selected_persisted_and_no_delete(demo, manifest):
    client, c, folder, base = demo
    before = load_manifest(folder)
    if not manifest:
        (folder / ".manifest.json").unlink()
        c.db.update_book(base.split("/")[-1], source="local", album_id="")
    rows = preview(client, base).json()["candidates"]
    assert [r["index"] for r in rows] == [2, 3]
    res = submit(client, base, rows[1:])
    assert res.status_code == 201
    tid = res.json()["task_id"]
    assert submit(client, base, rows[:1]).status_code == 409
    c.scheduler.enqueue.assert_called_once_with(tid)
    a = c.adapters["xima"]
    task = c.runner.run(tid, a)
    assert task["status"] == "done" and task["total_episodes"] == 1
    assert [call.args[0] for call in a.track_url.call_args_list] == ["t3"]
    assert not list(folder.glob("0002*"))
    if manifest:
        after = load_manifest(folder)
        for i in (0, 1, 3):
            assert before["episodes"][i] == after["episodes"][i]
        assert after["episodes"][2]["done"] and after["skipped"] == [5]
    else:
        assert load_manifest(folder) is None
        assert c.db.get_book(base.split("/")[-1])["source"] == "local"
    assert client.post("/api/tasks/" + tid + "/retry", json={"episodes": [1]}).status_code == 409
    assert client.delete("/api/tasks/" + tid + "?delete_files=true").status_code == 200
    assert len(list(folder.glob("*.mp3"))) == 3


def test_stale_selection_and_skip(demo):
    client, c, folder, base = demo
    rows = preview(client, base).json()["candidates"]
    assert submit(client, base, []).status_code == 422
    assert submit(client, base, rows * 2).status_code == 409
    assert submit(client, base, [dict(rows[0], id="wrong")]).status_code == 409
    assert submit(client, base, [dict(rows[0], index=5, id="t5")]).status_code == 409
    (folder / "0002 - renamed.mp3").write_bytes(b"x" * 8192)
    assert submit(client, base, rows).status_code == 409
    assert not c.db.list_tasks()
    c.adapters["xima"].episodes.return_value[1][0].id = "changed"
    assert preview(client, base).status_code == 409


def test_recheck_after_queue(demo):
    client, c, folder, base = demo
    tid = submit(client, base, preview(client, base).json()["candidates"]).json()["task_id"]
    (folder / "0002 - renamed.mp3").write_bytes(b"x" * 8192)
    with pytest.raises(ValueError):
        c.runner.run(tid, c.adapters["xima"])
    c.adapters["xima"].track_url.assert_not_called()


def test_pause_and_resume(demo):
    client, c, folder, base = demo
    tid = submit(client, base, preview(client, base).json()["candidates"]).json()["task_id"]
    params = c.db.get_task(tid)["params"]
    params.update(max_per_run=1, sleep_sec=0)
    c.db.update_task(tid, params=params)
    adapter = c.adapters["xima"]
    assert c.runner.run(tid, adapter)["status"] == "paused"
    assert c.runner.run(tid, adapter)["status"] == "done"
    assert [call.args[0] for call in adapter.track_url.call_args_list] == ["t2", "t3"]


def test_mismatched_version_never_suggested(demo):
    client, c, folder, base = demo
    (folder / ".manifest.json").unlink()
    c.adapters["xima"].episodes.return_value[1][3].title = "其他版本"
    plan = preview(client, base).json()
    assert plan["blocked"] and not plan["candidates"]


def test_gaps_with_two_promos(demo):
    client, c, folder, base = demo
    (folder / ".manifest.json").unlink()
    for f in folder.glob("*.mp3"):
        f.unlink()
    gaps = {i for a, b in [(1282, 1293), (1300, 1332), (1483, 1488), (1495, 1512)] for i in range(a, b+1)}
    tracks = []
    for i in range(1279, 1516):
        title = f"故事 第{i-2}集"
        tracks.append(TrackInfo(id=str(i), index=i, title=title))
        if i not in gaps:
            (folder / f"{i} - {title}.mp3").write_bytes(b"a" * 5000)
    c.adapters["xima"].episodes.return_value = ("故事", tracks)
    rows = preview(client, base).json()["candidates"]
    assert len(rows) == 69 and {e["index"] for e in rows} == gaps
    assert rows[0]["title"] == "故事 第1280集"


def test_insert_one_internal_gap_not_remote_tail(demo):
    client, c, folder, base = demo
    m = load_manifest(folder)
    m["episodes"] = [m["episodes"][0], m["episodes"][3]]
    m["total"] = 2
    save_manifest(folder, m)
    c.adapters["xima"].episodes.return_value[1].append(TrackInfo(id="t6", index=6, title="new"))
    rows = preview(client, base).json()["candidates"]
    assert [e["index"] for e in rows] == [2, 3]
    tid = submit(client, base, rows[:1]).json()["task_id"]
    assert c.runner.run(tid, c.adapters["xima"])["status"] == "done"
    m = load_manifest(folder)
    assert m["total"] == 3
    assert [e["index"] for e in m["episodes"]] == [1, 2, 4]
    assert m["episodes"][1]["done"] and m["skipped"] == [5]


def test_install_rolls_back_only_new_link(demo, monkeypatch):
    from app.engine.book_repair import install_repair
    client, c, folder, base = demo
    rows = preview(client, base).json()["candidates"]
    tid = submit(client, base, rows[:1]).json()["task_id"]
    original = (folder / ".manifest.json").read_bytes()
    tmp = folder / ".repair-test"
    tmp.mkdir()
    path = tmp / "0002 - test.mp3"
    path.write_bytes(b"b" * 8192)
    tr = TranscodeResult(str(path), 8192, 90, False)
    monkeypatch.setattr("app.engine.book_repair.save_manifest", Mock(side_effect=OSError("write error")))
    with pytest.raises(OSError):
        install_repair(folder, c.db.get_task(tid), rows[0], tr)
    assert path.exists() and not (folder / path.name).exists()
    assert (folder / ".manifest.json").read_bytes() == original


def test_incremental_task_delete_never_removes_book(demo):
    client, c, folder, base = demo
    task = c.db.create_task(task_type="incremental", source="xima", album_id="42", title="test",
                            narrator="", output_dir=str(folder), params={}, profile="conservative", status="done")
    assert client.delete("/api/tasks/" + task["id"] + "?delete_files=true").status_code == 200
    assert len(list(folder.glob("*.mp3"))) == 2 and load_manifest(folder)


def test_permission_denied_pauses_without_retry_or_marking_login_expired(demo):
    from app.adapters.base import TrackPermissionDenied
    client, c, folder, base = demo
    selected = preview(client, base).json()["candidates"]
    tid = submit(client, base, selected).json()["task_id"]
    adapter = c.adapters["xima"]
    adapter.track_url.side_effect = TrackPermissionDenied("未授权")
    before = load_manifest(folder)
    health = c.db.get_all_account_health()
    task = c.runner.run(tid, adapter)
    assert task["status"] == "paused" and task["pause_reason"] == "chapter_permission"
    assert "目录编号 2" in task["last_error"]
    assert task["next_resume_at"] is None and task["failed_episodes"] == 0
    assert adapter.track_url.call_count == 1
    assert all(row["attempts"] == 0 for row in c.db.get_task_episodes(tid))
    assert not c.db.list_recoverable_tasks()
    assert c.db.get_all_account_health() == health
    assert load_manifest(folder) == before
    assert len(list(folder.glob("*.mp3"))) == 2
