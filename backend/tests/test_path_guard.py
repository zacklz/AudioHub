from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.engine.path_guard import PathGuard, PathSecurityError


def test_allows_staging_and_library_writes(tmp_env):
    _, _, pg, media_root = tmp_env
    assert pg.staging_root == pg.library_root
    ok_staging = pg.assert_writable(media_root / "听书" / "新书 - 演播", zone="staging")
    ok_library = pg.assert_writable(media_root / "听书" / "新书 - 演播", zone="library")
    assert str(ok_staging).startswith(str(pg.staging_root))
    assert str(ok_library).startswith(str(pg.library_root))


def test_blocks_parent_traversal(tmp_env):
    _, _, pg, media_root = tmp_env
    with pytest.raises(PathSecurityError):
        pg.assert_writable(media_root / "听书" / ".." / "outside", zone="staging")
    with pytest.raises(PathSecurityError):
        pg.assert_writable("/etc/passwd", zone="any_writable")


def test_blocks_symlink_escape(tmp_env, tmp_path: Path):
    _, _, pg, media_root = tmp_env
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    link = media_root / "听书" / "evil_link"
    os.symlink(str(outside), str(link))
    with pytest.raises(PathSecurityError):
        pg.assert_writable(link / "file.mp3", zone="staging")


def test_pt_directory_is_hardcoded_readonly(tmp_env):
    _, _, pg, media_root = tmp_env
    pt_file = media_root / "PT下载" / "有声书" / "剑来" / "0001.mp3"
    pt_file.parent.mkdir(parents=True, exist_ok=True)
    pt_file.write_bytes(b"seed")

    with pytest.raises(PathSecurityError):
        pg.assert_pt_readonly(pt_file)
    with pytest.raises(PathSecurityError):
        pg.assert_writable(pt_file, zone="staging")
    with pytest.raises(PathSecurityError):
        pg.assert_writable(pt_file, zone="library")
    with pytest.raises(PathSecurityError):
        pg.assert_writable(pt_file, zone="any_writable")
    # Readable PT check passes
    assert pg.assert_readable_pt(pt_file) == Path(os.path.realpath(str(pt_file)))
