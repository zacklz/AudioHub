from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Ensure `backend/` is importable as root for `app.*`
BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import AppConfig
from app.db.repo import Database
from app.engine.path_guard import PathGuard


@pytest.fixture
def tmp_env(tmp_path: Path):
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    media_root = tmp_path / "media"
    (media_root / "听书下载暂存").mkdir(parents=True)
    (media_root / "听书").mkdir(parents=True)
    (media_root / "PT下载" / "有声书").mkdir(parents=True)
    cfg = AppConfig(config_dir=cfg_dir, data_dir=data_dir, media_root=media_root)
    cfg.load()
    db = Database(cfg.db_path)
    pg = PathGuard(media_root)
    yield cfg, db, pg, media_root
    db.close()
