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


def test_library_dir_env_override_and_media_isolation(tmp_env, tmp_path: Path):
    _, _, pg, media_root = tmp_env
    # Outside library_root inside media_root: readable for file manager, NOT writable as task output
    other_file = media_root / "downloads" / "剑来" / "0001.mp3"
    other_file.parent.mkdir(parents=True, exist_ok=True)
    other_file.write_bytes(b"audio")

    with pytest.raises(PathSecurityError):
        pg.assert_writable(other_file, zone="staging")
    with pytest.raises(PathSecurityError):
        pg.assert_writable(other_file, zone="library")
    with pytest.raises(PathSecurityError):
        pg.assert_writable(other_file, zone="any_writable")
    assert pg.assert_readable_media(other_file) == Path(os.path.realpath(str(other_file)))

    # Custom library_root override works for open-source deployments
    custom_pg = PathGuard(media_root, library_root="audiobooks")
    assert custom_pg.library_root == Path(os.path.realpath(str(media_root / "audiobooks")))
    assert custom_pg.staging_root == custom_pg.library_root
