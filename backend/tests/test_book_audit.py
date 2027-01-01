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


def test_hidden_char_match_avoids_redownload_and_preserves_manifest(tmp_path):
    from app.engine.manifest import reconcile_disk

    rows = [chapter(i, file=f"{i:04d}_第{i}集 \ufeff\ufeff标题.mp3") for i in range(499, 509)]
    for row in rows:
        (tmp_path / row["file"].replace("\ufeff", "")).write_bytes(b"a" * 5000)
    manifest = {"episodes": rows}
    save_manifest(tmp_path, manifest)
    before = deepcopy(manifest)
    raw = (tmp_path / ".manifest.json").read_bytes()
    result = audit_book(tmp_path)
    assert result["status"] == "ok" and result["issues"] == []
    assert len(result["matches"]) == 10
    assert result["matches"][0] == {
        "index": 499, "expected": rows[0]["file"], "actual": "0499_第499集 标题.mp3", "size": 5000
    }
    assert reconcile_disk(tmp_path, manifest) == 0
    assert manifest == before and (tmp_path / ".manifest.json").read_bytes() == raw


@pytest.mark.parametrize("recorded", [0, 4999, 5001])
def test_name_only_cannot_confirm_an_episode(tmp_path, recorded):
    save_manifest(tmp_path, {"episodes": [chapter(1, file="01\u200b.mp3", size=recorded)]})
    (tmp_path / "01.mp3").write_bytes(b"x" * 5000)
    report = audit_book(tmp_path)
    assert "matches" not in report
    assert report["issues"][0]["kind"] == "unconfirmed"


def test_duplicate_candidates_and_claims_are_not_guessed(tmp_path):
    rows = [chapter(1, file="1\u200b.mp3")]
    save_manifest(tmp_path, {"episodes": rows})
    (tmp_path / "1.mp3").write_bytes(b"x" * 5000)
    (tmp_path / "1\ufeff.mp3").write_bytes(b"y" * 5000)
    assert audit_book(tmp_path)["issues"][0]["kind"] == "ambiguous"
    (tmp_path / "1\ufeff.mp3").unlink()
    save_manifest(tmp_path, {"episodes": rows + [chapter(2, file="1.mp3")]})
    report = audit_book(tmp_path)
    assert [i["kind"] for i in report["issues"]] == ["ambiguous"]
    assert "matches" not in report


def test_no_manifest_checks_numbering_within_each_volume(tmp_path):
    for volume in ("卷一", "卷二"):
        folder = tmp_path / volume
        folder.mkdir()
        for file in ("0001 - 开头.mp3", "第2集 故事.flac", "003.结尾.M4A"):
            (folder / file).write_bytes(b"x" * 5000)
    (tmp_path / "cover.jpg").touch()
    (tmp_path / "._003.mp3").touch()
    (tmp_path / "花絮.mp3").write_bytes(b"y" * 5000)
    before = {p.relative_to(tmp_path) for p in tmp_path.rglob("*")}
    report = audit_book(tmp_path)
    assert report["status"] == "partial" and report["mode"] == "filenames"
    assert report["checked"] == 7 and report["numbered"] == 6 and report["folders"] == 2
    assert not report["issues"]
    assert before == {p.relative_to(tmp_path) for p in tmp_path.rglob("*")}


def test_filename_gaps_are_bounded_and_exclude_skipped(tmp_path):
    save_manifest(tmp_path, {"episodes": [], "skipped": [6]})
    for file in ["005.mp3", "005 - 另一版.mp3", "0009-结束.m4a", "预告.ogg"]:
        (tmp_path / file).write_bytes(b"x" * (100 if file.endswith(".ogg") else 5000))
    report = audit_book(tmp_path)
    assert report["status"] == "review"
    found = {r["kind"]: r for r in report["issues"]}
    assert set(found) == {"gap", "duplicate", "size"}
    assert found["gap"]["index"] == 7 and found["gap"]["end"] == 8
    assert len(found["duplicate"]["files"]) == 2
    assert found["size"]["index"] is None


def test_walk_ignores_links_hidden_and_non_audio(tmp_path):
    folder = tmp_path / "book"
    folder.mkdir()
    (tmp_path / "external.mp3").touch()
    (folder / "link.mp3").symlink_to(tmp_path / "external.mp3")
    (folder / "external").symlink_to(tmp_path, target_is_directory=True)
    (folder / ".trash").mkdir()
    (folder / ".trash" / "1.mp3").touch()
    (folder / "note.txt").touch()
    assert audit_book(folder)["status"] == "unverified"
    save_manifest(folder, {"episodes": [chapter(1, file="link\ufeff.mp3")]})
    assert audit_book(folder)["issues"][0]["kind"] == "missing"


def test_pending_and_short_keep_original_chapter_numbers(tmp_path):
    (tmp_path / "312.mp3").write_bytes(b"x" * 5000)
    save_manifest(tmp_path, {"episodes": [chapter(312, duration=8.933878)]})
    assert "8.93" in audit_book(tmp_path)["issues"][0]["message"]
    save_manifest(tmp_path, {"episodes": [chapter(i, done=False) for i in range(1043, 1093)]})
    report = audit_book(tmp_path)
    assert [x["index"] for x in report["issues"]] == list(range(1043, 1093))
    assert all(x["kind"] == "pending" for x in report["issues"])
