from __future__ import annotations

import os
from pathlib import Path
from typing import Union


class PathSecurityError(PermissionError):
    """Raised when an operation attempts to leave allowed paths or mutate PT storage."""


def _is_within(child: str, parent: str) -> bool:
    try:
        common = os.path.commonpath([child, parent])
    except ValueError:
        return False
    return common == parent


class PathGuard:
    """Enforces media_root / library_root whitelist and blocks path-traversal & symlink escapes."""

    def __init__(
        self,
        media_root: Union[str, Path],
        library_root: Union[str, Path, None] = None,
    ) -> None:
        self.media_root = Path(os.path.realpath(str(media_root)))
        env_lib = str(library_root or os.environ.get("AUDIOHUB_LIBRARY_DIR", "")).strip()
        if env_lib:
            p = Path(env_lib)
            if not p.is_absolute():
                p = self.media_root / p
            self.library_root = Path(os.path.realpath(str(p)))
        else:
            self.library_root = Path(os.path.realpath(str(self.media_root / "听书")))
        # Download directory and audiobook library are unified to library_root.
        self.staging_root = self.library_root

    def ensure_runtime_dirs(self) -> None:
        self.library_root.mkdir(parents=True, exist_ok=True)

    def _resolve_real(self, path: Union[str, Path]) -> str:
        raw = str(path)
        if not raw:
            raise PathSecurityError("空路径被拒绝")
        # Resolve absolute path and follow any symlinks to detect escape attempts
        return os.path.realpath(raw)

    def assert_writable(self, path: Union[str, Path], zone: str = "staging") -> Path:
        """Ensure target path resolves strictly inside library_root / staging_root."""
        real = self._resolve_real(path)
        if zone == "staging":
            allowed = str(self.staging_root)
        elif zone == "library":
            allowed = str(self.library_root)
        elif zone == "any_writable":
            if _is_within(real, str(self.staging_root)) or _is_within(real, str(self.library_root)):
                return Path(real)
            raise PathSecurityError(f"路径不在允许写入的听书目录内：{path}")
        else:
            raise PathSecurityError(f"未知路径区域：{zone}")
        if not _is_within(real, allowed):
            raise PathSecurityError(f"路径越界（不在 {zone} 白名单内）：{path}")
        return Path(real)

    def assert_readable_media(self, path: Union[str, Path]) -> Path:
        """Allow browsing strictly inside media_root (blocks traversal outside media_root)."""
        real = self._resolve_real(path)
        if not _is_within(real, str(self.media_root)):
            raise PathSecurityError(f"路径越界（不在媒体根目录内）：{path}")
        return Path(real)

    def is_library_path(self, path: Union[str, Path]) -> bool:
        real = self._resolve_real(path)
        return _is_within(real, str(self.library_root))

    @staticmethod
    def same_filesystem(src: Union[str, Path], dst: Union[str, Path]) -> bool:
        src_p = Path(os.path.realpath(str(src)))
        dst_p = Path(os.path.realpath(str(dst)))
        src_check = src_p if src_p.exists() else src_p.parent
        dst_check = dst_p if dst_p.exists() else dst_p.parent
        while not src_check.exists() and src_check != src_check.parent:
            src_check = src_check.parent
        while not dst_check.exists() and dst_check != dst_check.parent:
            dst_check = dst_check.parent
        return os.stat(src_check).st_dev == os.stat(dst_check).st_dev
