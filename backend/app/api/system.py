from __future__ import annotations

import json
import os
import re
import ssl
import subprocess
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, Request

from app.api.deps import get_container, require_auth
from app.engine.transcode import detect_ffmpeg

router = APIRouter(prefix="/api/system", tags=["system"], dependencies=[Depends(require_auth)])

REPO_OWNER = "zacklz"
REPO_NAME = "AudioHub"
REPO_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}"
IMAGE_NAME = "ghcr.io/zacklz/audiohub:latest"
SH_TZ = timezone(timedelta(hours=8))


def _app_version() -> str:
    from app.main import APP_VERSION

    return APP_VERSION


def _current_commit() -> str:
    env_sha = (os.environ.get("AUDIOHUB_COMMIT") or "").strip()
    if env_sha:
        return env_sha[:7]
    try:
        root = Path(__file__).resolve().parents[3]
        if (root / ".git").exists():
            out = subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=str(root),
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            return out.decode("utf-8", "ignore").strip()
    except Exception:
        pass
    return ""


def _parse_semver(ver: str) -> Tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", ver or "")]
    return tuple(nums[:3]) if nums else (0, 0, 0)


def _fetch_github_json(url: str, timeout: int = 8) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"AudioHub/{_app_version()}",
        },
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


@router.get("/about")
def get_about(request: Request) -> Dict[str, Any]:
    container = get_container(request)
    return {
        "name": "Audio Hub",
        "subtitle": "音频资源下载中心",
        "version": _app_version(),
        "commit": _current_commit(),
        "build_time": (os.environ.get("AUDIOHUB_BUILD_TIME") or "").strip(),
        "repo_url": REPO_URL,
        "releases_url": f"{REPO_URL}/releases",
        "image": IMAGE_NAME,
        "ffmpeg_available": bool(detect_ffmpeg()),
        "sources": list(container.adapters.keys()),
        "hot_update_supported": False,
        "update_command": "docker compose pull && docker compose up -d",
        "update_note": "容器以非特权模式运行且未挂载 docker.sock，不支持容器内自更新代码；更新镜像请使用 docker compose pull 或配合 DockerCopilot / Watchtower。",
    }


@router.get("/check-update")
def check_update() -> Dict[str, Any]:
    cur_ver = _app_version()
    cur_commit = _current_commit()
    checked_at = datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S")

    latest_version = ""
    release_name = ""
    release_notes = ""
    release_url = f"{REPO_URL}/releases"
    published_at = ""
    latest_commit = ""
    latest_commit_message = ""
    latest_commit_date = ""
    errors = []

    try:
        rel = _fetch_github_json(f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/releases/latest")
        latest_version = str(rel.get("tag_name") or "").lstrip("v")
        release_name = str(rel.get("name") or "")
        release_notes = str(rel.get("body") or "")[:1200]
        release_url = str(rel.get("html_url") or release_url)
        published_at = str(rel.get("published_at") or "")
    except Exception as ex:
        # Fallback to latest tag when repository has tags without published Releases
        try:
            tags = _fetch_github_json(f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/tags?per_page=1")
            if isinstance(tags, list) and tags:
                latest_version = str(tags[0].get("name") or "").lstrip("v")
                release_url = f"{REPO_URL}/tags"
        except Exception as ex2:
            errors.append(f"版本检测失败：{ex2 or ex}")

    try:
        c = _fetch_github_json(f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/commits/main")
        sha = str(c.get("sha") or "")
        latest_commit = sha[:7] if sha else ""
        commit_obj = c.get("commit") or {}
        latest_commit_message = str(commit_obj.get("message") or "").splitlines()[0] if commit_obj.get("message") else ""
        latest_commit_date = str((commit_obj.get("committer") or {}).get("date") or "")
    except Exception as ex:
        errors.append(f"提交检测失败：{ex}")

    has_release_update = bool(latest_version and _parse_semver(latest_version) > _parse_semver(cur_ver))
    has_commit_update = bool(cur_commit and latest_commit and cur_commit != latest_commit)

    return {
        "current_version": cur_ver,
        "current_commit": cur_commit,
        "latest_version": latest_version,
        "has_release_update": has_release_update,
        "release_name": release_name,
        "release_notes": release_notes,
        "release_url": release_url,
        "published_at": published_at,
        "latest_commit": latest_commit,
        "latest_commit_message": latest_commit_message,
        "latest_commit_date": latest_commit_date,
        "has_commit_update": has_commit_update,
        "update_available": has_release_update or has_commit_update,
        "checked_at": checked_at,
        "check_error": "；".join(errors) if (errors and not latest_version and not latest_commit) else None,
    }
