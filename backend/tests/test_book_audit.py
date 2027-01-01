from copy import deepcopy
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.adapters.base import TrackInfo
from app.engine.book_audit import audit_book
from app.engine.manifest import init_manifest, merge_new_episodes, save_manifest
from app.engine.subscriptions import check_all_subscriptions
from app.main import AppContainer, create_app


def chapter(i, **values):
    return dict({"index": i, "id": str(i), "file": f"{i}.mp3", "done": True, "size": 5000}, **values)


def test_audit_read_only_gaps_skips_duplicates_and_duration(tmp_path):
    rows = [chapter(1), chapter(4, duration=6), chapter(5, done=False), chapter(4)]
    save_manifest(tmp_path, {"episodes": rows, "skipped": [2]})
    (tmp_path / "4.mp3").write_bytes(b"x" * 6000)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    report = audit_book(tmp_path)
    assert report["status"] == "review" and report["checked"] == 4
    assert {i["kind"] for i in report["issues"]} == {
        "gap", "missing", "pending", "short", "size", "duplicate", "order", "shared_file"
    }
    assert [i["index"] for i in report["issues"] if i["kind"] == "gap"] == [3]
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_audit_rejects_paths_outside_book(tmp_path):
    folder = tmp_path / "book"
    folder.mkdir()
    (tmp_path / "outside").write_bytes(b"x" * 5000)
    (folder / "link").symlink_to(tmp_path / "outside")
    save_manifest(folder, {"episodes": [chapter(1, file="../outside"), chapter(2, file="link")]})
    assert [i["kind"] for i in audit_book(folder)["issues"]] == ["invalid_path", "symlink"]


def test_audit_api_authenticated_and_scoped(tmp_env):
    cfg, db, guard, root = tmp_env
    cfg.update_secrets({"auth": {"api_key": "test-only"}})
    book = guard.library_root / "demo"
    book.mkdir()
    record = db.upsert_book(title="demo", source="local", library_dir=str(book))
    url = f"/api/books/{record['id']}/audit"
    with TestClient(create_app(AppContainer(config=cfg, enable_cron=False))) as client:
        assert client.get(url).status_code == 401
        client.headers.update({"X-API-Key": "test-only"})
        assert client.get(url).json()["status"] == "unverified"
        (book / ".manifest.json").write_text("{")
        assert client.get(url).status_code == 422
        save_manifest(book, {"episodes": [chapter(1)]})
        (book / "1.mp3").write_bytes(b"x" * 5000)
        assert client.get(url).json() == {"status": "ok", "checked": 1, "issues": []}
        db.update_book(record["id"], library_dir=str(root))
        assert client.get(url).status_code == 400


@pytest.mark.parametrize("replacement", [chapter(1, id="changed"), chapter(2, id="1")])
def test_conflicting_catalog_never_partially_merges(replacement):
    manifest = init_manifest("xima", "a", "demo", [chapter(1)])
    before = deepcopy(manifest)
    with pytest.raises(ValueError, match="冲突"):
        merge_new_episodes(manifest, [chapter(3), replacement])
    assert manifest == before


def test_batch_isolates_bad_catalog_and_broken_json(tmp_env):
    cfg, db, guard, _ = tmp_env
    for name in ("broken", "conflict", "ok"):
        folder = guard.library_root / name
        folder.mkdir()
        db.upsert_book(title=name, source="xima", album_id=name, library_dir=str(folder), is_subscribed=True)
        if name == "broken":
            (folder / ".manifest.json").write_text("{")
        else:
            save_manifest(folder, {"episodes": [chapter(1)]})
    adapter, scheduler = Mock(), Mock()
    adapter.episodes.side_effect = lambda album: ("book", [
        TrackInfo(id="other" if album == "conflict" else "1", index=1, title="same"),
        TrackInfo(id="2", index=2, title="next"),
    ])
    results = check_all_subscriptions(db=db, config=cfg, path_guard=guard,
                                      adapters={"xima": adapter}, scheduler=scheduler)
    by_name = {r["title"]: r for r in results}
    assert "冲突" in by_name["conflict"]["error"]
    assert by_name["broken"]["error"]
    assert by_name["ok"]["enqueued"] and by_name["ok"]["new_count"] == 1
    scheduler.enqueue.assert_called_once()
