from __future__ import annotations

import json
from pathlib import Path

from app.engine.manifest import (
    apply_skip_rules,
    count_completed,
    init_manifest,
    load_manifest,
    merge_new_episodes,
    reconcile_disk,
    save_manifest,
)


def test_loads_legacy_audioget_manifest(tmp_path: Path):
    legacy_data = {
        "source": "qqvip",
        "album_id": "001A8NQL0VqmWQ",
        "title": "灵境行者 - 头陀渊出品",
        "total": 2,
        "updated_at": "2026-12-03 14:48:17",
        "episodes": [
            {
                "id": "ep1",
                "index": 1,
                "title": "第1集",
                "file": "0001_第1集.mp3",
                "size": 8192,
                "done": True,
                "attempts": 1,
                "duration": 400.0,
            },
            {
                "id": "ep2",
                "index": 2,
                "title": "第2集",
                "file": None,
                "size": 0,
                "done": False,
                "attempts": 0,
            },
        ],
    }
    (tmp_path / ".manifest.json").write_text(json.dumps(legacy_data, ensure_ascii=False), encoding="utf-8")
    loaded = load_manifest(tmp_path)
    assert loaded is not None
    assert loaded["total"] == 2
    assert count_completed(loaded) == (1, 2)


def test_skip_shrinks_total_and_persists(tmp_path: Path):
    eps = [{"id": f"id{i}", "index": i, "title": f"集{i}"} for i in range(1, 6)]
    m = init_manifest("xima", "123", "青山", eps)
    assert m["total"] == 5
    dropped = apply_skip_rules(m, [1])
    assert len(dropped) == 1
    assert m["total"] == 4
    assert m["skipped"] == [1]
    save_manifest(tmp_path, m)
    reloaded = load_manifest(tmp_path)
    assert reloaded["total"] == 4
    assert reloaded["skipped"] == [1]


def test_in_place_merge_preserves_progress_and_respects_skip():
    eps = [{"id": f"id{i}", "index": i, "title": f"集{i}"} for i in range(1, 5)]
    m = init_manifest("qqvip", "0019wwSn44zrrm", "青山", eps, skip_indices=[1])
    # Mark ep 2 done
    m["episodes"][0].update(done=True, file="0002_集2.mp3", size=12000, duration=300.0, attempts=1)
    platform_now = [{"id": f"id{i}", "index": i, "title": f"集{i}"} for i in range(1, 7)]
    merged, added = merge_new_episodes(m, platform_now)
    assert [e["index"] for e in added] == [5, 6]
    assert merged["total"] == 5  # 2,3,4,5,6 (1 skipped)
    ep2 = next(e for e in merged["episodes"] if e["index"] == 2)
    assert ep2["done"] is True
    assert ep2["file"] == "0002_集2.mp3"


def test_reconcile_disk_resets_missing_and_size_mismatch(tmp_path: Path):
    eps = [{"id": f"id{i}", "index": i, "title": f"集{i}"} for i in range(1, 4)]
    m = init_manifest("qqvip", "alb", "书", eps)
    # ep1 valid
    f1 = tmp_path / "0001_集1.mp3"
    f1.write_bytes(b"a" * 10000)
    m["episodes"][0].update(done=True, file=f1.name, size=10000)
    # ep2 missing
    m["episodes"][1].update(done=True, file="0002_集2.mp3", size=10000)
    # ep3 truncated / size mismatch
    f3 = tmp_path / "0003_集3.mp3"
    f3.write_bytes(b"b" * 5000)
    m["episodes"][2].update(done=True, file=f3.name, size=10000)

    fixed = reconcile_disk(tmp_path, m)
    assert fixed == 2
    assert m["episodes"][0]["done"] is True
    assert m["episodes"][1]["done"] is False
    assert m["episodes"][2]["done"] is False
