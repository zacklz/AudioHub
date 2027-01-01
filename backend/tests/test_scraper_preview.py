"""Read-only preview of optional Audiobookshelf metadata."""
import json
from pathlib import Path

import pytest

from app.engine.scraper import scan_source_dir


@pytest.fixture
def book(tmp_env):
    _, _, guard, root = tmp_env
    folder = root / "测试书 - 原演播"
    folder.mkdir()
    (folder / "01.mp3").write_bytes(b"audio")
    return folder, lambda: scan_source_dir(guard, folder.name)


def test_preserve_valid_siblings_when_one_field_is_malformed(book):
    folder, scan = book
    meta = {"title": " ", "narrators": 123, "authors": "完整姓名",
            "publishedYear": 2025, "description": "有效简介"}
    (folder / "metadata.json").write_text(json.dumps(meta))
    (folder / "description.txt").write_bytes(b"\xff")
    result = scan()
    assert result["guessed_title"] == "测试书"
    assert result["guessed_narrator"] == "原演播"
    assert result["existing_author"] == "完整姓名"
    assert result["existing_year"] == "2025"
    assert result["existing_intro"] == "有效简介"
    assert any("narrators" in w for w in result["metadata_warnings"])
    assert not any("description.txt" in w for w in result["metadata_warnings"])


def test_fallback_is_per_field(book):
    folder, scan = book
    meta = {"title":"标题", "narrators":"完整主播", "authors":[None, "作者"],
            "publishedYear":True, "description":{"secret":"do-not-display"}}
    (folder / "metadata.json").write_text(json.dumps(meta))
    (folder / "description.txt").write_text("备用简介", encoding="utf-8-sig")
    result = scan()
    assert result["guessed_title"] == "标题"
    assert result["guessed_narrator"] == "完整主播"
    assert result["existing_author"] == "作者"
    assert result["existing_year"] == ""
    assert result["existing_intro"] == "备用简介"
    assert "do-not-display" not in str(result["metadata_warnings"])


@pytest.mark.parametrize("raw", [b"{", b"\xff", b"[]", b"null"])
def test_broken_metadata_keeps_preview_and_valid_txt(book, raw):
    folder, scan = book
    (folder / "metadata.json").write_bytes(raw)
    (folder / "description.txt").write_text("简介", encoding="utf-8")
    result = scan()
    assert result["existing_intro"] == "简介"
    assert result["total_files"] == 1
    assert result["has_existing_scrape"]
    assert "metadata.json" in result["metadata_warnings"][0]
    assert (folder / "metadata.json").read_bytes() == raw


def test_bad_txt_not_silently_truncated(book):
    folder, scan = book
    assert not scan()["metadata_warnings"]
    (folder / "description.txt").write_bytes(b"ab\xffcd")
    preview = scan()
    assert not preview["existing_intro"]
    assert "description.txt" in preview["metadata_warnings"][0]


def test_io_failure_keeps_file_in_overwrite_list(book, monkeypatch):
    folder, scan = book
    (folder / "description.txt").write_text("text")
    read = Path.read_text
    def fail(self, *args, **kwargs):
        if self.name == "description.txt":
            raise PermissionError("sensitive")
        return read(self, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", fail)
    result = scan()
    assert "description.txt" in result["existing_scrape_files"]
    assert result["metadata_warnings"]
    assert "sensitive" not in str(result["metadata_warnings"])
